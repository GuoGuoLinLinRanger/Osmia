# Walkthrough: how Osmia works and how it was built

Two passes over the same system: first in plain words, then in technical terms. At the end: how to demo it, and the build story.

---

## Part 1 — In plain words

### The one-sentence version

Osmia is a robot researcher for crypto prices. It comes up with ideas about when to trade, tests each idea fairly on data it hasn't seen, and only uses the ideas that pass. All trading is pretend money.

### The idea it trades on

Coins often move together. If SOL usually trades at a steady ratio to BTC and that ratio suddenly drops far below normal, SOL has become *cheap compared to BTC*. Often the ratio drifts back. That is **mean reversion**: when the gap is unusually large, swap some BTC for SOL and swap back once the ratio returns to normal.

"Unusually large" has to be measured, not guessed. Osmia compares today's ratio with the last 24 hours. The comparison uses the median and a spread measure that ignores freak spikes, so one crazy candle can't fool it.

### What happens every 10 minutes (the trading loop)

1. **Look:** fetch fresh prices.
2. **Find:** list the pairs whose ratio is unusually low right now.
3. **Ask:** show the top candidates and the latest news to an AI model (a local Qwen, or Claude). The AI can say "accumulate this one", "watch", or "pass". It's a judge, not a boss: it can only pick from the list the statistics produced.
4. **Check:** apply safety rules: position size, fees, enough liquidity, no repeat trades on the same pair, a stop-loss.
5. **Record:** log the pretend trade and close it later when the ratio recovers, time runs out, or the stop-loss hits.

### What happens every day (the research loop)

This is what makes it a *research system* and not just a bot.

1. **Split the history in two**, like a teacher keeping exam questions hidden: the older 70% is the practice set, the newest 30% is the exam.
2. **Show the AI the practice results** and ask: "What change might work better?" For example, "only trade when BTC is going up", or "only trade pairs quoted in BTC or ETH".
3. **Write each idea down and freeze it** before any testing. No changing the idea after seeing the answer.
4. **Sit the exam.** Replay each idea over the hidden 30%, minute by minute, without peeking ahead, and subtract trading fees.
5. **Compare against luck.** For every trade the idea made, Osmia also makes a *random* trade at exactly the same moments. If the idea can't beat random picks, it isn't skill.
6. **Correct for testing many ideas.** Try twenty ideas and one will look good by pure chance. Osmia raises the bar the more ideas it tests on the same exam.
7. **Decide** using a rule fixed in advance: **accepted**, **rejected** or **inconclusive** (not enough evidence; this is not a win).
8. **Promote the winner.** An accepted idea becomes the strategy the trading loop uses. If it stops working on newer data, it gets retired.
9. **Write it up** in a research journal anyone can read.

### Why this matters

Most "AI trading" projects let the AI grade its own homework. Osmia lets the AI propose, but makes it pass an exam it never saw, against a luck baseline, with the bar raised for every extra attempt. On the bundled demo data the honest answer so far is "no idea has beaten luck yet", and the system says exactly that.

---

## Part 2 — In technical terms

### Components

| Layer | What | Key files |
|---|---|---|
| Ingestion | ccxt tickers every 5 min into DuckDB `market_history`; news (CoinDesk RSS, Reddit, DeFiLlama), token-unlock calendar, Fear & Greed cohorts | `sources/` |
| Signal | robust z of `log(BASE/QUOTE)` over a 24h window, confirmed over the last 2h, clamped to ±8 | `signals.pair_signal` |
| Trading cycle | rank candidates (z, persistence, reputation, trend) → LLM verdict (JSON) → sizing (portfolio %, macro multiplier, order-book liquidity) → gates (min size, expected profit > fees, cooldown, max open) → paper trade | `agent.py`, `portfolio.py` |
| Exits | z-crossback, stop-loss, max hold, news veto; when a hypothesis is promoted, its own `z_exit / stop_loss_pct / max_hold_hours` | `portfolio._auto_close_trades` |
| Research | `StrategySpec` → replay → matched random → day-block bootstrap → BH-FDR verdict → promotion → journal | `research/` |
| Serving | FastAPI read-only API + static dashboard; bounded `POST /api/replay` | `web/` |
| Ops | `--run` single-process scheduler, systemd units, Docker image with the demo DB built in, CI | `scheduler.py`, `deploy/`, `Dockerfile`, `.github/` |

