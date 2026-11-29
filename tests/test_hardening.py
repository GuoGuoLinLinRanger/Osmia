"""Phase 5 guarantees: one signal definition for live and research, FDR-controlled
verdicts that tighten when a holdout is reused, and research -> live promotion."""
import json
from datetime import datetime, timezone

import duckdb
import numpy as np
import pytest

from osmia.research import stats
from osmia.research.replay import StrategySpec, get_panel
from tests.test_research import ou_prices


@pytest.fixture
def db_with(tv, tmp_path, monkeypatch):
    def make(prices):
        db = tmp_path / 'h.duckdb'
        monkeypatch.setattr(tv.config, 'DB_PATH', str(db))
        con = duckdb.connect(str(db))
        tv.init_db(con)
        long = prices.stack().reset_index()
        long.columns = ['timestamp', 'asset_id', 'price_usd']
        con.execute("INSERT INTO market_history (timestamp, asset_id, price_usd) SELECT * FROM long")
        return con
    return make


def test_live_signal_equals_research_signal(tv, db_with):
    """The live trader and the research replay compute the same z-score."""
    prices = ou_prices(days=3, seed=3)
    con = db_with(prices)
    spec = StrategySpec(step_minutes=5)
    panel = get_panel(prices, spec)
    pairs = [f"{b}/{q}" for b, q in panel.pairs]
    live = tv.get_pair_zscores(con, pairs, spec)
    con.close()
    i = len(panel.steps) - 1
    assert panel.step_time(i) == prices.index[-1]
    diffs = [abs(live[p] - panel.z[i, j]) for j, p in enumerate(pairs) if p in live]
    assert len(diffs) == len(pairs)
    # live uses rows in [t-24h, t] (one bar more than the replay window): ~equal
    assert max(diffs) < 0.15 and np.median(diffs) < 0.05


def test_bh_adjust_matches_reference():
    # Reference values from the Benjamini-Hochberg procedure by hand.
    q = stats.bh_adjust([0.01, 0.04, 0.03, 0.20])
    assert q == pytest.approx([0.04, 0.05333, 0.05333, 0.2], abs=1e-4)
    assert stats.bh_adjust([]) == []


def test_verdict_uses_q_value_not_raw_p():
    h = {'n': 40, 'days': 5, 'mean_pct': 0.2}
    c = {'diff_pct': 0.3, 'ci_low': 0.01, 'ci_high': 0.6, 'p_value': 0.01}
    assert stats.verdict(h, c, 20) == 'accepted'                 # alone, p=0.01 passes
    assert stats.verdict(h, c, 20, q_value=0.12) == 'inconclusive'   # in a big family it doesn't


def test_reusing_a_holdout_grows_the_fdr_family(tv, db_with):
    from osmia.research.loop import run_research_cycle
    db_with(ou_prices()).close()
    run_research_cycle(n_hypotheses=2, use_llm=False)
    r2 = run_research_cycle(n_hypotheses=2, use_llm=False)
    assert r2['family_size'] == 4 and r2['holdout_reuse'] == 2
    con = duckdb.connect(tv.config.DB_PATH, read_only=True)
    rows = con.execute("SELECT p_value, q_value FROM strategy_results "
                       "WHERE segment='holdout' AND q_value IS NOT NULL").fetchall()
    con.close()
    assert rows and all(q >= p for p, q in rows)


def test_promotion_drives_live_spec_and_falls_back(tv, db_with):
    from osmia.research.promotion import get_active, update_active_strategy
    con = db_with(ou_prices(days=1))
    spec, rec = get_active(con)
    assert rec is None and spec == StrategySpec()                 # nothing promoted -> default
    now = datetime.now(timezone.utc)
    winner = StrategySpec(name='deeper', z_entry=-3.0, quotes='majors').params()
    con.execute("INSERT INTO hypotheses (hypothesis_id, created_at, author, statement, spec, status)"
                " VALUES ('h1', ?, 'llm', 's', ?, 'accepted')", [now, json.dumps(winner)])
    con.execute("INSERT INTO strategy_results (run_id, hypothesis_id, segment, mean_pct, q_value)"
                " VALUES ('r', 'h1', 'holdout', 0.3, 0.01)")
    assert update_active_strategy(con)['hypothesis_id'] == 'h1'
    spec, rec = get_active(con)
    assert rec and spec.z_entry == -3.0 and spec.quotes == 'majors' and spec.selector == 'rule'
    con.execute("UPDATE hypotheses SET status='retired'")
    assert update_active_strategy(con) is None
    assert get_active(con)[1] is None                               # retired -> back to default
    con.close()


def test_promoted_exits_override_default_exits(tv, db_with):
    con = db_with(ou_prices(days=1))
    balances = {'BTC': 1.0, 'SOL': 0.0}
    trade = tv.execute_fantasy_pair_trade(con, 'BTC', 'SOL', 50000.0, 90.0, 1000.0,
                                          0.0, -3.0, 7, balances)
    trade['timestamp'] = datetime.now(timezone.utc)
    tv._insert_trade(con, trade)
    prices = {'BTC': 50000.0, 'SOL': 90.0}
    # Default exits: neutral market z-exit threshold is 0.0, so z=-0.5 holds.
    assert tv._auto_close_trades(con, prices, {'SOL/BTC': -0.5}, fg_value=50) == 0
    # A promoted spec with z_exit=-1.0 closes at z=-0.5.
    spec = StrategySpec(z_exit=-1.0)
    assert tv._auto_close_trades(con, prices, {'SOL/BTC': -0.5}, fg_value=50, exit_spec=spec) == 1
    con.close()


def test_missing_spread_does_not_poison_costs(tv):
    """Imported/backfilled history has no spread; costs used to become NaN."""
    import math
    for spread in (None, float('nan')):
        f = tv.fee_breakdown(100.0, 2, spread)
        assert not math.isnan(f['total_cost']) and f['total_cost'] > f['total_fee'] > 0


def test_sim_clock_drives_time_limit_exits(tv, db_with):
    from datetime import timedelta
    from osmia.core import set_clock
    con = db_with(ou_prices(days=1))
    t0 = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    try:
        set_clock(t0)
        trade = tv.execute_fantasy_pair_trade(con, 'BTC', 'SOL', 50000.0, 90.0, 1000.0,
                                              None, -3.0, 7, {'BTC': 1.0})
        assert trade['timestamp'] == t0                          # stamped with the clock
        tv._insert_trade(con, trade)
        assert tv._pair_on_cooldown(con, 'BTC', 'SOL')
        prices = {'BTC': 50000.0, 'SOL': 90.0}
        set_clock(t0 + timedelta(hours=47))
        assert tv._auto_close_trades(con, prices, {}, fg_value=50) == 0
        set_clock(t0 + timedelta(hours=49))                       # past MAX_HOLD_HOURS=48
        assert tv._auto_close_trades(con, prices, {}, fg_value=50) == 1
        assert con.execute("SELECT close_reason FROM fantasy_trades").fetchone()[0].startswith('expired')
    finally:
        set_clock(None)
        con.close()
