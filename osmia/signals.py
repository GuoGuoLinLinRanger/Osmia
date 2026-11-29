"""Statistical signal engine: robust z-scores, candidates, confidence."""

import duckdb
import numpy as np
import pandas as pd

from .config import (
    FNG_FEAR, FNG_GREED, MEME_ASSETS, MIN_PAIR_SAMPLES,
    TOP_N_LLM, TOP_N_RAW, TREND_SLOPE_THRESHOLD, ZSCORE_BUY_THRESH,
    ZSCORE_BUY_THRESH_HEIGHTENED, Z_SCORE_CLAMP,
)
from .core import detect_dominance, mad_zscore, rule_based_score, utcnow


def get_pair_reputations(con, pairs: list[str]) -> dict[str, float]:
    """Look up rep scores for directional pairs ('SOL/BTC' and 'BTC/SOL' differ)."""
    if not pairs:
        return {}
    valid = [(p, p) for p in pairs if '/' in p and len(p.split('/')) == 2]
    if not valid:
        return {}
    canonical_ids = list({cid for _, cid in valid})
    ph = ','.join(['?' for _ in canonical_ids])
    df = con.execute(f"""
        SELECT pair_id, n_signals AS n, rep_score
        FROM pair_reputation
        WHERE pair_id IN ({ph})
    """, canonical_ids).df()
    canonical_rep = {}
    for _, r in df.iterrows():
        canonical_rep[r['pair_id']] = float(r['rep_score']) if r['rep_score'] is not None else 0.0
    result = {}
    for orig_pair, cid in valid:
        result[orig_pair] = canonical_rep.get(cid, 0.0)
    return result

def get_pair_trend_slopes(con, pairs: list[str]) -> dict[str, float]:
    result = {p: 0.0 for p in pairs}
    if not pairs:
        return result
    # One wide [minute x asset] matrix over the recent window, then each pair's
    # ratio slope in pandas — avoids the per-pair DATE_TRUNC self-join that
    # mirrored the get_raw_anomalies hotspot (ran once per candidate pair).
    cutoff = con.execute("""
        SELECT MIN(ts) FROM (
            SELECT DISTINCT DATE_TRUNC('minute', timestamp) AS ts
            FROM market_history
            ORDER BY ts DESC LIMIT 500
        )
    """).fetchone()[0]
    long = con.execute("""
        SELECT DATE_TRUNC('minute', timestamp) AS ts, asset_id, price_usd
        FROM market_history
        WHERE timestamp >= ?
    """, [cutoff]).df()
    if long.empty:
        return result

    wide = (long.sort_values('ts')
                .pivot_table(index='ts', columns='asset_id',
                             values='price_usd', aggfunc='last'))
    for pair in pairs:
        parts = pair.split('/')
        if len(parts) != 2:
            continue
        base, quote = parts
        if base not in wide.columns or quote not in wide.columns:
            continue
        # wide is sorted ascending, so the ratio series is already chronological.
        y = (wide[base] / wide[quote]).replace(
            [np.inf, -np.inf], np.nan).dropna().values
        if len(y) < 20:
            continue
        x      = np.arange(len(y))
        slope  = float(np.polyfit(x, y, 1)[0])
        median = float(np.median(y))
        result[pair] = round(slope / median if median != 0 else 0.0, 6)
    return result