### The signal, precisely

```
x_t     = ln(P_base / P_quote)
z_t     = (x_t − median(x_{t−24h..t})) / (1.4826 · MAD(x_{t−24h..t}))
enter   if z_t < z_entry (default −2) on the 24h window AND on the last 2h
trade   sell QUOTE, buy BASE   (bet: x reverts upward)
P&L     = value(bought leg now) − value(sold leg now)   (trade_pnl: measures the ratio move, not market drift)
```

The median/MAD (×1.4826 ≈ σ under normality) resists outliers. Mean/stdev z-scores gave phantom −20σ signals. The log ratio makes BASE/QUOTE and QUOTE/BASE mirror images.

### The research cycle, precisely

1. Load 5-minute bars; split at 70/30 in time.
2. Train-only evidence (default strategy, matched-random baseline, breakdowns by quote type / z-bucket / exit reason) goes into the proposal prompt. Outcomes of past hypotheses are shown only if their data ended before this holdout starts.
3. The LLM returns JSON; `sanitize_spec` clamps every field into bounds; duplicates of already-tested specs are dropped; a labelled heuristic proposer fills gaps when no LLM is available.
4. Pre-registration: rows inserted with `status='registered'` and a timestamp before any holdout replay.
5. Replay (`research/replay.py`):
   - A `ZPanel` computes z for every directional pair at every 10-minute step, using only bars ≤ t (vectorised nanmedian over the window; shared by all strategies with the same window).
   - Positions are managed first (stop → z-crossback → max hold), then at most one new position opens.
   - Returns are net of `2 · legs · 0.075% + 0.05%`.
6. Baseline (`matched_random`): per strategy trade, a uniformly random *other* pair over the identical entry/exit steps; 5 seeds.
7. Statistics (`research/stats.py`):
   - Day-block bootstrap (2,000 resamples of whole days) gives a CI for the mean and for the difference, plus a one-sided p.
   - Benjamini–Hochberg q-values are computed over every non-baseline hypothesis whose holdout overlaps this one, earlier cycles included.
8. Verdict:
   - accepted ⇔ n ≥ 20, days ≥ 3, mean > 0, q ≤ 0.05;
   - rejected ⇔ the CI of the difference is ≤ 0;
   - otherwise inconclusive.
   - Earlier winners are retired if they fail the new holdout or their q rises above 0.05.
