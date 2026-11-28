"""Dashboard API: read-only endpoints over a research DB, and the bounded replay."""
import duckdb
import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from tests.test_research import ou_prices  # noqa: E402


@pytest.fixture(scope="module")
def client(tv, tmp_path_factory):
    home = tmp_path_factory.mktemp("web_home")
    db = home / "osmia.duckdb"
    old = tv.config.DB_PATH, tv.config.OSMIA_HOME
    tv.config.DB_PATH, tv.config.OSMIA_HOME = str(db), home
    con = duckdb.connect(str(db))
    tv.init_db(con)
    long = ou_prices(days=5).stack().reset_index()
    long.columns = ["timestamp", "asset_id", "price_usd"]
    con.execute("INSERT INTO market_history (timestamp, asset_id, price_usd) SELECT * FROM long")
    con.close()
    from osmia.research.loop import run_research_cycle
    run_research_cycle(n_hypotheses=2, use_llm=False)
    from osmia.web.app import create_app
    with TestClient(create_app(warm=False)) as c:
        yield c
    tv.config.DB_PATH, tv.config.OSMIA_HOME = old


def test_pages_and_health(client):
    assert client.get("/api/health").json()["ok"]
    r = client.get("/")
    assert r.status_code == 200 and "Osmia" in r.text
    assert client.head("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_overview_and_runs(client):
    o = client.get("/api/overview").json()
    assert o["hypotheses"]["runs"] == 1 and o["data"]["assets"] == 6
    run_id = o["latest_run"]["run_id"]
    d = client.get(f"/api/runs/{run_id}").json()
    assert len(d["hypotheses"]) == 3                        # baseline + 2
    assert all("holdout" in h["results"] for h in d["hypotheses"])
    assert d["journal"] and client.get("/api/runs/nope").status_code == 404


def test_hypotheses_and_journal(client):
    hs = client.get("/api/hypotheses").json()
    assert len(hs) == 2 and all(h["author"] == "heuristic" for h in hs)
    assert client.get("/api/hypotheses?status=accepted").status_code == 200
    j = client.get("/api/journal").json()
    assert j and "Research cycle" in j[0]["body_md"]


def test_replay_is_clamped_and_cached(client):
    r = client.post("/api/replay", json={"z_entry": -99, "max_open": 1000, "quotes": "majors"})
    assert r.status_code == 200
    body = r.json()
    assert body["spec"]["z_entry"] == -5.0 and body["spec"]["max_open"] == 5
    assert body["spec"]["selector"] == "rule"               # visitors can't trigger LLM calls
    assert body["random"]["n"] == 3 * body["strategy"]["n"]   # matched baseline, 3 seeds
    again = client.post("/api/replay", json={"z_entry": -99, "max_open": 1000, "quotes": "majors"})
    assert again.json() == body


def test_prices_endpoint(client):
    p = client.get("/api/prices?bar_minutes=60").json()
    assert len(p["series"]) == 6 and p["ts"]


def test_security_headers(client):
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self' https://cdnjs.cloudflare.com" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    html = r.text
    assert html.count('integrity="sha384-') == 3          # every CDN script is SRI-pinned


def test_overview_reports_live_strategy(client):
    assert "active_strategy" in client.get("/api/overview").json()


def test_replay_rate_limit(client):
    codes = [client.post("/api/replay", json={"z_entry": -2.2},
                         headers={"fly-client-ip": "203.0.113.9"}).status_code for _ in range(8)]
    assert codes[:6] == [200] * 6 and codes[6:] == [429, 429]
    other = client.post("/api/replay", json={"z_entry": -2.2}, headers={"fly-client-ip": "203.0.113.10"})
    assert other.status_code == 200                      # limits are per client