def _pair_price_matrix(con, window_hours: float) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(latest per-asset row indexed by asset_id, wide [minute x asset] price
    matrix covering the trailing `window_hours`)."""
    latest = con.execute("""
        SELECT asset_id, price_usd, vwap_ratio, volume_z, spread_pct, timestamp
        FROM market_history
        WHERE timestamp = (SELECT MAX(timestamp) FROM market_history)
    """).df().set_index('asset_id')
    if latest.empty:
        return latest, pd.DataFrame()
    cutoff = pd.Timestamp(latest['timestamp'].iloc[0]) - pd.Timedelta(hours=window_hours)
    long = con.execute("""
        SELECT DATE_TRUNC('minute', timestamp) AS ts, asset_id, price_usd
        FROM market_history
        WHERE timestamp >= ? AND price_usd > 0
    """, [cutoff]).df()
    if long.empty:
        return latest, pd.DataFrame()
    wide = (long.sort_values('ts')
                .pivot_table(index='ts', columns='asset_id',
                             values='price_usd', aggfunc='last'))
    return latest, wide


def pair_signal(log_ratio: pd.Series, current: float, recent_hours: float) -> tuple[float, float, int]:
    """THE signal, shared with research/replay.py (and checked against it by a test):
    robust z-score (median / 1.4826*MAD) of log(BASE/QUOTE) over the trailing
    window, and the same over only the last `recent_hours` (a dislocation must
    still hold there, or it is a slow trend rather than something to revert).
    Returns (z, z_recent, n_samples); z is clamped to +-Z_SCORE_CLAMP."""
    vals = log_ratio.dropna()
    if len(vals) < MIN_PAIR_SAMPLES:
        return float('nan'), float('nan'), len(vals)
    recent = vals[vals.index >= vals.index[-1] - pd.Timedelta(hours=recent_hours)]
    z = mad_zscore(vals.to_numpy(), current)
    z_recent = mad_zscore(recent.to_numpy(), current) if len(recent) >= 3 else z
    return max(-Z_SCORE_CLAMP, min(Z_SCORE_CLAMP, z)), z_recent, len(vals)


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else f


def _log_ratio(wide: pd.DataFrame, base: str, quote: str) -> pd.Series:
    return np.log(wide[base] / wide[quote]).replace([np.inf, -np.inf], np.nan)


def get_pair_zscores(con, pairs: list[str], spec=None) -> dict[str, float]:
    """Current z for each directional 'BASE/QUOTE' pair (exits need the live z of
    pairs that are no longer candidates)."""
    from .research.replay import StrategySpec
    spec = spec or StrategySpec()
    if not pairs:
        return {}
    latest, wide = _pair_price_matrix(con, spec.window_hours)
    out = {}
    for p in set(pairs):
        if '/' not in p:
            continue
        base, quote = p.split('/', 1)
        if (base not in wide.columns or quote not in wide.columns
                or base not in latest.index or quote not in latest.index
                or not latest.loc[quote, 'price_usd']):
            continue
        cur = float(np.log(latest.loc[base, 'price_usd'] / latest.loc[quote, 'price_usd']))
        z, _, n = pair_signal(_log_ratio(wide, base, quote), cur, spec.recent_hours)
        if n >= MIN_PAIR_SAMPLES:
            out[p] = round(z, 3)
    return out


def _btc_24h_log_return(con) -> float | None:
    row = con.execute("""
        WITH b AS (SELECT timestamp, price_usd FROM market_history WHERE asset_id = 'BTC'
                   AND price_usd > 0)
        SELECT (SELECT price_usd FROM b ORDER BY timestamp DESC LIMIT 1),
               (SELECT price_usd FROM b WHERE timestamp <= (SELECT MAX(timestamp) FROM b)
                    - INTERVAL 24 HOURS ORDER BY timestamp DESC LIMIT 1)
    """).fetchone()
    if not row or not row[0] or not row[1]:
        return None
    return float(np.log(row[0] / row[1]))


def get_raw_anomalies(con: duckdb.DuckDBPyConnection,
                      relaxed_assets: set[str] | None = None,
                      spec=None) -> pd.DataFrame:
    """Dislocated pairs right now, using the active research spec's entry rule
    (default spec when nothing has been promoted). Same definition as replay."""
    from .research.replay import MAJOR_QUOTES, StrategySpec
    spec = spec or StrategySpec()
    relaxed_assets = relaxed_assets or set()
    latest, wide = _pair_price_matrix(con, spec.window_hours)
    if latest.empty or wide.empty:
        return pd.DataFrame()
    if spec.btc_regime != 'any':
        r = _btc_24h_log_return(con)
        if r is None or (spec.btc_regime == 'up') != (r > 0):
            return pd.DataFrame()

    rows = []
    assets = latest.index.tolist()
    for base in assets:
        if base not in wide.columns:
            continue
        base_px = latest.loc[base, 'price_usd']
        for quote in assets:
            if base == quote or quote not in wide.columns:
                continue
            if spec.quotes == 'majors' and quote not in MAJOR_QUOTES:
                continue
            quote_px = latest.loc[quote, 'price_usd']
            if not quote_px or not base_px:
                continue
            # Heightened mode: relax the threshold for pairs touching an asset with
            # an imminent token unlock so smaller pre-unlock dislocations surface.
            thresh = (min(spec.z_entry + 0.5, ZSCORE_BUY_THRESH_HEIGHTENED)
                      if (base in relaxed_assets or quote in relaxed_assets) else spec.z_entry)
            lr = _log_ratio(wide, base, quote)
            z, z_recent, n = pair_signal(lr, float(np.log(base_px / quote_px)), spec.recent_hours)
            if n < MIN_PAIR_SAMPLES or z >= thresh or z_recent >= thresh:
                continue
            rows.append({
                'pair':         f"{base}/{quote}",
                'base_asset':   base,
                'quote_asset':  quote,
                'ratio':        round(base_px / quote_px, 6),
                'mean_ratio':   round(float(np.exp(lr.median())), 6),
                'z_score':      round(z, 3),
                # imported/backfilled history has no order-book fields: None, not NaN
                'vwap_ratio':   _num(latest.loc[base, 'vwap_ratio']),
                'volume_z':     _num(latest.loc[base, 'volume_z']),
                'spread_pct':   _num(latest.loc[base, 'spread_pct']),
                'sample_count': n,
            })

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values('z_score').head(TOP_N_RAW).reset_index(drop=True)


def get_pair_persistence(con, pairs):
    if not pairs: return {}
    ph = ','.join(['?' for _ in pairs])
    df = con.execute(f"""
        SELECT top_pair, COUNT(*) as hits FROM llm_verdicts
        WHERE top_pair IN ({ph}) AND action = 'accumulate'
          AND timestamp >= ?
        GROUP BY top_pair
    """, [*pairs, utcnow() - pd.Timedelta(hours=24)]).df()
    return dict(zip(df['top_pair'], df['hits'])) if not df.empty else {}

def get_prev_z_scores(con, pairs):
    if not pairs: return {}
    ph = ','.join(['?' for _ in pairs])
    df = con.execute(f"""
        SELECT DISTINCT ON (top_pair) top_pair, z_score FROM llm_verdicts
        WHERE top_pair IN ({ph})
        ORDER BY top_pair, timestamp DESC
    """, pairs).df()
    return dict(zip(df['top_pair'], df['z_score'])) if not df.empty else {}

def build_candidates(con, fng_adj=0.0,
                     relaxed_assets: set[str] | None = None, spec=None
                     ) -> tuple[pd.DataFrame, str | None, str | None]:
    raw = get_raw_anomalies(con, relaxed_assets, spec)
    if raw.empty:
        return raw, None, None

    pairs       = raw['pair'].tolist()
    persistence = get_pair_persistence(con, pairs)
    prev_z      = get_prev_z_scores(con, pairs)
    reputations = get_pair_reputations(con, pairs)
    slopes      = get_pair_trend_slopes(con, pairs)

    raw['persistence_24h'] = raw['pair'].map(lambda p: persistence.get(p, 0))
    raw['z_velocity']      = raw['pair'].map(
        lambda p: round(raw.loc[raw['pair'] == p, 'z_score'].iloc[0] - prev_z[p], 3)
        if p in prev_z else None
    )
    raw['reputation']  = raw['pair'].map(lambda p: reputations.get(p, None))
    raw['trend_slope'] = raw['pair'].map(lambda p: slopes.get(p, 0.0))
    raw['rule_score']  = raw.apply(
        lambda r: rule_based_score(r, persistence, prev_z, reputations, slopes, fng_adj), axis=1
    )

    quote_warn = detect_dominance(raw, 'quote_asset')
    base_warn  = detect_dominance(raw, 'base_asset')
    top = raw.sort_values('rule_score').head(TOP_N_LLM).reset_index(drop=True)
    return top, quote_warn, base_warn

def derive_confidence(candidates: pd.DataFrame, top_pair: str,
                      fng_value: int = 50) -> int:
    if candidates.empty or top_pair not in candidates['pair'].values:
        return 5
    scores = candidates.set_index('pair')['rule_score']
    winner = scores[top_pair]
    others = scores.drop(top_pair)
    gap    = abs(others.min() - winner) if not others.empty else 0
    conf   = 5 + min(int(gap / 0.25), 4)
    row    = candidates[candidates['pair'] == top_pair].iloc[0]
    if row['spread_pct'] is not None and row['spread_pct'] > 0.1: conf -= 1
    if row['quote_asset'] in MEME_ASSETS:                          conf -= 1
    rep = row.get('reputation')
    if rep is not None:
        if rep >= 0.5:    conf = min(conf + 1, 10)
        elif rep <= -0.5: conf = max(conf - 2, 1)
    slope = abs(row.get('trend_slope', 0.0))
    if slope > TREND_SLOPE_THRESHOLD:
        conf = max(conf - 1, 1)
    # F&G modifier
    if fng_value <= FNG_FEAR:   conf = min(conf + 1, 10)
    elif fng_value >= FNG_GREED: conf = max(conf - 1, 1)
    return max(1, min(conf, 10))

def get_fiat_candidates(con) -> tuple[pd.DataFrame, bool]:
    date_range = con.execute("""
        SELECT DATEDIFF('day', MIN(timestamp), MAX(timestamp))
        FROM market_history WHERE source = 'live'
    """).fetchone()[0] or 0
    short_history = date_range < 14

    latest = con.execute("""
        SELECT asset_id, price_usd, vwap_ratio, volume_z, spread_pct, change_24h
        FROM market_history
        WHERE timestamp = (SELECT MAX(timestamp) FROM market_history)
    """).df()

    rows = []
    for _, r in latest.iterrows():
        asset = r['asset_id']
        hist  = con.execute(
            "SELECT price_usd FROM market_history WHERE asset_id=? ORDER BY timestamp DESC LIMIT 2000",
            [asset]).fetchdf()
        if len(hist) < MIN_PAIR_SAMPLES:
            continue
        prices_arr = hist['price_usd'].dropna().values
        z          = mad_zscore(prices_arr, r['price_usd'])
        if z >= ZSCORE_BUY_THRESH:
            continue
        rows.append({
            'asset_id':     asset,
            'price_usd':    round(r['price_usd'], 6),
            'mean_price':   round(float(np.median(prices_arr)), 6),
            'z_score':      round(z, 3),
            'vwap_ratio':   r['vwap_ratio'],
            'volume_z':     r['volume_z'],
            'spread_pct':   r['spread_pct'],
            'change_24h':   r['change_24h'],
            'sample_count': len(prices_arr),
        })

    df = pd.DataFrame(rows).sort_values('z_score').head(TOP_N_LLM).reset_index(drop=True) \
        if rows else pd.DataFrame()
    return df, short_history