9. Promotion: the accepted spec with the lowest q goes into `bot_state['active_strategy']`; the live cycle reads it for entries (`build_candidates(spec)`) and exits (`exit_spec`).
10. Journal: the LLM writes markdown from the final numbers (so it can't influence verdicts); there's a factual fallback without an LLM.

### Trust and safety

- LLM output is treated as data:
  - `parse_llm_verdict` extracts JSON from any formatting;
  - unknown actions become `pass`;
  - `top_pair` must be one of the candidates;
  - feedback insights are clamped (`sanitize_insight`);
  - research proposals are clamped (`sanitize_spec`).
- Headlines are labelled untrusted in prompts.
- Discord mentions are disabled.
- The web side:
  - CSP, plus SRI on the CDN scripts;
  - the LLM-written journal goes through DOMPurify;
  - the replay endpoint is clamped, rule-only, cached, one at a time and limited per IP;
  - the DB is opened read-only, falling back to a snapshot.
- Details: [SECURITY.md](SECURITY.md).

### Tests that pin the important claims

| Claim | Test |
|---|---|
| No lookahead in replay | `test_replay_has_no_lookahead` |
| Live signal = research signal | `test_live_signal_equals_research_signal` |
| Baseline is matched (same count, times, holds) | `test_matched_random_mirrors_timing_and_count` |
| Block bootstrap is wider than naive when days cluster | `test_day_block_ci_is_wider_than_naive_when_days_cluster` |
| Reusing a holdout grows the FDR family | `test_reusing_a_holdout_grows_the_fdr_family` |
| Proposer never sees overlapping holdout outcomes | `test_holdout_outcomes_are_hidden_from_the_proposer` |
| Promotion drives live, falls back when retired | `test_promotion_drives_live_spec_and_falls_back` |
| Full trading cycle against a fake LLM opens the right trade | `test_analyze_cycle_opens_trade_in_signal_direction` |
| Security headers, SRI, rate limit | `tests/test_web.py` |

---

## Part 3 — Demo it end to end

### A. Narrated run through every layer (offline, about 2 minutes)

```bash
python scripts/demo.py --pause --serve
```

See [DEMO.md](DEMO.md) for the talk track that goes with it.

### B. The public demo (no keys, about 5 minutes)

```bash
docker compose up --build        # or: pip install -e ".[web]" && python -m osmia --demo-build && python -m osmia --serve
```

Open http://localhost:8000 and walk through it:

1. **Overview:** three research cycles ran on 21 days of real public prices. Point at the counters: hypotheses tested, accepted 0, inconclusive. Show the "Live paper trader is using: default" box: nothing passed, so nothing was promoted. That's the system saying no.
2. **Hypotheses:** open one. Show its frozen spec, its holdout trades, "vs random" with a confidence interval, and its q-value. Explain why `btc-up-only` looked good (q ≈ 0.01) but is *inconclusive*: 18 trades, below the pre-registered minimum of 20.
3. **Journal:** a cycle's write-up, with the results table and q-values.
4. **Try a strategy:** move the entry z to −3 and run. Compare "your strategy" with "random pair, same entry & exit times". Point at the warning: this is in-sample exploration, not evidence; only the holdout tests count.
5. **API:** `/api/docs`. Everything on the page is a read-only JSON endpoint.

### C. The live system (needs an LLM)

```bash
cp .env.example .env
docker compose --profile live --profile ollama up --build
docker compose exec ollama ollama pull qwen2.5:7b
# in .env: OSMIA_LLM_URL=http://ollama:11434/v1/chat/completions  OSMIA_LLM_MODEL=qwen2.5:7b
```

The worker ingests prices every 5 minutes, runs the pair cycle every 10 (LLM verdict and paper trades), scores outcomes hourly, and researches daily. The dashboard on :8001 reads a snapshot it refreshes every 5 minutes. Signals need about 2 hours of history before the first candidates appear (the 2h confirmation window), and research needs about 2 days.

### D. Without Docker, one cycle at a time

```bash
python -m osmia --demo-load demo/prices_5m.csv.gz
python -m osmia --research --no-llm      # watch the cycle print each hypothesis, q-value and verdict
python -m osmia --status
```

---

## Part 4 — How it was built

| Stage | What happened |
|---|---|
| **v0.2 – v1.4 (original system)** | A 423-line prototype grew into a ~5,000-line single script over 13 versions, running 24/7 on a home server with systemd timers: robust z-scores, LLM verdicts, news, token unlocks, Fear & Greed cohorts, order-book checks, an LLM feedback loop. Kept in `history/`. |
| **Clean start** | The old repository had a live API key in its history. The code was re-imported into a fresh repository with secrets, data and LAN addresses removed and config moved to environment variables. |
| **v1.5 — correctness pass** | An audit found the pair trades **bought the wrong side**: the signal said "BASE is cheap", the trade sold BASE, and the scoring counted BASE recovering as a win. Also fixed: P&L that confused market drift with skill; a reputation formula that could never go negative; "watch" verdicts that traded anyway; substring news matching ("sec" in "second"); unbounded LLM insights. Each fix got a test. |
| **Package restructure** | The 5,300-line file was split mechanically (an AST-driven script mapped every function to a module and generated imports, with a cycle check) into the `osmia/` package. One LLM client for any OpenAI-compatible endpoint or Claude; a configurable exchange; a one-process scheduler; CI. |
| **Research layer** | Hypotheses, pre-registration, no-lookahead replay, day-block bootstrap, and the journal. |
| **Dashboard and demo** | FastAPI and a static page; a Docker image with the demo database built in; CI builds and probes the image. Building the "Try a strategy" tab exposed a **flawed random baseline** (random pairs churned fees through the strategy's own exits), replaced by the matched baseline. |
| **Hardening** | Benjamini–Hochberg FDR across reused holdouts; one signal definition shared by live and research (with a test); research promotion into live trading; legacy features that couldn't be defended removed (circular sentiment input, dead data sources, mining injection); CSP, SRI, rate limiting, a lockfile; docs. |

The common thread is that each stage found and fixed something that made results look better than they were.
