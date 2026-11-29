// Osmia dashboard. Plain JS; Chart.js, marked and DOMPurify come from cdnjs.
'use strict';

const $ = (sel, el = document) => el.querySelector(sel);
const api = async (path, opts) => {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const pct = (v, d = 2) => (v === null || v === undefined ? 'n/a' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`);
const num = (v, d = 2) => (v === null || v === undefined ? 'n/a' : Number(v).toFixed(d));
const cls = (v) => (v > 0 ? 'pos' : v < 0 ? 'neg' : '');
const day = (iso) => (iso ? new Date(iso).toISOString().slice(0, 16).replace('T', ' ') : 'n/a');
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const PALETTE = ['--accent', '--accent-2', '--good', '--bad', '--meh'];

function md(text) {
  if (window.marked && window.DOMPurify) return DOMPurify.sanitize(marked.parse(text || ''));
  return `<pre>${esc(text)}</pre>`;          // CDN blocked: show raw, still safe
}

const charts = {};
function lineChart(id, datasets, opts = {}) {
  if (!window.Chart) return;
  charts[id]?.destroy();
  const ink = css('--ink'), rule = css('--rule'), muted = css('--muted');
  charts[id] = new Chart($(`#${id}`), {
    type: 'line',
    data: { datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
      interaction: { mode: 'nearest', intersect: false },
      plugins: { legend: { labels: { color: ink, boxWidth: 12 } },
                 tooltip: { callbacks: { title: (it) => day(new Date(it[0].parsed.x).toISOString()) } } },
      scales: {
        x: { type: 'linear', grid: { color: rule },
             ticks: { color: muted, maxTicksLimit: 7, callback: (v) => new Date(v).toISOString().slice(5, 10) } },
        y: { grid: { color: rule }, ticks: { color: muted, callback: (v) => opts.yPct ? `${v}%` : v } },
      },
    },
  });
}
const series = (label, pts, i, extra = {}) => ({
  label, data: pts, borderColor: css(PALETTE[i % PALETTE.length]), backgroundColor: 'transparent',
  borderWidth: 2, pointRadius: 0, stepped: extra.stepped ?? false, borderDash: extra.dash || [],
});

// ── tabs ─────────────────────────────────────────────────────────────────────
const loaded = {};
function showTab(name) {
  document.querySelectorAll('.tabs button').forEach((b) => b.setAttribute('aria-selected', b.dataset.tab === name));
  document.querySelectorAll('.tab').forEach((s) => { s.hidden = s.id !== `tab-${name}`; });
  history.replaceState(null, '', `#${name}`);
  if (!loaded[name]) { loaded[name] = true; ({ overview, hypotheses, journal, try: tryTab })[name](); }
}
document.querySelectorAll('.tabs button').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.tab)));

// ── overview ─────────────────────────────────────────────────────────────────
async function overview() {
  try {
    const o = await api('/api/overview');
    const badge = $('#modeBadge');
    badge.hidden = false;
    badge.textContent = o.mode === 'demo' ? 'Public demo · replayed data' : 'Live';
    const st = o.hypotheses.by_status || {};
    const tested = Object.values(st).reduce((a, b) => a + b, 0);
    $('#stats').innerHTML = [
      ['Research cycles', o.hypotheses.runs],
      ['Hypotheses tested', tested],
      ['Accepted', st.accepted || 0],
      ['Rejected / retired', (st.rejected || 0) + (st.retired || 0)],
      ['Inconclusive', st.inconclusive || 0],
      ['Assets · days', `${o.data.assets} · ${o.data.start ? Math.round((new Date(o.data.end) - new Date(o.data.start)) / 864e5) : 0}`],
    ].map(([k, v]) => `<div class="stat"><div class="v">${esc(v)}</div><div class="k">${esc(k)}</div></div>`).join('');

    const lr = o.latest_run;
    if (!lr) { $('#latestRun').innerHTML = '<div class="empty">No research cycle yet.</div>'; }
    else {
      const s = lr.summary || {};
      const prop = s.proposer === 'llm' ? `LLM (${esc(s.llm_model || o.llm.model)})` : 'heuristic (no LLM in this run)';
      $('#latestRun').innerHTML = `<dl class="kv">
        <dt>Run</dt><dd>${esc(lr.run_id)}</dd>
        <dt>Train</dt><dd>${day(lr.data_start)} → ${day(lr.holdout_start)}</dd>
        <dt>Holdout</dt><dd>${day(lr.holdout_start)} → ${day(lr.data_end)}</dd>
        <dt>Proposer</dt><dd>${prop}</dd>
        <dt>Accepted</dt><dd>${esc((s.accepted || []).join(', ') || 'none')}</dd>
        <dt>Holdout buy &amp; hold</dt><dd class="${cls(s.basket_holdout_pct)}">${pct(s.basket_holdout_pct)}</dd>
      </dl>`;
      const d = await api(`/api/runs/${encodeURIComponent(lr.run_id)}`);
      const ds = d.hypotheses.filter((h) => h.results.holdout?.equity?.length).map((h, i) =>
        series(h.spec?.name || h.hypothesis_id, h.results.holdout.equity.map((p) => ({ x: Date.parse(p.ts), y: p.cum_pct })),
               i, { stepped: true, dash: h.author === 'baseline' ? [5, 4] : [] }));
      lineChart('equityChart', ds, { yPct: true });
      $('#equityNote').textContent = 'Dashed = baselines (the default strategy and, when history exists, the live LLM\'s own picks). '
        + 'Every hypothesis is judged against a matched random baseline: a random other pair held over the same entry and exit times as each of its trades.';
    }
    const act = o.active_strategy;
    $('#activeStrategy').innerHTML = act
      ? `<dl class="kv"><dt>Promoted</dt><dd>${esc(act.spec?.name || act.hypothesis_id)}</dd>
           <dt>Claim</dt><dd>${esc(act.statement)}</dd>
           <dt>q-value</dt><dd>${num(act.q_value, 4)}</dd><dt>Since</dt><dd>${day(act.promoted_at)}</dd></dl>`
      : '<p>The <b>default</b> strategy. No hypothesis has passed the FDR-controlled holdout test yet, '
        + 'so nothing has been promoted. When one does, the live paper trader adopts its entry rule and exits.</p>';
    const p = await api('/api/prices?bar_minutes=60');
    lineChart('priceChart', Object.entries(p.series).map(([a, ys], i) =>
      ({ ...series(a, ys.map((y, k) => ({ x: Date.parse(p.ts[k]), y })), i), borderWidth: 1 })));
  } catch (e) {
    $('#latestRun').innerHTML = `<div class="empty">Could not load: ${esc(e.message)}</div>`;
  }
}

