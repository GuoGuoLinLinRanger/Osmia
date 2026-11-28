# Operations

How to configure, run and deploy Osmia. For *why* it is built this way, see [ARCHITECTURE.md](ARCHITECTURE.md).

## Install

```bash
pip install -e ".[dev,web]"         # Python 3.10+; add ,anthropic to use Claude
cp .env.example .env                 # then edit
python -m pytest -q                  # tests: in-memory DuckDB, no network
```

## Configuration (`.env` in `OSMIA_HOME`, default: repo root)

| Variable | Default | Purpose |
|---|---|---|
| `OSMIA_HOME` | repo root | where the DB, backups, snapshot and `.env` live |
| `OSMIA_LLM_PROVIDER` | `openai` | `openai` = any OpenAI-compatible endpoint (local Qwen via llama.cpp/vLLM/Ollama, OpenRouter…); `anthropic` = Claude via the official SDK |
| `OSMIA_LLM_URL`, `OSMIA_LLM_MODEL`, `OSMIA_LLM_API_KEY` | local Qwen | endpoint, model, optional Bearer key |
| `ANTHROPIC_API_KEY` | – | for `OSMIA_LLM_PROVIDER=anthropic` |
| `OSMIA_LLM_CACHE` | `off` | `readwrite` records LLM answers; `readonly` serves only recorded answers (the public demo) |
| `OSMIA_EXCHANGE` | `binance` | any ccxt id. Binance returns HTTP 451 to US and most cloud IPs: use `binanceus`, `kraken`, `coinbase` there |
| `OSMIA_DISCORD_WEBHOOK` | – | optional alerts |
| `CMC_API_KEY` | – | optional CoinMarketCap Fear & Greed feed |

Starting holdings for the paper ledger: copy `examples/balances.example.json` to `$OSMIA_HOME/balances.json`.

Trading constants (assets, thresholds, sizing, signal windows) live in `osmia/config.py`.

## CLI

```bash
python -m osmia --init-db                   # create / migrate the schema
python -m osmia --ingest                    # one ticker ingest
python -m osmia --backfill                  # one-off 90-day 1-minute history
python -m osmia --analyze                   # pair cycle: signal -> LLM verdict -> paper trade
python -m osmia --fiat                      # USDT-entry cycle
python -m osmia --outcomes                  # score past LLM verdicts
python -m osmia --report --write-insights   # LLM report + bounded feedback insights
python -m osmia --research [--no-llm]       # one research cycle
python -m osmia --status | --portfolio | --daily-pnl | --backup | --snapshot
python -m osmia --demo-load FILE            # import a price CSV(.gz)
python -m osmia --demo-build [--cycles N]   # demo DB: load demo prices + run research cycles
python -m osmia --serve [--port 8000]       # dashboard
python -m osmia --run                       # every job on its schedule, one process
```

## The scheduler (`--run`)

| Job | Every | Job | Every |
|---|---|---|---|
| ingest | 5 min | news | 30 min |
| Fear & Greed | 5 min | outcomes | 1 h |
| pair analysis | 10 min | insights | 6 h |
| fiat analysis | 10 min | unlocks, research | daily |
| snapshot (for the dashboard) | 5 min | backup | 06:00 and 18:00 UTC |

Jobs run one at a time in one process, so DuckDB's single-writer lock is never contended. A failing job is logged and retried on its next tick.

## Deploy

**Public demo** (read-only, no keys, scales to zero):

```bash
docker compose up --build                                   # http://localhost:8000
fly launch --no-deploy --copy-config --name <app-name>      # Fly.io
fly deploy
```

The image builds the research database at build time from `demo/prices_5m.csv.gz`. To show real LLM proposals in the demo, record a run once with your LLM configured:

```bash
OSMIA_LLM_CACHE=readwrite OSMIA_LLM_CACHE_PATH=demo/llm_cache.sqlite python -m osmia --demo-build
```

Then commit `demo/llm_cache.sqlite`. The Docker build replays it with `OSMIA_LLM_CACHE=readonly`.

**Live system in Docker:**

```bash
docker compose --profile live up --build                    # scheduler + dashboard on :8001
docker compose --profile live --profile ollama up --build   # plus a local Ollama LLM
```

**Home server (systemd):** nine oneshot units in `deploy/systemd/` run `python -m osmia --<job>` from `/opt/llm_trader`. Install them with `sudo bash deploy/install_systemd.sh`. See [deploy/systemd/README.md](../deploy/systemd/README.md).

## Regenerate the demo data

```bash
python scripts/make_demo_dataset.py --days 21 --out demo/prices_5m.csv.gz
```
