"""Build the public demo database (run at Docker build time or once locally).

  1. Create the schema in OSMIA_HOME.
  2. Load the bundled public prices (demo/prices_5m.csv.gz) if the DB is empty.
  3. Run `cycles` research cycles if none have run yet.

LLM answers: with OSMIA_LLM_CACHE=readonly and a recorded cache at
OSMIA_LLM_CACHE_PATH (e.g. demo/llm_cache.sqlite), the cycles replay recorded
LLM proposals and journal entries at no cost; any cache miss falls back to the
labelled heuristic proposer. To record one: run this with a real LLM configured
and OSMIA_LLM_CACHE=readwrite, then ship the cache file.
"""
import os
from pathlib import Path

from . import config
from .research.data import import_price_csv
from .research.loop import run_research_cycle
from .store import get_conn, init_db


def demo_prices_path() -> Path:
    """$OSMIA_DEMO_PRICES, else demo/ next to the package (repo checkout), else ./demo."""
    candidates = [os.getenv('OSMIA_DEMO_PRICES'),
                  Path(__file__).resolve().parent.parent / 'demo' / 'prices_5m.csv.gz',
                  Path.cwd() / 'demo' / 'prices_5m.csv.gz']
    for c in candidates:
        if c and Path(c).exists():
            return Path(c)
    return Path(candidates[1])


def build_demo(cycles: int = 3, prices_path: Path | None = None) -> None:
    path = Path(prices_path or demo_prices_path())
    con = get_conn()
    init_db(con)
    if con.execute("SELECT COUNT(*) FROM market_history").fetchone()[0] == 0:
        if not path.exists():
            con.close()
            raise SystemExit(f"Demo prices not found at {path} (set OSMIA_DEMO_PRICES)")
        print(f"  Loaded {import_price_csv(con, path)} demo price rows from {path.name}")
    done = con.execute("SELECT COUNT(*) FROM research_runs WHERE finished_at IS NOT NULL").fetchone()[0]
    con.close()
    use_llm = config.LLM_CACHE == 'readonly' or None
    for k in range(done, cycles):
        print(f"  Demo research cycle {k + 1}/{cycles}")
        run_research_cycle(n_hypotheses=3, use_llm=use_llm)
    print(f"Demo database ready at {config.DB_PATH}")
