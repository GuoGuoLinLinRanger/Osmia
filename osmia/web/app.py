"""Osmia dashboard: a read-only JSON API plus one static page.

Everything here reads the database; nothing writes. The one compute endpoint,
POST /api/replay, lets a visitor try a strategy variant on the stored prices:
inputs are clamped by sanitize_spec, only the 'rule' selector is allowed, one
replay runs at a time, and results are cached by spec.
"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__, config
from ..research import stats
from ..research.data import load_price_matrix
from ..research.replay import (
    BOUNDS, CHOICES, StrategySpec, basket_return_pct, matched_random, replay, sanitize_spec,
)
from ..research.promotion import get_active
from .db import read_conn

STATIC = Path(__file__).resolve().parent / 'static'
PRICE_TTL_S = 600
REPLAY_SEEDS = (1, 2, 3)
RATE_LIMIT = (6, 60.0)          # replays per client per 60 s

# Strict CSP: scripts only from this origin and the pinned, SRI-checked cdnjs
# files; no inline script; no framing. Chart.js only needs canvas.
SECURITY_HEADERS = {
    'Content-Security-Policy': (
        "default-src 'self'; script-src 'self' https://cdnjs.cloudflare.com; "
        "style-src 'self'; img-src 'self' data:; connect-src 'self'; "
        "font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'self'"),
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
    'X-Frame-Options': 'DENY',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
}


class _RateLimiter:
    """Sliding-window limit per client. In-memory, so per process: enough for
    one small demo machine. The client key is Fly's Fly-Client-IP header (set by
    Fly's proxy, not by the client) when present, else the socket address."""

    def __init__(self, limit: int, window_s: float):
        self.limit, self.window = limit, window_s
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            q = [t for t in self.hits.get(key, []) if now - t < self.window]
            if len(q) >= self.limit:
                self.hits[key] = q
                return False
            q.append(now)
            self.hits[key] = q
            if len(self.hits) > 10_000:          # bound memory
                self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < self.window}
            return True


def _client_key(request: Request) -> str:
    return request.headers.get('fly-client-ip') or (request.client.host if request.client else 'unknown')


def _clean(obj):
    """JSON-safe: NaN/inf -> None, timestamps -> ISO strings."""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if hasattr(obj, 'isoformat'):
        return obj.isoformat()
    return obj


def _rows(con, sql, params=()):
    cur = con.execute(sql, list(params))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _loads(s):
    try:
        return json.loads(s) if s else None
    except (TypeError, ValueError):
        return None


class ReplayRequest(BaseModel):
    z_entry: float | None = None
    z_exit: float | None = None
    window_hours: float | None = None
    recent_hours: float | None = None
    max_hold_hours: float | None = None
    stop_loss_pct: float | None = None
    quotes: str | None = None
    btc_regime: str | None = None
    max_open: int | None = None
    cooldown_hours: float | None = None


class _PriceCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.prices = None
        self.loaded = 0.0

    def get(self):
        with self.lock:
            if self.prices is None or time.time() - self.loaded > PRICE_TTL_S:
                with read_conn() as con:
                    self.prices = load_price_matrix(con, bar_minutes=5)
                self.loaded = time.time()
            return self.prices


