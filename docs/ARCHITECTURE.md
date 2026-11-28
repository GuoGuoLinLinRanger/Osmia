# Architecture

Osmia is one Python package (`osmia/`), one DuckDB file, and one process per role. This page explains how the pieces fit and **why each design decision was made**.

## The two loops

Osmia runs two loops over the same database:

- **The trading loop** (every 10 minutes) finds pairs whose price ratio is unusually low, asks an LLM to judge the best candidate, and opens a **paper** trade.
- **The research loop** (daily) asks the LLM for new hypotheses about *how* to trade, tests them honestly on data the LLM never saw, and promotes a winner into the trading loop.

```mermaid
flowchart LR
    subgraph sources[Data sources]
        EX[Exchange via ccxt<br/>tickers, OHLCV, order book]
        NEWS[CoinDesk RSS, Reddit,<br/>DeFiLlama, token unlocks]
        SENT[Fear & Greed,<br/>ETF flows, CoinGecko]
    end
    DB[(DuckDB<br/>one file)]
    EX --> DB
    NEWS --> DB
    SENT --> DB

    subgraph trade[Trading loop · every 10 min]
        SIG[signals: robust z of<br/>log BASE/QUOTE] --> LLM1[LLM judges<br/>top candidates] --> GATE[sizing + risk gates] --> PAPER[paper trade]
    end
    subgraph research[Research loop · daily]
        PROP[LLM proposes<br/>hypotheses] --> REG[pre-register] --> REP[replay on holdout<br/>vs matched random] --> FDR[FDR verdict] --> PROMO[promote winner]
    end
    DB --> SIG
    DB --> PROP
    PAPER --> DB
    PROMO -- active strategy --> SIG
    DB --> WEB[FastAPI dashboard<br/>read-only]
```

## Module map

Imports only point downward in this table (no cycles; checked when the package was split).

| Layer | Module | Responsibility |
|---|---|---|
| Foundation | `config.py` | Env-driven settings (`OSMIA_*`) and every trading constant in one place |
| | `core.py` | Pure functions: pair ids, LLM-output parsing, keyword matching, `trade_pnl`, threshold math |
| | `store.py` | DuckDB schema, idempotent migrations, `get_conn()` with lock retry |
| | `llm.py` | The only place that talks to an LLM: `chat()` for OpenAI-compatible endpoints or Anthropic, plus a response cache |
| Data | `sources/market.py` | Exchange ingest/backfill/order book (`make_exchange()` honours `OSMIA_EXCHANGE`) |
| | `sources/news.py` | News, token unlocks, news veto, headline sentiment |
| | `sources/sentiment.py` | Macro context and the Fear & Greed cohorts |
| Trading | `signals.py` | **The** pair signal (`pair_signal`), candidates, confidence |
| | `portfolio.py` | Paper ledger: sizing, open/close/settle, exits |
| | `agent.py` | The trading cycles: prompt → LLM verdict → gates → paper trade |
| | `learning.py` | Live outcome scoring, reputation, LLM report and insights |
| Research | `research/replay.py` | `StrategySpec`, no-lookahead replay, `matched_random` baseline |
| | `research/stats.py` | Day-block bootstrap, p-values, Benjamini–Hochberg, the verdict rule |
| | `research/hypotheses.py` | LLM / heuristic proposals, clamped into specs |
| | `research/loop.py` | One research cycle, end to end |
| | `research/promotion.py` | Research → live: the active strategy |
| | `research/journal.py` | The research notebook |
| Serving | `web/` | FastAPI JSON API + static dashboard |
| | `scheduler.py`, `cli.py`, `backup.py`, `demo.py` | Entry points and operations |

## One research cycle

```mermaid
sequenceDiagram
    participant L as research/loop
    participant D as DuckDB
    participant M as LLM
    participant R as replay + stats
    L->>D: load 5-min price matrix
    L->>L: split in time: train | holdout (latest 30%)
    L->>R: default strategy + baselines on TRAIN only
    L->>D: past hypotheses (outcomes only if their data ended before this holdout)
    L->>M: training evidence -> propose N hypotheses
    M-->>L: JSON proposals
    L->>L: sanitize_spec(): clamp every parameter into bounds
    L->>D: pre-register (frozen spec, timestamp, status=registered)
    loop each hypothesis
        L->>R: replay on holdout, then matched random baseline (5 seeds)
        R-->>L: mean, 95% CI, one-sided p
    end
    L->>D: p-values of every hypothesis on an overlapping holdout
    L->>R: Benjamini-Hochberg -> q-values -> verdicts
    L->>D: results, verdicts, retirements, active strategy
    L->>M: write the journal entry from final numbers
```

