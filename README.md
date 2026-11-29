# Osmia

**An autonomous LLM research system for crypto markets.** It proposes trading hypotheses, pre-registers them, tests them on data it has never seen against a fair random baseline, and only puts the ideas that survive into its (paper) trading loop.

[![CI](https://github.com/GuoGuoLinLinRanger/Osmia/actions/workflows/ci.yml/badge.svg)](https://github.com/GuoGuoLinLinRanger/Osmia/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Paper trading only](https://img.shields.io/badge/orders-paper%20only-green)

![Osmia dashboard](docs/img/overview.png)

> Paper trading only. Osmia never places real orders and holds no exchange keys.

## What it does

1. **Watches the market.** It ingests prices for a top-50 crypto watchlist every 5 minutes and spots pairs whose price ratio has moved unusually far from normal (a robust z-score).
2. **Trades on paper with an LLM in the loop.** Statistics find the candidates; an LLM (a local Qwen, or Claude) reads the news and judges them; hard risk rules size and gate every paper trade.
3. **Researches its own strategy.** Every day the LLM proposes new hypotheses ("pairs quoted in BTC revert more reliably"). Osmia freezes each one, tests it on a held-out period, and accepts it only if it beats random pair picks after fees **and** survives a false-discovery correction. The winner becomes the live strategy; failures are written up in a research journal.

The point of the project is the last step: **an LLM that is allowed to have ideas but not to grade its own homework.**

## How it works

```mermaid
flowchart LR
    D[(Market data<br/>DuckDB)] --> S[Signal:<br/>robust z of log ratio]
    S --> L[LLM judges<br/>candidates] --> P[Paper trade]
    D --> H[LLM proposes<br/>hypotheses]
    H --> R[Pre-register] --> T[Replay on holdout<br/>vs matched random]
    T --> F[FDR-controlled<br/>verdict] --> A[Promote winner]
    A -- active strategy --> S
    P --> D
```

| Safeguard | What it prevents |
|---|---|
| Pre-registration: spec and verdict rule frozen before testing | choosing the test after seeing the result |
| Train / holdout split; the LLM never sees holdout outcomes | tuning to the answer |
| Matched random baseline: same entry/exit times, random pair | "it made money because the market went up" |
| Fees and spread in every return; no-lookahead replay (tested) | strategies that only work on paper |
| Day-block bootstrap confidence intervals | over-confidence from correlated trades |
| Benjamini–Hochberg FDR over every test on an overlapping holdout | false discoveries from testing many ideas |
| One signal function shared by live trading and research (tested) | research results that don't describe the live system |

The full method, step by step: **[docs/RESEARCH_METHOD.md](docs/RESEARCH_METHOD.md)**.

## Results, honestly

On the bundled demo window (21 days, 14 assets, 5-minute bars), the default strategy **does not beat** random pair picks after fees: the difference is about zero and the confidence interval straddles it. No hypothesis has been accepted. With three weeks of data that is the expected answer, and the system reports it rather than dressing it up. What the project demonstrates is a research loop that can say *no*.

## Try it

```bash
pip install -e ".[web]"
python -m osmia --demo-build      # load the bundled public prices, run 3 research cycles
python -m osmia --serve           # http://localhost:8000
```

Or with Docker, where the research database is built into the image:

```bash
docker compose up --build         # http://localhost:8000
```

A narrated run through every layer (data → signal → LLM trading → exits → research → promotion), offline with a labelled mock LLM: `python scripts/demo.py`.

The **Try a strategy** tab lets anyone change the strategy's parameters and replay it against the matched random baseline.

| Hypotheses | Try a strategy |
|---|---|
| ![Hypotheses tab](docs/img/hypotheses.png) | ![Try a strategy tab](docs/img/try.png) |

## Repository map

```
osmia/                 the package
  config.py            settings (env) + every trading constant
  core.py              pure helpers: parsing, matching, P&L, thresholds
  store.py             DuckDB schema and migrations
  llm.py               the only LLM client (OpenAI-compatible or Anthropic) + cache
  sources/             exchange, news, sentiment ingestion
  signals.py           THE pair signal, candidates, confidence
  portfolio.py         paper ledger and exits
  agent.py             the trading cycle (prompt -> verdict -> gates -> trade)
  learning.py          live outcome scoring and LLM feedback insights
  research/            replay, stats, hypotheses, loop, promotion, journal
  web/                 FastAPI dashboard (read-only) + static page
  scheduler.py cli.py  entry points
tests/                 65+ tests: no lookahead, live = research signal, FDR, security headers…
demo/                  bundled public price data for the demo
docs/                  architecture, research method, security, operations
deploy/                systemd units for a home server
examples/              sample paper-ledger balances
history/               the original single-file versions (v0.2 -> v1.5)
Dockerfile, docker-compose.yml, fly.toml, requirements.lock
```

## Documentation

| Doc | Read it for |
|---|---|
| [DEMO.md](docs/DEMO.md) | presenting it: setup checklist, 10-minute talk track, backup plan |
| [CODE_TOUR.md](docs/CODE_TOUR.md) | file-by-file tour with the questions people ask |
| [WALKTHROUGH.md](docs/WALKTHROUGH.md) | **start here**: how it works in plain words, then technically; how to demo it; how it was built |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | how the pieces fit, and why each design decision was made |
| [RESEARCH_METHOD.md](docs/RESEARCH_METHOD.md) | exactly how a hypothesis is tested and judged |
| [SECURITY.md](docs/SECURITY.md) | threat model: secrets, prompt injection, LLM output, web |
| [OPERATIONS.md](docs/OPERATIONS.md) | configuration, CLI, scheduler, Docker, Fly.io, systemd |

## Tech stack

Python 3.10+ · DuckDB · pandas / NumPy · ccxt · FastAPI + vanilla JS + Chart.js · any OpenAI-compatible LLM (local Qwen) or Claude · Docker · Fly.io · GitHub Actions (tests, lint, image build and probe)

## Status and limitations

Working: data ingestion, the trading loop, the research loop with promotion, the dashboard, Docker and CI. Known limits are listed openly at the end of [ARCHITECTURE.md](docs/ARCHITECTURE.md#known-limitations): replay fills at bar close, the short demo window, live-only layers that the replay doesn't model, and the fiat cycle that still duplicates the pair cycle.

## Credits

Co-built by Tianyi Tong and Eric Soulliage. The original system (v0.2–v1.4, in `history/`) ran on a home server; v1.5+ is the rebuilt package, research layer and public demo.
