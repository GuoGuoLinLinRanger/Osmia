# Presenting Osmia

A rehearsed 9–10 minute demo that shows every layer (`scripts/demo.py` runs in about 2 minutes), plus setup, a backup plan and Q&A prep. Structure: **why → story → value and trade-offs → questions → next steps**.

## Before the demo (do this the day before)

```bash
cd osmia
pip install -e ".[dev,web]"
python -m pytest -q                   # all green
python scripts/demo.py                # full dry run, ~3 min, offline
```

- [ ] The dry run finishes: stage 3 refuses a trade, stage 4 opens, closes and scores trades, stage 6 prints a hypothesis table.
- [ ] Open the dashboard once: `OSMIA_HOME=.demo-run/research python -m osmia --serve` → http://localhost:8000.
- [ ] Terminal font at 16pt+, browser zoom 125%, notifications off, other apps closed.
- [ ] Backup: keep `docs/img/*.png` open in a tab, and record a screen capture of one dry run. If anything fails live, switch to the recording and keep talking.
- [ ] Have [CODE_TOUR.md](CODE_TOUR.md) open in another window for questions.

On the day, start the demo with `--pause` so each stage waits for Enter while you talk:

```bash
python scripts/demo.py --pause --serve
```

## Talk track

### 0:00 — The problem (no screen yet, 45 s)

> "Most AI-trading projects let the model grade its own homework: you see a backtest that looks great and it falls apart live. I wanted the opposite: a system where an LLM is allowed to have ideas, but every idea has to pass an exam it has never seen, against a luck baseline, after fees. That's Osmia. It paper-trades crypto, and it runs its own research loop that's designed to say *no*."

The one idea to land: **the LLM proposes; statistics decide.**

### 0:45 — Stage 1–2: data and signal (1.5 min)

> "Everything sits in one DuckDB file. Here are 21 days of real 5-minute prices for 14 coins."
>
> "The signal: for every pair, say SOL against BTC, I take the log of the price ratio and ask how unusual today's value is compared with the last 24 hours. I use the median and the median absolute deviation, so one crazy candle can't fake a signal, and the move has to hold over the last two hours too, otherwise it's a trend, not a dip. I've rewound the clock to the biggest dislocation in the last week. Note the line where live and research compute the same z: one function, tested."

### 2:15 — Stage 3: trading loop (2 min)

> "Statistics produce candidates; the LLM judges them. Here's the prompt excerpt: ranked candidates, rules, and a strict JSON format. Here's the reply. The parser only accepts a pair from the list and only `accumulate` can trade. Then code does sizing and risk gates."
>
> "Look at what happened: SOL/XLM is 8 standard deviations cheap, the LLM said accumulate, and the system **refused**. Confidence was 3/10 because every candidate leans on XLM, which was trending, and the board was crowded. A deep z-score alone isn't enough."
>
> Say once, plainly: "For the demo I'm using a mock LLM so it can't fail on Wi-Fi. It's labelled `mock-llm` everywhere. In production it's a local Qwen or Claude. All gates are the production settings, and the clock follows the data so we can fast-forward."

### 4:15 — Stage 4: exits and learning (1.5 min)

> "Fast-forward. A day later there's a clean dislocation, ADA cheap against LTC, confidence 9/10, and it trades. Direction matters: ADA is cheap, so we sell LTC and buy ADA. In the original version this was backwards: the trade bought the expensive side while the scoring counted the cheap side recovering as a win. That's why every claim here has a test."
>
> "Each cycle re-checks open trades for reversion, stop-loss, the time limit and a news veto, plus a short LLM HOLD/EXIT review. The ADA trade closes on z-crossback at about −0.7%: the ratio reverted, but not enough to cover the move plus fees. After 24 hours each verdict is scored against what happened. All three lost here, and that feeds the pair reputations."
>
> Bridge to the next stage: "So the obvious question is whether this strategy works at all, and you don't answer that by looking at three trades. That's what the research loop is for."

### 5:15 — Stage 5: research loop (2.5 min) ← the core

> "This is what makes it a research system. I split history into train and a hidden holdout. The LLM sees *training* results only and proposes hypotheses. Here's its raw JSON. Each one is clamped into a bounded strategy spec and **pre-registered** in the database before any test runs.
>
> Then each is replayed on the holdout, with no lookahead (tested) and net of fees, against a **matched random baseline**: for every trade, a random other pair held over exactly the same times. So the only question is whether its pair choice beats chance.
>
> And because testing many ideas guarantees lucky winners, verdicts use Benjamini–Hochberg false-discovery control over every test on that holdout, including earlier cycles. Watch the family grow from 3 to 6 on the second run: re-using the same data raises the bar."

### 7:45 — Stage 6: the honest result (45 s)

> "Result: inconclusive across the board. On three weeks of data nothing beats random after fees, so nothing gets promoted and the live trader stays on the default strategy. I want to be clear that this is the system working. If something had passed, it would automatically become the live strategy, with its own entry rules and exits."

### 8:30 — Stage 7: dashboard (1 min)

> Click through: **Overview** (counters, "live trader is using"), **Hypotheses** (open one: frozen spec, q-value), **Journal**, then **Try a strategy**: set entry z to −3, run, and compare with the dashed random line. Point at the warning: "This sandbox is in-sample: good for intuition, not evidence."

### 9:30 — Close (30 s)

> "So: an LLM that generates ideas, a statistical process that refuses to fool itself, and the plumbing to run it 24/7: Docker, CI that builds and probes the image, a read-only dashboard with CSP and rate limiting. Next steps are months of data instead of weeks, walk-forward evaluation over several holdouts, and measuring how much the live LLM layer adds on top of the statistics."

## If something goes wrong

| Problem | Fix while talking |
|---|---|
| Demo script errors | Switch to the screen recording, or show `docs/img/*.png`. |
| Port 8000 busy | `python -m osmia --serve --port 8010`. |
| Someone asks for a detour | "Good question. I'll show that right after" (note it), and keep the flow. |
| "Can you run it with a real LLM?" | `OSMIA_LLM_URL=<qwen/ollama endpoint> python scripts/demo.py --real-llm` (needs the model running). |

## Q&A

Use [CODE_TOUR.md](CODE_TOUR.md): every file has "point at" functions and the usual questions, plus a table of tough questions at the end. Keep [RESEARCH_METHOD.md](RESEARCH_METHOD.md) open for statistics questions.
