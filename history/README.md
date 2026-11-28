# history/

The project's single-file era, kept so the evolution is visible. **Nothing here is imported or run.**

| File | Version | What it added |
|---|---|---|
| `tradeV0.2.py`, `tradeV0.3.py`, `trade_fiatV0.3.py` | v0.2–v0.3 | 423-line prototype: ingest, z-score scan, one LLM verdict |
| `TraderV04.py` … `TraderV08.py` | v0.4–v0.8 | robust (median/MAD) z-scores, reputation, news, token unlocks |
| `TraderV09.py` … `TraderV11.py` | v0.9–v1.1 | canonical pairs, macro context, 4-cohort Fear & Greed, systemd |
| `TraderV12.py` | v1.3 | macro-aware sizing, settlement to USDT, LLM report |
| `TraderV13.py` | v1.4 → v1.5 | order-book checks, insight feedback loop; v1.5 fixed the trade direction and P&L (see its docstring) |
| `analyze.py`, `main.py`, `migrate.py`, `fix_schema.py`, `V2-V3-datamig.py`, `test_ingest.py` | early | one-off helpers and migrations |

From v1.5 on, the code lives in the `osmia/` package. Each script's module docstring lists what changed from the previous version.