// ── hypotheses ───────────────────────────────────────────────────────────────
let hypFilter = '';
async function hypotheses() {
  const statuses = ['', 'accepted', 'rejected', 'inconclusive', 'retired'];
  $('#statusFilters').innerHTML = statuses.map((s) =>
    `<button class="chip" data-s="${s}" aria-pressed="${s === hypFilter}">${s || 'all'}</button>`).join('');
  document.querySelectorAll('#statusFilters .chip').forEach((c) => c.addEventListener('click', () => {
    hypFilter = c.dataset.s; hypotheses();
  }));
  const rows = await api(`/api/hypotheses${hypFilter ? `?status=${hypFilter}` : ''}`);
  $('#hypList').innerHTML = rows.length ? rows.map((h) => `
    <article class="card hyp">
      <div>
        <h3>${esc(h.spec?.name || h.hypothesis_id)}<span class="author">${esc(h.author)}</span></h3>
        <p class="statement">${esc(h.statement)}</p>
        ${h.rationale ? `<p class="note">${esc(h.rationale)}</p>` : ''}
        <div class="meta">registered ${day(h.created_at)} · run ${esc(h.run_id)}</div>
        <details><summary>pre-registered spec</summary><pre class="spec">${esc(JSON.stringify(h.spec, null, 1))}</pre></details>
      </div>
      <div class="nums">
        <span class="verdict ${esc(h.status)}">${esc(h.status)}</span>
        <div>holdout trades ${esc(h.n ?? 'n/a')}</div>
        <div class="${cls(h.mean_pct)}">mean ${pct(h.mean_pct, 3)}/trade</div>
        <div class="${cls(h.diff_vs_random)}">vs random ${pct(h.diff_vs_random, 3)}</div>
        <div class="muted">95% CI [${num(h.diff_ci_low, 3)}, ${num(h.diff_ci_high, 3)}]</div>
      </div>
    </article>`).join('') : '<div class="empty card">No hypotheses with this status yet.</div>';
}

// ── journal ──────────────────────────────────────────────────────────────────
async function journal() {
  const rows = await api('/api/journal?limit=30');
  $('#journal').innerHTML = rows.length ? rows.map((j) => `
    <article class="card journal-entry">
      <div class="meta muted">${day(j.created_at)} · written by <b>${j.author === 'llm' ? 'the LLM' : 'Osmia (factual summary, no LLM)'}</b></div>
      <div class="md">${md(j.body_md)}</div>
    </article>`).join('') : '<div class="empty card">The journal is empty until the first research cycle finishes.</div>';
}

