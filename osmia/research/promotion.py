"""Promotion gate: research results drive the live paper trader.

After every research cycle the single best *accepted* hypothesis (lowest
FDR q-value, then highest holdout mean) becomes the active strategy, stored in
bot_state. The live pair cycle reads it: its entry filter (z threshold,
windows, quote filter, BTC regime) and exits (z exit, max hold, stop loss)
come from that spec. When nothing is accepted, or the winner is retired, the
live trader falls back to the default spec. It is paper trading either way.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from ..store import get_bot_state, set_bot_state
from .replay import StrategySpec, sanitize_spec

ACTIVE_KEY = 'active_strategy'


def update_active_strategy(con) -> dict | None:
    row = con.execute("""
        SELECT h.hypothesis_id, h.statement, h.spec, r.q_value, r.mean_pct
        FROM hypotheses h
        JOIN strategy_results r ON r.hypothesis_id = h.hypothesis_id AND r.segment = 'holdout'
        WHERE h.status = 'accepted'
        ORDER BY r.q_value ASC NULLS LAST, r.mean_pct DESC
        LIMIT 1
    """).fetchone()
    if row is None:
        con.execute("DELETE FROM bot_state WHERE key = ?", [ACTIVE_KEY])
        return None
    hid, statement, spec_json, q, mean = row
    current = get_active(con)[1]
    if current and current.get('hypothesis_id') == hid:
        return current
    payload = {'hypothesis_id': hid, 'statement': statement,
               'spec': sanitize_spec(json.loads(spec_json)).params(),
               'q_value': q, 'holdout_mean_pct': mean,
               'promoted_at': datetime.now(timezone.utc).isoformat()}
    set_bot_state(con, ACTIVE_KEY, json.dumps(payload))
    return payload


def get_active(con) -> tuple[StrategySpec, dict | None]:
    """(spec the live trader should use, promotion record or None for default)."""
    raw = get_bot_state(con, ACTIVE_KEY)
    if not raw:
        return StrategySpec(), None
    try:
        rec = json.loads(raw)
        return sanitize_spec({**rec['spec'], 'selector': 'rule'}, name=rec['spec'].get('name')), rec
    except (ValueError, KeyError, TypeError):
        return StrategySpec(), None
