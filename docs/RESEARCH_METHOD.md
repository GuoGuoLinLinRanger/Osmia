# Research method

How Osmia decides whether an idea actually works, written so it can be checked line by line against the code (`osmia/research/`).

## The question

> Does strategy *S* pick pairs that do better than random pairs would have, at the same moments, after fees, on data nobody looked at while designing *S*?

Everything below exists to answer that question without fooling ourselves.

## 1. What a strategy is

A strategy is a small `StrategySpec` (`research/replay.py`):

| Parameter | Meaning | Bounds |
|---|---|---|
| `z_entry` | open when the pair's z-score is below this | −5 … −1.5 |
| `z_exit` | close when it has reverted above this | −1.5 … 1.5 |
| `window_hours` | trailing window for the "normal" level | 6 … 72 |
| `recent_hours` | the dislocation must also hold over this recent window | 0.5 … 12 |
| `max_hold_hours`, `stop_loss_pct` | time and loss limits | 1 … 72 h, −25 … −1 % |
| `quotes`, `btc_regime` | only BTC/ETH-quoted pairs; only when BTC is up/down | choices |
| `max_open`, `cooldown_hours` | position limits | 1 … 5, 0 … 24 h |

Whatever the LLM proposes is clamped into these bounds by `sanitize_spec()` before anything runs. The LLM cannot invent new parameters or extreme values.

## 2. The signal

For a pair BASE/QUOTE at time *t*:

```
x_t   = log(price_BASE / price_QUOTE)
z_t   = (x_t − median(x over the trailing window)) / (1.4826 · MAD(x over the window))
```

`1.4826 · MAD` estimates the standard deviation for normal data but ignores outliers. A trade opens when `z_t < z_entry` on **both** the full window and the recent window. A low z on the long window alone is usually a slow trend, not a dislocation. The trade **sells QUOTE and buys BASE**, betting that BASE recovers relative to QUOTE.

The live trader uses the same definition (`signals.pair_signal`). `tests/test_hardening.py::test_live_signal_equals_research_signal` checks that live and replay agree.

## 3. Replay without lookahead

At each 10-minute step the replay only reads bars at or before that step. `test_replay_has_no_lookahead` checks this: every trade entered before time *T* is identical whether or not data after *T* exists.

Each trade's return is measured on the ratio, which is the same thing `trade_pnl` measures live:

```
gross % = (exp(x_exit − x_entry) − 1) · 100
net %   = gross % − (2 · legs · 0.075% taker fee + 0.05% assumed spread)
```

Pairs without a direct market are routed through USDT (2 legs), which doubles the fees.

## 4. Train / holdout split and pre-registration

```
|──────────── train (70%) ────────────|──── holdout (30%) ────|
  the LLM sees results from here only    verdicts come from here only
```

1. The default strategy and baselines are measured on **train** only. That is the evidence the LLM receives.
2. The LLM sees outcomes of past hypotheses **only** if their data ended before this holdout begins. Otherwise it sees the statement with "outcome hidden".
3. Every hypothesis is written to the database with status `registered` (spec frozen, timestamped) **before** any holdout replay.
4. The proposer never re-tests a spec that was already tested.

## 5. The baseline: matched random

For every trade the strategy makes, the baseline holds a **random other pair over exactly the same entry and exit times**, for 5 random seeds (`replay.matched_random`). Count, timing and holding period are identical, so the only difference is the pair choice.

This replaced a naive baseline in which random pairs used the strategy's own exit rules. A random pair usually isn't dislocated, so it hit its exit almost immediately and paid fees over and over. That baseline made every strategy look good. It was caught on the dashboard (1,081 random trades against 127 strategy trades) and fixed.

## 6. Uncertainty: day-block bootstrap

Trades opened on the same day share market conditions, so they are not independent samples. `research/stats.py` therefore resamples **whole days** of trades (2,000 resamples) to get:

- a 95% confidence interval for the mean net return per trade;
- a 95% CI for (strategy − baseline);
- a one-sided p-value: the share of resamples where the strategy did *not* beat the baseline.

`test_day_block_ci_is_wider_than_naive_when_days_cluster` checks that this gives wider, more honest intervals than resampling single trades.

## 7. Multiple testing: Benjamini–Hochberg

Testing many hypotheses at a 5% level produces false positives. Osmia computes **Benjamini–Hochberg q-values** over the *family* of every non-baseline hypothesis tested on a holdout that overlaps the current one, earlier cycles included. Consequences:

- testing more ideas makes each acceptance harder;
- re-running research on the same data (holdout re-use) makes acceptance harder;
- an earlier winner whose q-value rises above 5% as the family grows is **retired**.

## 8. The verdict rule (fixed in advance)

| Verdict | Rule |
|---|---|
| **accepted** | ≥ 20 holdout trades over ≥ 3 days, positive mean net return, and q-value ≤ 0.05 |
| **rejected** | enough data, and the 95% CI of (strategy − random) is entirely ≤ 0 |
| **inconclusive** | anything else: too few trades, or not significant after FDR. This is *not* a win. |

Previously accepted hypotheses are re-tested on every new holdout and retired if they underperform random there.

## 9. From research to trading

The accepted hypothesis with the lowest q-value becomes the **active strategy** (`research/promotion.py`). The live paper trader then uses its entry rule and its exits. When nothing is accepted, or the winner is retired, the live trader goes back to the default spec.

## 10. What the LLM adds, measured separately

The research loop tests the statistical core. The live LLM's own historical picks (`llm_verdicts`) are replayed with default exits as a separate baseline, `live-llm-picks`, and compared to rule and random at the same moments. That is how the LLM layer is evaluated without spending money.

## Honest current result

On the bundled 21-day demo window, the default strategy does **not** beat the matched random baseline after fees (difference ≈ 0, CI straddling zero), and no hypothesis has been accepted. With this little data that is the expected, honest outcome. The method is what this project demonstrates; it was built to say "no" when the evidence says no.