// ── try a strategy ───────────────────────────────────────────────────────────
const LABELS = {
  z_entry: 'Entry: z below', z_exit: 'Exit: z above', window_hours: 'Baseline window (h)',
  recent_hours: 'Must still hold over last (h)', max_hold_hours: 'Max hold (h)', stop_loss_pct: 'Stop loss (%)',
  max_open: 'Max open positions', cooldown_hours: 'Pair cooldown (h)', quotes: 'Quote assets', btc_regime: 'Only when BTC 24h is',
};
let space;
async function tryTab() {
  space = await api('/api/strategy-space');
  const f = $('#fields');
  const html = [];
  for (const [k, [lo, hi]] of Object.entries(space.bounds)) {
    const step = Number.isInteger(lo) && Number.isInteger(hi) && Number.isInteger(space.defaults[k]) ? 1 : 0.1;
    html.push(`<div class="field"><label for="f-${k}">${LABELS[k] || k}<output id="o-${k}"></output></label>
      <input type="range" id="f-${k}" name="${k}" min="${lo}" max="${hi}" step="${step}" value="${space.defaults[k]}"></div>`);
  }
  for (const [k, opts] of Object.entries(space.choices)) {
    html.push(`<div class="field"><label for="f-${k}">${LABELS[k] || k}</label>
      <select id="f-${k}" name="${k}">${opts.map((o) => `<option ${o === space.defaults[k] ? 'selected' : ''}>${o}</option>`).join('')}</select></div>`);
  }
  f.innerHTML = html.join('');
  f.querySelectorAll('input[type=range]').forEach((el) => {
    const sync = () => { $(`#o-${el.name}`).textContent = el.value; };
    el.addEventListener('input', sync); sync();
  });
  $('#resetBtn').onclick = () => { tryTab(); };
  // Shareable link that shows a result straight away: /?run#try
  if (new URLSearchParams(location.search).has('run')) $('#tryForm').requestSubmit();
}

$('#tryForm').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const body = {};
  new FormData(ev.target).forEach((v, k) => { body[k] = space.choices[k] ? v : Number(v); });
  const btn = $('#runBtn');
  btn.disabled = true; btn.textContent = 'Replaying…';
  $('#tryHint').textContent = '';
  try {
    const r = await api('/api/replay', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const s = r.strategy, rnd = r.random, c = r.vs_random;
    $('#tryHint').textContent = `${day(r.data.start)} → ${day(r.data.end)}, ${r.data.assets} assets`;
    $('#tryStats').innerHTML = `<div class="table-wrap"><table>
      <tr><th></th><th>Trades</th><th>Mean / trade</th><th>95% CI</th><th>Win rate</th><th>Total</th></tr>
      <tr><td>Your strategy</td><td>${s.n}</td><td class="${cls(s.mean_pct)}">${pct(s.mean_pct, 3)}</td>
          <td>[${num(s.ci_low, 3)}, ${num(s.ci_high, 3)}]</td><td>${s.win_rate === null ? 'n/a' : Math.round(s.win_rate * 100) + '%'}</td>
          <td class="${cls(s.total_pct)}">${pct(s.total_pct)}</td></tr>
      <tr><td>Random pair, same entry &amp; exit times</td><td>${rnd.n}</td><td class="${cls(rnd.mean_pct)}">${pct(rnd.mean_pct, 3)}</td>
          <td>[${num(rnd.ci_low, 3)}, ${num(rnd.ci_high, 3)}]</td><td>${rnd.win_rate === null ? 'n/a' : Math.round(rnd.win_rate * 100) + '%'}</td>
          <td class="${cls(rnd.total_pct)}">${pct(rnd.total_pct)}</td></tr>
    </table></div>
    <p>Strategy − random: <b class="${cls(c.diff_pct)}">${pct(c.diff_pct, 3)}</b> per trade, 95% CI [${num(c.ci_low, 3)}, ${num(c.ci_high, 3)}].
       Equal-weight buy &amp; hold over the window: <span class="${cls(r.basket_pct)}">${pct(r.basket_pct)}</span>.</p>`;
    lineChart('tryChart', [
      series('Your strategy', r.equity.map((p) => ({ x: Date.parse(p.ts), y: p.cum_pct })), 0, { stepped: true }),
      series('Matched random (avg of 3 seeds)', r.random_equity.map((p) => ({ x: Date.parse(p.ts), y: p.cum_pct })), 1, { stepped: true, dash: [5, 4] }),
    ], { yPct: true });
    $('#tryTrades').innerHTML = r.trades.length ? `<table><tr><th>Pair (buy/sell)</th><th>Entry</th><th>z</th><th>Held</th><th>Exit</th><th>Net</th></tr>
      ${r.trades.slice(-25).reverse().map((t) => `<tr><td>${esc(t.pair)}</td><td>${day(t.entry_ts)}</td><td>${num(t.entry_z)}</td>
        <td>${num(t.hold_hours, 1)}h</td><td>${esc(t.reason)}</td><td class="${cls(t.ret_pct)}">${pct(t.ret_pct, 3)}</td></tr>`).join('')}</table>`
      : '<div class="empty">No trades with these settings.</div>';
  } catch (e) {
    $('#tryStats').innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = 'Run replay';
  }
});

const TABS = ['overview', 'hypotheses', 'journal', 'try'];
const fromHash = () => {
  const t = (location.hash || '#overview').slice(1);
  return TABS.includes(t) ? t : 'overview';
};
window.addEventListener('DOMContentLoaded', () => showTab(fromHash()));
window.addEventListener('hashchange', () => showTab(fromHash()));
