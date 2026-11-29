# Code tour

A file-by-file guide for explaining the code, in the order data flows through it. Each section has what the file does, the functions to point at, and the questions people tend to ask, with short answers.

> Fastest way to open a function: search the repo for `def <name>`.

---

## 1. `osmia/config.py` — settings and constants

- **What:** every setting in one place. Paths, the LLM endpoint and the exchange come from env vars (`OSMIA_*`, loaded from `.env`); trading constants are plain module constants (`ZSCORE_BUY_THRESH`, `SIGNAL_WINDOW_HOURS`, sizing percentages…).
- **Point at:** `LLM_PROVIDER / LLM_URL / LLM_MODEL`, `EXCHANGE_ID`, `SIGNAL_WINDOW_HOURS = 24`, `SIGNAL_RECENT_HOURS = 2`.
- **Q: Why are some settings read as `config.X` at call time?** So tests, the scheduler and the demo can switch databases or LLM endpoints without re-importing. `from .config import DB_PATH` would freeze the value at import time.

## 2. `osmia/core.py` — pure helpers

- **What:** functions with no I/O, which makes them easy to test.
- **Point at:**
  - `parse_llm_verdict` / `_extract_json`: find the first JSON object in any LLM reply (plain, pretty-printed or inside ``` fences); anything unrecognised becomes `pass`.
  - `normalize_action`: only `accumulate | watch | pass`; everything else becomes `pass`.
  - `trade_pnl`: P&L = value of the bought leg now − value of the sold leg now. This measures the *ratio* move, not overall market drift.
  - `sanitize_insight`: bounds what an LLM report can do to sizing (magnitude ≤ 0.5, sign comes from the signal, no global "ALL").
  - `count_keywords`, `mentions_asset`: whole-word matching ("sec" ≠ "second", "ADA" ≠ "Canada").
  - `mad_zscore`: (x − median) / (1.4826 · MAD).
- **Q: Why median/MAD instead of mean/stdev?** Crypto prices have fat tails; one spike inflates the stdev and hides real signals, or creates phantom −20σ ones. The median and MAD barely move with outliers. 1.4826 makes the MAD comparable to a standard deviation.

- **Q: How do you replay the live loop on old data?** `core.set_clock()` pins `utcnow()`, which the trading and learning loops use for timestamps, cooldowns, time-limit exits and 24h outcome scoring. `scripts/demo.py` fast-forwards that clock through real history.

## 3. `osmia/store.py` — the database

- **What:** DuckDB schema (`DDL_*` strings), `init_db` (idempotent: `CREATE TABLE IF NOT EXISTS` + `_add_col_if_missing` migrations), `get_conn` (retries while another process holds the lock).
- **Q: Why DuckDB?** It's analytical: pivots and window scans over millions of rows in one file, with no server to run. The trade-off is a single writer, handled by running jobs sequentially (`--run`) and letting the dashboard read a snapshot.
- **Q: Migrations?** Additive, run on every start: new tables and columns only, never destructive. That's enough for a single-tenant tool; a team product would use a migration tool.

## 4. `osmia/llm.py` — the only door to an LLM

- **Point at:**
  - `chat()`: one function for every LLM call. Providers are `_chat_openai` (any OpenAI-compatible endpoint: local Qwen, Ollama, vLLM, OpenRouter) and `_chat_anthropic` (official SDK, with server-side fallbacks).
  - `cache_get/cache_put`: a sqlite cache keyed by hash(provider, model, prompt). `readonly` mode powers the public demo for free.
  - `ask_verdict`, `ask_insights`, `ask_report`: each turns failure into a safe default ("pass", `[]`, a message).
  - `ping_llm`: reachability without a billed call (`/models`, `/health`).
- **Q: What if the LLM is down?** Every call degrades: no LLM means no trades and a heuristic research proposer, never a crash.

## 5. `osmia/sources/` — data in

- `market.py`:
  - `make_exchange()` builds any ccxt exchange from `OSMIA_EXCHANGE` (Binance returns HTTP 451 to US and most cloud IPs).
  - `ingest()` writes tickers for a top-50 watchlist every 5 minutes.
  - `fetch_order_book_metrics()` measures spread, depth and slippage before sizing.
- `news.py`: CoinDesk RSS, Reddit and DeFiLlama, matched per asset; the token-unlock calendar drives "heightened mode"; `check_news_veto` exits on "hack / delist / SEC…" headlines.
- `sentiment.py`: a Fear & Greed composite. Retail (alternative.me / CMC / CoinGecko), institutional (ETF flows) and on-chain (hash ribbon).
- **Q: Why did you remove some sentiment inputs?** They didn't measure anything. Two on-chain inputs were constants (CryptoQuant needs a paid key; the mempool API doesn't return the fields the code read), and the "trader" cohort fed the bot's own LLM confidence back in as market sentiment, which is circular.

## 6. `osmia/signals.py` — THE signal

- **Point at:**
  - `pair_signal(log_ratio, current, recent_hours)`: the single definition of the signal. It returns (z over 24h, z over the last 2h, n).
  - `get_raw_anomalies(con, relaxed_assets, spec)`: scans every directional pair and keeps those below `spec.z_entry` on both windows, honouring the spec's quote filter and BTC-regime filter.
  - `build_candidates`: adds persistence, z-velocity, reputation and trend slope, and ranks by `rule_based_score`.
  - `derive_confidence`: 0–10 from how far the winner leads the field, spread, reputation, trend and F&G.
- **Q: Why the 2-hour confirmation window?** A long-window z can be very negative simply because a coin has been bleeding for days. That's a trend, and there is nothing to revert to. Requiring the dislocation to also hold over the last 2 hours filters it out.
- **Q: Why log ratios?** ln(A/B) = −ln(B/A), so the two directions mirror each other, and returns add up over time.

## 7. `osmia/agent.py` — the trading cycle

- **Point at:** `analyze_pairs`, in order:
  1. fetch context (the DB connection is released during network calls);
  2. `get_active(con)` reads the promoted research strategy;
  3. `build_candidates(..., spec)`;
  4. `build_pair_prompt` (headlines labelled untrusted);
  5. `ask_verdict`;
  6. `derive_confidence`;
  7. sizing: `signal_weighted_notional` × macro multiplier × report insights;
  8. gates: minimum size, expected profit > fees, order-book spread, cooldown, max open;
  9. `execute_fantasy_pair_trade` (sell QUOTE, buy BASE);
  10. `evaluate_open_positions` (LLM HOLD/EXIT review).
- **Q: What stops the LLM doing something stupid?** It can only pick a pair from the candidate list; only `accumulate` trades; size and exits are computed by code, not the model; and it's all paper money.
- **Q: The function is long.** Yes, it's the oldest code. It reads top to bottom as the pipeline above. The fiat cycle (`analyze_fiat`) duplicates parts of it; that's listed as a known limitation.

## 8. `osmia/portfolio.py` — the paper ledger

- **Point at:**
  - `execute_fantasy_pair_trade`: computes the quantities, with fees taken out of what is bought.
  - `_auto_close_trades(..., exit_spec)`: stop-loss → profit-take/z-crossback → max hold → news veto. With a promoted spec, the exits are exactly what research tested.
  - `_settle_closed_to_usdt`: closes positions back into the USDT ledger.
- **Q: How is P&L measured?** Against holding what you sold. If BTC and SOL both rise 20%, a SOL-for-BTC swap made nothing, and `trade_pnl` says so (there's a test).

## 9. `osmia/learning.py` — live feedback

- **Point at:**
  - `score_outcomes`: 24h after each `accumulate` verdict, its BASE/QUOTE ratio change is recorded. That feeds `_refresh_pair_reputation` (in `store.py`) and `reputation_score`, which can now go negative.
  - `run_report`: the LLM writes a recap and bounded insights.
- **Q: Isn't reputation a feedback loop that can overfit?** It's bounded (tanh), needs ≥ 3 samples, and it only nudges ranking and size. The *research* loop, not reputation, is where claims get tested properly.

## 10. `osmia/research/` — the research system

- `replay.py`:
  - `StrategySpec` is the hypothesis format (`BOUNDS`, `sanitize_spec`).
  - `ZPanel` precomputes z for every pair at every step from bars ≤ t, vectorised with NumPy.
  - `replay()` simulates entries and exits net of fees.
  - `matched_random()` is the null baseline.
- `stats.py`:
  - `summarize` and `compare` use the day-block bootstrap (2,000 resamples of whole days) and give a one-sided p.
  - `bh_adjust` computes Benjamini–Hochberg q-values.
  - `verdict` is the fixed rule.
- `hypotheses.py`: `build_proposal_prompt` contains train evidence only; `propose_llm` clamps everything; `propose_heuristic` is the labelled fallback.
- `loop.py`: `run_research_cycle` runs it end to end; `_tested_context` hides holdout outcomes from the proposer.
- `promotion.py`: `update_active_strategy` / `get_active` connect research to the live trader.
- `journal.py`: the LLM writes up the final numbers; there's a factual fallback.
- **Q: How do you know there's no lookahead?** `test_replay_has_no_lookahead` runs the replay on data truncated at time T and on the full data, and checks every entry before T is identical.
- **Q: Why a matched random baseline instead of buy-and-hold?** Buy-and-hold answers "did the market go up?". The question is whether *choosing this pair* beats choosing *any* pair at the same moment for the same duration. A naive random baseline made every strategy look good; that bug was found and fixed.
- **Q: Why FDR, and why across cycles?** Test 20 ideas at 5% and about one passes by luck. Benjamini–Hochberg controls the expected share of false acceptances. Including earlier cycles that used an overlapping holdout means re-running research on the same data can't eventually "find" a winner by brute force.
- **Q: Why only 20 trades minimum?** It's a floor that rejects anecdotes. The day-block CI and the q-value do the real work.

## 11. `osmia/web/` — the dashboard

- `app.py`:
  - `create_app()` with read-only endpoints;
  - `POST /api/replay` (clamped, rule selector only, one at a time, cached, rate-limited per client);
  - the `security_headers` middleware (CSP etc.);
  - a warm-up thread that builds the z-panel at startup.
- `db.py`: `read_conn()` opens the DB read-only, or the snapshot when the scheduler holds the lock.
- `static/`: plain JS (no build step). Chart.js, marked and DOMPurify are pinned with SRI hashes; the LLM-written journal is sanitised.
- **Q: Why no React?** Four views and no client state worth a framework; plain JS means no build step and a tiny attack surface.

## 12. Operations: `scheduler.py`, `cli.py`, `backup.py`, `demo.py`, Docker, CI

- `cli.main(argv)`: every job is a flag, so systemd, Docker, the scheduler and the demo all run the same code path.
- `scheduler.run_forever`: one process, jobs sequential, failures logged, not fatal.
- `Dockerfile`: pinned wheels (`requirements.lock`), the demo DB built at image build time, a non-root user, a health check.
- `.github/workflows/ci.yml`: tests on Python 3.10 and 3.12, lint, then builds the image and probes `/api/health`, `/api/overview` and a replay.

---

## Tough questions, straight answers

| Question | Answer |
|---|---|
| Does it make money? | No evidence yet. On the 21-day demo window nothing beats random after fees, and the system reports exactly that. The project is about measuring that honestly. |
| What did the old "~70% accuracy" mean? | It was a signal hit rate from the old system, which also had a trade-direction bug and no baseline. It isn't a claim this version makes; the research loop is how you'd re-measure it. |
| Biggest bug you found? | Pair trades bought the wrong side: the signal said BASE was cheap and the code sold BASE. Fixed and tested in v1.5. Second: a random baseline that churned fees and made everything look good. |
| What would you do next? | More data (months, not weeks); walk-forward evaluation with several holdouts; merge the fiat cycle into the pair pipeline; measure the LLM layer's added value with recorded live picks. |
| How much is the LLM actually doing? | In trading it judges and vetoes among statistical candidates; in research it proposes hypotheses. Neither can bypass the gates. Its trading value is measured by replaying its logged picks against rule and random (`live-llm-picks`). |
| Why paper trading? | It's a research system. Real orders add custody, key security and legal risk without changing what's being learned. |
| What did you personally build? | (Say what's true for you: the original v0.2–v1.4 system was co-built; the rebuild, correctness fixes, research layer, dashboard, deployment and docs are in this repository's history.) |