def create_app(warm: bool = True) -> FastAPI:
    prices = _PriceCache()

    def _warm():
        # Build the price matrix and the default z-panel once, so the first
        # visitor's replay is fast. Failures here only cost speed.
        try:
            p = prices.get()
            if p is not None and not p.empty:
                replay(p, StrategySpec())
        except Exception as e:  # pragma: no cover - best effort
            print(f"  [web] warm-up skipped: {e}")

    @asynccontextmanager
    async def lifespan(_app):
        if warm:
            threading.Thread(target=_warm, daemon=True).start()
        yield

    app = FastAPI(title='Osmia', version=__version__, docs_url='/api/docs', redoc_url=None,
                  lifespan=lifespan)
    replay_lock = threading.Lock()
    replay_cache: OrderedDict[str, dict] = OrderedDict()
    limiter = _RateLimiter(*RATE_LIMIT)

    @app.middleware('http')
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.path.startswith('/api/docs'):
            # Swagger UI needs its own CDN and an inline bootstrap script.
            del response.headers['Content-Security-Policy']
        return response

    @app.get('/api/health')
    def health():
        return {'ok': True, 'version': __version__}

    @app.get('/api/overview')
    def overview():
        with read_conn() as con:
            data = con.execute("""SELECT MIN(timestamp), MAX(timestamp), COUNT(DISTINCT asset_id),
                                         COUNT(*) FROM market_history""").fetchone()
            status = dict(con.execute("""SELECT status, COUNT(*) FROM hypotheses
                                         WHERE author != 'baseline' GROUP BY 1""").fetchall())
            runs = con.execute("SELECT COUNT(*) FROM research_runs WHERE finished_at IS NOT NULL").fetchone()[0]
            latest = _rows(con, """SELECT run_id, finished_at, data_start, holdout_start, data_end,
                                          proposer, summary FROM research_runs
                                   WHERE finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1""")
            authors = dict(con.execute("""SELECT author, COUNT(*) FROM hypotheses
                                          WHERE author != 'baseline' GROUP BY 1""").fetchall())
            _, active = get_active(con)
        if latest:
            latest[0]['summary'] = _loads(latest[0]['summary'])
        return _clean({
            'version': __version__, 'mode': 'demo' if config.LLM_CACHE == 'readonly' or _is_demo() else 'live',
            'llm': {'provider': config.LLM_PROVIDER, 'model': config.LLM_MODEL, 'cache': config.LLM_CACHE},
            'data': {'start': data[0], 'end': data[1], 'assets': data[2], 'rows': data[3]},
            'hypotheses': {'by_status': status, 'by_author': authors, 'runs': runs},
            'latest_run': latest[0] if latest else None,
            'active_strategy': active,
        })

    @app.get('/api/runs')
    def runs(limit: int = 50):
        with read_conn() as con:
            rows = _rows(con, """SELECT run_id, started_at, finished_at, data_start, holdout_start,
                                        data_end, n_assets, proposer, summary
                                 FROM research_runs ORDER BY started_at DESC LIMIT ?""",
                         [max(1, min(limit, 500))])
        for r in rows:
            r['summary'] = _loads(r['summary'])
        return _clean(rows)

    @app.get('/api/runs/{run_id}')
    def run_detail(run_id: str):
        with read_conn() as con:
            run = _rows(con, "SELECT * FROM research_runs WHERE run_id = ?", [run_id])
            if not run:
                raise HTTPException(404, 'unknown run')
            hyps = _rows(con, """SELECT hypothesis_id, author, statement, rationale, spec, status
                                 FROM hypotheses WHERE run_id = ? ORDER BY hypothesis_id""", [run_id])
            res = _rows(con, "SELECT * FROM strategy_results WHERE run_id = ?", [run_id])
            journal = _rows(con, """SELECT author, body_md, created_at FROM research_journal
                                    WHERE run_id = ?""", [run_id])
        by = {}
        for r in res:
            r['equity'] = _loads(r['equity'])
            by.setdefault(r['hypothesis_id'], {})[r['segment']] = r
        for h in hyps:
            h['spec'] = _loads(h['spec'])
            h['results'] = by.get(h['hypothesis_id'], {})
        run[0]['summary'] = _loads(run[0]['summary'])
        return _clean({'run': run[0], 'hypotheses': hyps, 'journal': journal})

    @app.get('/api/hypotheses')
    def hypotheses(status: str | None = None, limit: int = 200):
        sql = """SELECT h.hypothesis_id, h.run_id, h.created_at, h.decided_at, h.author, h.statement,
                        h.rationale, h.spec, h.status, r.n, r.mean_pct, r.ci_low, r.ci_high,
                        r.win_rate, r.diff_vs_random, r.diff_ci_low, r.diff_ci_high
                 FROM hypotheses h
                 LEFT JOIN strategy_results r ON r.hypothesis_id = h.hypothesis_id AND r.segment = 'holdout'
                 WHERE h.author != 'baseline' {f}
                 ORDER BY h.created_at DESC LIMIT ?"""
        params = []
        if status:
            params.append(status)
        params.append(max(1, min(limit, 1000)))
        with read_conn() as con:
            rows = _rows(con, sql.format(f="AND h.status = ?" if status else ""), params)
        for r in rows:
            r['spec'] = _loads(r['spec'])
        return _clean(rows)

    @app.get('/api/journal')
    def journal(limit: int = 20):
        with read_conn() as con:
            rows = _rows(con, """SELECT entry_id, created_at, run_id, author, title, body_md
                                 FROM research_journal ORDER BY created_at DESC LIMIT ?""",
                         [max(1, min(limit, 200))])
        return _clean(rows)

    @app.get('/api/prices')
    def price_lines(bar_minutes: int = 60):
        """Each asset normalised to 100 at the start, for the overview chart."""
        with read_conn() as con:
            p = load_price_matrix(con, bar_minutes=max(5, min(bar_minutes, 1440)))
        if p.empty:
            return {'ts': [], 'series': {}}
        p = p.ffill()
        norm = p / p.bfill().iloc[0] * 100
        return _clean({'ts': [t.isoformat() for t in norm.index],
                       'series': {a: [None if math.isnan(v) else round(v, 3) for v in norm[a]]
                                  for a in norm.columns}})

    @app.get('/api/strategy-space')
    def strategy_space():
        return {'bounds': BOUNDS, 'choices': {k: list(v) for k, v in CHOICES.items() if k != 'selector'},
                'defaults': StrategySpec().params()}

    def _do_replay(spec: StrategySpec) -> dict:
        p = prices.get()
        if p is None or p.empty:
            raise HTTPException(409, 'no price data loaded')
        trades = replay(p, spec)
        rnd = [t for s in REPLAY_SEEDS for t in matched_random(p, spec, trades, seed=s)]
        rnd_eq = [{**pt, 'cum_pct': round(pt['cum_pct'] / len(REPLAY_SEEDS), 4)}
                  for pt in stats.equity_curve(rnd)]
        return {
            'spec': spec.params(),
            'data': {'start': p.index[0].isoformat(), 'end': p.index[-1].isoformat(), 'assets': p.shape[1]},
            'strategy': stats.summarize(trades), 'random': stats.summarize(rnd),
            'vs_random': stats.compare(trades, rnd),
            'basket_pct': basket_return_pct(p),
            'equity': stats.equity_curve(trades), 'random_equity': rnd_eq,
            'trades': [{k: t[k] for k in ('pair', 'entry_ts', 'exit_ts', 'entry_z', 'ret_pct', 'reason', 'hold_hours')}
                       for t in sorted(trades, key=lambda t: t['entry_ts'])[-200:]],
            'note': ('In-sample replay over all stored data: useful for exploring, not evidence. '
                     'Only pre-registered holdout tests in the research loop count.'),
        }

    @app.post('/api/replay')
    async def replay_endpoint(req: ReplayRequest, request: Request):
        if not limiter.allow(_client_key(request)):
            raise HTTPException(429, f'rate limit: {RATE_LIMIT[0]} replays per minute')
        raw = {k: v for k, v in req.model_dump().items() if v is not None}
        spec = sanitize_spec({**raw, 'selector': 'rule'}, name='visitor')
        key = json.dumps(spec.params(), sort_keys=True)
        if key in replay_cache:
            replay_cache.move_to_end(key)
            return JSONResponse(replay_cache[key])
        if not replay_lock.acquire(timeout=0.1):
            raise HTTPException(429, 'another replay is running; try again in a few seconds')
        try:
            result = _clean(await run_in_threadpool(_do_replay, spec))
        finally:
            replay_lock.release()
        replay_cache[key] = result
        while len(replay_cache) > 64:
            replay_cache.popitem(last=False)
        return JSONResponse(result)

    app.mount('/static', StaticFiles(directory=STATIC), name='static')

    @app.api_route('/', methods=['GET', 'HEAD'], include_in_schema=False)
    def index():
        return FileResponse(STATIC / 'index.html')

    return app


def _is_demo() -> bool:
    try:
        with read_conn() as con:
            return con.execute("SELECT COUNT(*) FROM market_history WHERE source = 'demo'").fetchone()[0] > 0
    except Exception:
        return False