## Key decisions and why

| Decision | Why | Trade-off accepted |
|---|---|---|
| **Paper trading only** | The goal is research. Real orders would add custody, key management and legal risk with no research value. | No real fills; replay assumes bar-close fills and an assumed spread. |
| **Statistics find candidates, the LLM judges them** | A pure statistical screener can't read "SEC sues X"; a pure LLM trader hallucinates conviction. Each covers the other's blind spot, and hard rails wrap both. | The LLM's contribution has to be measured separately (it is: the live LLM's logged picks are replayed as an ablation). |
| **Robust z-score (median / MAD) of the log ratio** | Crypto returns are fat-tailed; mean/stdev z-scores produced phantom −20σ "signals". The log ratio is symmetric (A/B vs B/A), and the median/MAD is robust to outliers. | Slower to react than an EWMA. |
| **One signal function for live and research** | Research verdicts are only meaningful if they test what live trading does. `signals.pair_signal` and `research/replay.py` share the definition, and a test checks they agree. | Live data is minute-level, replay uses 5-minute bars; the test bounds the difference. |
| **Pre-registration + fixed verdict rule** | Choosing the test after seeing the data invites p-hacking. The spec and rule are frozen before any holdout replay. | Fewer "wins". That is the point. |
| **Matched random baseline** | The honest question is "does choosing *this* pair beat choosing *a* pair at the same moment?". Same entry/exit times, random other pair. An earlier version let random pairs use the strategy's own exits; they churned fees and flattered every strategy. | Needs several seeds to reduce noise. |
| **Day-block bootstrap** | Trades on the same day share market conditions; resampling whole days gives honest (wider) intervals. | Wide intervals on short data windows. |
| **Benjamini–Hochberg over every hypothesis on an overlapping holdout** | Testing many ideas at 95% guarantees false positives. Including earlier cycles on the same data also prices in holdout re-use. | Acceptance gets harder as research continues on the same data, by design. |
| **LLM output is data, never instructions** | Every LLM reply is parsed (`parse_llm_verdict`, `sanitize_insight`, `sanitize_spec`) into bounded values. Only `action == "accumulate"` can trade. | Some valid but unusual LLM answers become "pass". |
| **DuckDB, single file** | Analytical queries (pivots, window scans) on one file with zero ops. | One writer at a time: the scheduler runs jobs sequentially; the dashboard reads a snapshot. |
| **Single process scheduler (`--run`) *and* systemd units** | Containers have no systemd; a home server benefits from per-job units and journald. Both run the same CLI. | Two deployment paths to document. |
| **Demo DB built into the image** | Strangers can try it instantly, with no keys and no LLM bill. | The demo shows recorded/heuristic research, not a live LLM. |

## Data model (main tables)

| Table | Written by | Holds |
|---|---|---|
| `market_history` | ingest / demo import | price, volume, spread per (minute, asset) |
| `llm_verdicts` | trading loop | every LLM verdict and its later outcome |
| `fantasy_trades`, `fantasy_balances`, `exit_log` | trading loop | the paper ledger |
| `hypotheses` | research loop | pre-registered specs, statements, verdicts |
| `strategy_results` | research loop | train/holdout stats, p- and q-values, equity curves |
| `research_runs`, `research_journal` | research loop | cycle metadata and the notebook |
| `bot_state` | research / trading | `active_strategy` (the promoted spec), heightened-mode flags |

## Known limitations

These are deliberate scope limits or open work, stated so nobody has to discover them:

- **Replay realism:** fills at the bar close, fees plus an assumed 0.05% spread, no market impact.
- **Short demo window:** 21 days of 5-minute data gives wide confidence intervals; most verdicts there are honestly "inconclusive".
- **Pair and fiat cycles** in `agent.py` are still two similar code paths (the fiat path is not part of research).
- **Live-only layers** (LLM verdict, news veto, F&G-adaptive exits when nothing is promoted) are not part of the replay; the LLM layer is measured by replaying its logged picks.
- **Sentiment sources** (ETF flows via a public page scrape, Reddit) can be blocked from cloud IPs; every source degrades to neutral.
