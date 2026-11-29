"""Narrated end-to-end demo: every layer of Osmia on the bundled dataset.

    python scripts/demo.py                 # offline: mock LLM, no network, ~3 minutes
    python scripts/demo.py --serve         # ...then open the dashboard on :8000
    python scripts/demo.py --online        # fetch real news/order books in the trading stage

Stages
  1 Data       load 21 days of public 5-minute prices into DuckDB
  2 Signal     rewind the clock to the biggest dislocation; show the robust z-scores
  3 Trading    one live cycle: candidates -> LLM prompt -> verdict -> gates -> paper trade
  4 Exits      fast-forward the clock: exits, outcome scoring, reputation
  5 Research   two research cycles: LLM proposals -> pre-register -> holdout replay
               vs matched random -> FDR verdicts -> journal
  6 Promotion  what the live trader will use next
  7 Dashboard  the read-only web UI over the same database

The LLM is scripts/mock_llm.py: deterministic and clearly labelled (model
"mock-llm"), so the demo can't fail on a GPU, an API key or Wi-Fi. Point
OSMIA_LLM_URL at Qwen/Ollama (and drop --mock) to run the same demo with a real model.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--home', default=str(ROOT / '.demo-run'), help='working folder (wiped first)')
ap.add_argument('--online', action='store_true', help='real news / order books in stage 3')
ap.add_argument('--real-llm', action='store_true', help='use OSMIA_LLM_URL instead of the mock')
ap.add_argument('--serve', action='store_true', help='start the dashboard at the end')
ap.add_argument('--pause', action='store_true', help='wait for Enter between stages (live talk)')
ap.add_argument('--fast', action='store_true', help='one research cycle instead of two')
args = ap.parse_args()

HOME = Path(args.home)
if HOME.exists():
    shutil.rmtree(HOME)
(HOME / 'research').mkdir(parents=True)
(HOME / 'trading').mkdir(parents=True)

# Settings must be in the environment before osmia is imported.
os.environ['OSMIA_HOME'] = str(HOME / 'research')
os.environ['OSMIA_DISCORD_WEBHOOK'] = ''
os.environ['PYTHONIOENCODING'] = 'utf-8'
if not args.real_llm:
    import mock_llm
    _srv = mock_llm.serve(8099)
    os.environ.update({'OSMIA_LLM_PROVIDER': 'openai', 'OSMIA_LLM_MODEL': 'mock-llm',
                       'OSMIA_LLM_URL': 'http://127.0.0.1:8099/v1/chat/completions'})

import duckdb  # noqa: E402
import pandas as pd  # noqa: E402

from osmia import agent, config  # noqa: E402
from osmia.cli import _utf8_console, main as osmia  # noqa: E402
from osmia.core import set_clock  # noqa: E402
from osmia.research.data import import_price_csv, load_price_matrix  # noqa: E402
from osmia.research.promotion import get_active  # noqa: E402
from osmia.research.replay import StrategySpec, get_panel  # noqa: E402
from osmia.signals import get_pair_zscores, get_raw_anomalies  # noqa: E402
from osmia.sources.market import _default_ob_metrics  # noqa: E402
from osmia.store import init_db  # noqa: E402

_utf8_console()
DEMO_PRICES = ROOT / 'demo' / 'prices_5m.csv.gz'
RESEARCH_DB = str(HOME / 'research' / 'market_data.duckdb')
TRADING_DB = str(HOME / 'trading' / 'market_data.duckdb')
W = 92


def stage(n: int, title: str, say: str) -> None:
    if args.pause and n > 1:
        input('\n  [Enter] next stage ')
    print('\n' + '=' * W)
    print(f' STAGE {n} — {title}')
    print('=' * W)
    print(textwrap.fill(say, W, initial_indent='  ', subsequent_indent='  '))
    print('-' * W)


def show(df: pd.DataFrame, n: int = 8) -> None:
    print(textwrap.indent(df.head(n).to_string(index=False), '  '))


def use_db(path: str) -> None:
    config.DB_PATH = path
    config.BALANCES_FILE = str(Path(path).parent / 'balances.json')


def last_prompt(marker: str):
    for p, r in reversed(mock_llm.PROMPTS if not args.real_llm else []):
        if marker in p:
            return p, r
    return None, None


t0 = time.time()

# ── preparation: all slow work happens here, before stage 1 ────────────────
print('\n  Preparing the demo (about 30 seconds)...', flush=True)
use_db(RESEARCH_DB)
con = duckdb.connect(RESEARCH_DB)
init_db(con)
n = import_price_csv(con, DEMO_PRICES)
info = con.execute("SELECT MIN(timestamp), MAX(timestamp), COUNT(DISTINCT asset_id) FROM market_history").fetchone()
prices = load_price_matrix(con, bar_minutes=5)
alldf = con.execute("SELECT timestamp, asset_id, price_usd FROM market_history ORDER BY timestamp").df()
con.close()

# the research cycles run in the background while stages 1-4 are presented
import subprocess  # noqa: E402
research_log = HOME / 'research.log'
research_proc = subprocess.Popen(
    [sys.executable, str(ROOT / 'scripts' / '_demo_research.py'), '1' if args.fast else '2'],
    stdout=open(research_log, 'w', encoding='utf-8'), stderr=subprocess.STDOUT, env=os.environ.copy())

spec = StrategySpec(step_minutes=5)
panel = get_panel(prices, spec)
start = len(panel.steps) - 7 * 288
best = None
for i in range(max(0, start), len(panel.steps) - 1):
    for j in range(len(panel.pairs)):
        z, zr = panel.z[i, j], panel.z_recent[i, j]
        if z == z and zr == zr and zr < spec.z_entry and (best is None or z < best[0]):
            best = (z, i, j)
_, bi, bj = best
T = panel.step_time(bi)
hist = alldf[alldf['timestamp'] <= T]
future = alldf[alldf['timestamp'] > T]
use_db(TRADING_DB)
con = duckdb.connect(TRADING_DB)
init_db(con)
con.execute("INSERT INTO market_history (timestamp, asset_id, price_usd) SELECT * FROM hist")
cands = get_raw_anomalies(con)
pair = cands.iloc[0]['pair']
live_z = get_pair_zscores(con, [pair])[pair]
last_px = {a: float(p) for a, p in con.execute(
    "SELECT asset_id, price_usd FROM market_history WHERE timestamp = ?", [T]).fetchall()}
con.close()
(HOME / 'trading' / 'balances.json').write_text(json.dumps(
    {'USDT': 2000.0, **{a: round(1000.0 / p, 8) for a, p in last_px.items() if p}}))
print('  Ready.' + ('  Press Enter to begin.' if args.pause else ''), flush=True)
if args.pause:
    input()

# ── 1. data ──────────────────────────────────────────────────────────────────
stage(1, 'DATA', 'Osmia stores market data in one DuckDB file. For the demo we load 21 days of '
      'real, public 5-minute prices for 14 coins (the same format live ingestion writes).')
print(f"  loaded {n:,} rows · {info[2]} assets · {info[0]:%Y-%m-%d} → {info[1]:%Y-%m-%d}")
print('  last prices:')
show(prices[['BTC', 'ETH', 'SOL', 'DOGE']].tail(3).reset_index().round(4), 3)

# ── 2. signal ────────────────────────────────────────────────────────────────
stage(2, 'SIGNAL', 'For every pair BASE/QUOTE we compute a robust z-score of log(BASE/QUOTE) '
      'over the last 24h (median and MAD, so spikes cannot fake a signal), and require it to '
      'hold over the last 2h too. We rewind the clock to the biggest dislocation in the last '
      'week, chosen by z-score alone, without looking at what happened next.')
print(f"  clock rewound to {T:%Y-%m-%d %H:%M} UTC; biggest dislocation then: "
      f"{panel.pairs[bj][0]}/{panel.pairs[bj][1]}  z = {panel.z[bi, bj]:+.2f}")
print('  dislocated pairs right now (z below -2 on both windows):')
show(cands[['pair', 'z_score', 'ratio', 'mean_ratio', 'sample_count']], 5)
print(f"\n  one definition: live z for {pair} = {live_z:+.3f}, research replay z = "
      f"{panel.z[bi, panel.pairs.index(tuple(pair.split('/')))]:+.3f}")
print('  paper ledger seeded with ~$1,000 of each coin (paper money).')

# ── 3. trading ───────────────────────────────────────────────────────────────
stage(3, 'TRADING LOOP', 'Statistics found the candidates; now the LLM judges them. It sees the '
      'ranked table plus market context and must answer in JSON. Its answer is parsed and '
      'checked (it can only pick a listed pair), then code does sizing and risk gates. Watch '
      'whether the gates let it through: a deep z-score alone is not enough.')
if not args.online:
    agent.fetch_market_context = lambda: {'fng_value': 50, 'fng_label': 'Neutral', 'headlines': []}
    agent.fetch_macro_context = lambda: {}
    agent.fetch_all_news = lambda assets: []
    agent.fetch_order_book_metrics = lambda b, q, n: _default_ob_metrics()
set_clock(T)     # the live loop reads time via core.utcnow(); here it follows the data
print(f"  clock pinned to the data: {T:%Y-%m-%d %H:%M} UTC. Gates are the production settings "
      f"(confidence >= {agent.MIN_CONFIDENCE_TRADE}/10).")
osmia(['--analyze'])
p, r = last_prompt('[rank 1]')
if p:
    print('\n  --- prompt excerpt sent to the LLM ---')
    for line in p.splitlines():
        if line.strip().startswith('[rank') or line.startswith('JSON:') or line.startswith('Rules:'):
            print('  ' + line[:W])
    print('  --- LLM reply ---\n  ' + r.splitlines()[0][:W * 2])
con = duckdb.connect(TRADING_DB, read_only=True)
print('\n  logged verdict + paper trade:')
show(con.execute("SELECT top_pair, action, confidence_score, z_score FROM llm_verdicts").df(), 3)
show(con.execute("SELECT sell_asset, buy_asset, notional_usd, total_cost_usd, status FROM fantasy_trades").df(), 3)
con.close()

# ── 4. exits + learning ──────────────────────────────────────────────────────
stage(4, 'EXITS AND LEARNING', 'We fast-forward the clock. Each cycle re-checks open trades: '
      'reverted (z back above the exit level), stop-loss, time limit, news veto, plus a short '
      'LLM review. After 24h the original verdict is scored against what the market actually '
      'did, which updates that pair\'s reputation for future ranking.')
con = duckdb.connect(TRADING_DB)
for hours in (6, 25, 37, 74):
    upto = T + pd.Timedelta(hours=hours)
    chunk = future[future['timestamp'] <= upto]
    con.execute("INSERT OR IGNORE INTO market_history (timestamp, asset_id, price_usd) SELECT * FROM chunk")
    con.close()
    print(f"\n  >>> clock now {upto:%Y-%m-%d %H:%M} UTC (+{hours}h)")
    set_clock(upto)
    osmia(['--analyze'])
    con = duckdb.connect(TRADING_DB)
con.close()
osmia(['--outcomes'])
con = duckdb.connect(TRADING_DB, read_only=True)
print('\n  trades after fast-forward:')
show(con.execute("SELECT timestamp, sell_asset, buy_asset, status, close_reason, "
                 "round(pnl_pct, 3) AS pnl_pct FROM fantasy_trades ORDER BY timestamp").df(), 8)
print('\n  scored LLM verdicts (outcome = BASE/QUOTE move over the next 24h):')
show(con.execute("SELECT timestamp, top_pair, action, confidence_score, round(outcome_pct, 3) AS outcome_pct "
                 "FROM llm_verdicts WHERE outcome_pct IS NOT NULL ORDER BY timestamp").df(), 8)
con.close()
set_clock(None)

# ── 5. research ──────────────────────────────────────────────────────────────
stage(5, 'RESEARCH LOOP', 'Now the part that makes it a research system. History is split into '
      'train (70%) and a hidden holdout (30%). The LLM sees only training evidence and proposes '
      'hypotheses; each is clamped into a bounded spec and pre-registered BEFORE testing; then '
      'replayed on the holdout against random pairs held over the same entry and exit times. '
      'Verdicts use false-discovery-adjusted q-values.')
use_db(RESEARCH_DB)
if research_proc.poll() is None:
    print('  (finishing the research cycles...)', flush=True)
research_proc.wait()
print(research_log.read_text(encoding='utf-8').rstrip())

# ── 6. promotion ─────────────────────────────────────────────────────────────
stage(6, 'PROMOTION', 'An accepted hypothesis would become the live strategy: the trading loop '
      'adopts its entry rule and exits. Here is what the evidence supports right now.')
con = duckdb.connect(RESEARCH_DB, read_only=True)
show(con.execute("""SELECT h.author, json_extract_string(h.spec, '$.name') AS name, h.status,
                           r.n, round(r.mean_pct, 3) AS mean_pct, round(r.diff_vs_random, 3) AS vs_random,
                           round(r.q_value, 3) AS q
                    FROM hypotheses h JOIN strategy_results r
                      ON r.hypothesis_id = h.hypothesis_id AND r.segment = 'holdout'
                    ORDER BY h.created_at""").df(), 12)
spec_now, rec = get_active(con)
con.close()
print(f"\n  live trader uses: {'PROMOTED ' + rec['hypothesis_id'] if rec else 'the default strategy'}"
      f"  (z < {spec_now.z_entry}, {spec_now.window_hours:g}h window)")
print('  "inconclusive" is the honest answer on 3 weeks of data: no idea beat random after fees.')

# ── 7. dashboard ─────────────────────────────────────────────────────────────
stage(7, 'DASHBOARD', 'The same database, served read-only by FastAPI: overview, every '
      'hypothesis with its frozen spec and q-value, the journal, and a replay sandbox.')
print(f"  demo finished in {time.time() - t0:.0f}s.")
cmd = f'OSMIA_HOME="{HOME / "research"}" python -m osmia --serve'
if args.serve:
    print('  starting the dashboard on http://localhost:8000  (Ctrl-C to stop)')
    osmia(['--serve', '--port', '8000'])
else:
    print(f"  open it with:\n    {cmd}\n  then visit http://localhost:8000")
