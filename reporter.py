"""reporter.py — Console summary and HTML report generation.

Console:  top-N table with ticker, score, rating, and one-line rationale.
HTML:     full dashboard saved to reports/YYYY-MM-DD_HH-MM.html

Each stock card exposes every layer of the score:
  - Overall score + rating badge
  - 8 dimension bars (colour-coded, labelled with weight)
  - Sub-score breakdown beneath each dimension bar
  - Key metrics grid
  - Quality flag badges
  - Plain-English rationale
"""

import json
import os
from datetime import datetime

from jinja2 import Template

import config

# ---------------------------------------------------------------------------
# Console output
# ---------------------------------------------------------------------------

_RATING_COLOURS = {
    "Strong Buy": "\033[92m",   # bright green
    "Watch":      "\033[93m",   # bright yellow
    "Monitor":    "\033[94m",   # bright blue
    "Skip":       "\033[91m",   # bright red
}
_RESET = "\033[0m"
_BOLD  = "\033[1m"


def _fmt_pct(v):
    return f"{v:+.1%}" if v is not None else "—"


def _fmt_x(v):
    return f"{v:.1f}×" if v is not None else "—"


def render_console(results: list, top_n: int = None):
    """Print top-N stocks to terminal."""
    if top_n is None:
        top_n = config.CONSOLE_TOP_N

    # Filter and sort
    show = [r for r in results if r["rating"] != "Skip"]
    show.sort(key=lambda r: r["total_score"], reverse=True)
    show = show[:top_n]

    if not show:
        print("\n  No stocks met the minimum score threshold.")
        return

    print(f"\n{'─'*80}")
    print(f"  {_BOLD}TOP {len(show)} GROWTH CANDIDATES{_RESET}")
    print(f"{'─'*80}")
    print(f"  {'TICKER':<8} {'SCORE':>5}  {'RATING':<12} {'NAME':<28} {'SECTOR'}")
    print(f"  {'─'*74}")

    for r in show:
        col   = _RATING_COLOURS.get(r["rating"], "")
        score = f"{r['total_score']:.1f}"
        name  = (r["name"] or "")[:27]
        sect  = (r["sector"] or "")[:20]
        flags = "  [" + ", ".join(r["flags"][:2]) + "]" if r["flags"] else ""
        print(f"  {r['ticker']:<8} {col}{score:>5}  {r['rating']:<12}{_RESET} {name:<28} {sect}")
        if flags:
            print(f"  {'':<8} {'':<5}  {'':<12} {flags}")

    print(f"{'─'*80}\n")

    # One-line rationale per stock
    for r in show:
        col = _RATING_COLOURS.get(r["rating"], "")
        print(f"  {col}{r['ticker']}{_RESET} — {r['rationale']}")
    print()


# ---------------------------------------------------------------------------
# HTML template
# ---------------------------------------------------------------------------

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Stock Screener — {{ run_date }}</title>
<style>
  :root {
    --green:  #16a34a; --green-bg:  #dcfce7; --green-text: #14532d;
    --amber:  #d97706; --amber-bg:  #fef3c7; --amber-text: #78350f;
    --orange: #ea580c; --orange-bg: #ffedd5; --orange-text: #7c2d12;
    --red:    #dc2626; --red-bg:    #fee2e2; --red-text:   #7f1d1d;
    --blue:   #2563eb; --blue-bg:   #dbeafe; --blue-text:  #1e3a8a;
    --gray:   #6b7280; --gray-bg:   #f3f4f6; --gray-text:  #1f2937;
    --card-bg: #ffffff;
    --page-bg: #f8fafc;
    --border:  #e2e8f0;
    --text:    #0f172a;
    --muted:   #64748b;
  }

  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: var(--page-bg); color: var(--text); font-size: 14px; }

  /* ── Header ── */
  .header { background: #0f172a; color: #f8fafc; padding: 24px 32px; }
  .header h1 { font-size: 22px; font-weight: 700; letter-spacing: -0.5px; }
  .header .meta { margin-top: 8px; font-size: 13px; color: #94a3b8;
                  display: flex; gap: 24px; flex-wrap: wrap; }
  .header .meta span strong { color: #f1f5f9; }

  /* ── Controls ── */
  .controls { padding: 16px 32px; display: flex; gap: 12px; flex-wrap: wrap;
              align-items: center; background: #fff; border-bottom: 1px solid var(--border); }
  .controls label { font-size: 13px; color: var(--muted); }
  .controls select, .controls input { font-size: 13px; padding: 5px 10px;
    border: 1px solid var(--border); border-radius: 6px; background: #fff; }
  .filter-btn { padding: 5px 14px; border-radius: 6px; border: 1px solid var(--border);
                background: #fff; font-size: 13px; cursor: pointer; }
  .filter-btn.active { background: #0f172a; color: #fff; border-color: #0f172a; }
  .filter-btn.fav-active { background: #f59e0b; color: #fff; border-color: #f59e0b; }

  /* ── Favourite star ── */
  .fav-btn { background: none; border: none; cursor: pointer; font-size: 22px;
             line-height: 1; padding: 0; color: #d1d5db;
             transition: color 0.15s, transform 0.15s; }
  .fav-btn:hover { transform: scale(1.2); }
  .fav-btn.starred { color: #f59e0b; }

  /* ── Grid ── */
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(560px, 1fr));
          gap: 20px; padding: 24px 32px; }

  /* ── Card ── */
  .card { background: var(--card-bg); border: 1px solid var(--border);
          border-radius: 12px; overflow: hidden;
          box-shadow: 0 1px 3px rgba(0,0,0,.06); }
  .card.rating-strong_buy { border-left: 4px solid var(--green); }
  .card.rating-watch       { border-left: 4px solid var(--amber); }
  .card.rating-monitor     { border-left: 4px solid var(--orange); }

  /* Card header */
  .card-head { padding: 16px 18px 12px; display: flex; align-items: center;
               gap: 8px; border-bottom: 1px solid var(--border); }
  .card-head-left { flex: 1; min-width: 0; }
  .card-head-left .ticker { font-size: 20px; font-weight: 800; letter-spacing: -0.5px; }
  .card-head-left .company { font-size: 13px; color: var(--muted); margin-top: 2px; }
  .card-head-left .tags { display: flex; gap: 6px; margin-top: 7px; flex-wrap: wrap; }
  .tag { font-size: 11px; padding: 2px 8px; border-radius: 999px;
         background: var(--gray-bg); color: var(--gray-text); font-weight: 500; }
  .card-head-center { text-align: center; flex-shrink: 0; }
  .card-head-right { flex-shrink: 0; display: flex; align-items: center;
                     justify-content: flex-end; width: 40px; }
  .score-big { font-size: 36px; font-weight: 800; line-height: 1; }
  .score-big.green  { color: var(--green); }
  .score-big.amber  { color: var(--amber); }
  .score-big.orange { color: var(--orange); }
  .score-big.red    { color: var(--red); }
  .rating-badge { display: inline-block; margin-top: 5px; font-size: 11px;
                  font-weight: 700; padding: 3px 10px; border-radius: 999px;
                  letter-spacing: 0.5px; text-transform: uppercase; }
  .badge-strong_buy { background: var(--green-bg);  color: var(--green-text); }
  .badge-watch      { background: var(--amber-bg);  color: var(--amber-text); }
  .badge-monitor    { background: var(--orange-bg); color: var(--orange-text); }

  /* Dimensions */
  .dimensions { padding: 14px 18px; border-bottom: 1px solid var(--border); }
  .dim-row { margin-bottom: 10px; }
  .dim-row:last-child { margin-bottom: 0; }
  .dim-header { display: flex; justify-content: space-between; align-items: center;
                margin-bottom: 4px; cursor: pointer; user-select: none; }
  .dim-label { font-size: 12px; font-weight: 600; color: var(--text); display: flex;
               align-items: center; gap: 6px; }
  .dim-weight { font-size: 10px; color: var(--muted); font-weight: 400; }
  .dim-score-num { font-size: 13px; font-weight: 700; }
  .dim-score-num.green  { color: var(--green); }
  .dim-score-num.amber  { color: var(--amber); }
  .dim-score-num.orange { color: var(--orange); }
  .dim-score-num.red    { color: var(--red); }
  .dim-score-num.gray   { color: var(--muted); }

  /* Progress bar */
  .bar-track { height: 8px; background: #f1f5f9; border-radius: 999px; overflow: hidden; }
  .bar-fill  { height: 100%; border-radius: 999px; transition: width 0.3s ease; }
  .bar-green  { background: var(--green); }
  .bar-amber  { background: var(--amber); }
  .bar-orange { background: var(--orange); }
  .bar-red    { background: var(--red); }
  .bar-gray   { background: #cbd5e1; }

  /* Sub-scores (collapsible) */
  .sub-scores { display: none; margin-top: 7px; padding: 8px 10px;
                background: var(--page-bg); border-radius: 6px;
                border: 1px solid var(--border); }
  .sub-scores.open { display: block; }
  .sub-row { display: flex; align-items: center; gap: 8px; margin-bottom: 5px; }
  .sub-row:last-child { margin-bottom: 0; }
  .sub-label { font-size: 11px; color: var(--muted); width: 160px; flex-shrink: 0; }
  .sub-bar-track { flex: 1; height: 5px; background: #e2e8f0; border-radius: 999px; overflow: hidden; }
  .sub-bar-fill  { height: 100%; border-radius: 999px; }
  .sub-num { font-size: 11px; font-weight: 600; width: 32px; text-align: right; flex-shrink: 0; }
  .sub-na { font-size: 11px; color: #94a3b8; font-style: italic; }
  .expand-hint { font-size: 10px; color: #94a3b8; margin-left: 4px; }

  /* Key metrics grid */
  .metrics { display: grid; grid-template-columns: repeat(4, 1fr);
             gap: 8px; padding: 14px 18px; border-bottom: 1px solid var(--border); }
  .metric-cell { text-align: center; }
  .metric-val { font-size: 15px; font-weight: 700; }
  .metric-val.positive { color: var(--green); }
  .metric-val.negative { color: var(--red); }
  .metric-val.neutral  { color: var(--text); }
  .metric-lbl { font-size: 10px; color: var(--muted); margin-top: 2px; text-transform: uppercase;
                letter-spacing: 0.4px; }

  /* Flags */
  .flags { padding: 10px 18px; display: flex; flex-wrap: wrap; gap: 6px;
           border-bottom: 1px solid var(--border); min-height: 0; }
  .flags:empty { display: none; }
  .flag-pill { font-size: 11px; font-weight: 500; padding: 3px 9px;
               border-radius: 999px; white-space: nowrap; }
  .flag-green  { background: var(--green-bg);  color: var(--green-text); }
  .flag-amber  { background: var(--amber-bg);  color: var(--amber-text); }
  .flag-red    { background: var(--red-bg);    color: var(--red-text); }
  .flag-blue   { background: var(--blue-bg);   color: var(--blue-text); }
  .flag-gray   { background: var(--gray-bg);   color: var(--gray-text); }

  /* Rationale */
  .rationale { padding: 12px 18px; font-size: 13px; color: var(--muted);
               line-height: 1.6; }

  /* Footer */
  footer { text-align: center; padding: 24px; font-size: 12px; color: var(--muted); }
</style>
</head>
<body>

<!-- ── Header ── -->
<div class="header">
  <h1>📈 Growth Stock Screener</h1>
  <div class="meta">
    <span>Run: <strong>{{ run_date }}</strong></span>
    <span>Screened: <strong>{{ total_screened }}</strong> stocks</span>
    <span>Strong Buy: <strong>{{ counts.strong_buy }}</strong></span>
    <span>Watch: <strong>{{ counts.watch }}</strong></span>
    <span>Monitor: <strong>{{ counts.monitor }}</strong></span>
    <span>Excluded: <strong>{{ counts.skip }}</strong></span>
    {% if sector_filter %}<span>Sector filter: <strong>{{ sector_filter }}</strong></span>{% endif %}
    {% if risk_profile %}<span>Profile: <strong>{{ risk_profile }}</strong></span>{% endif %}
  </div>
</div>

<!-- ── Controls ── -->
<div class="controls">
  <label>Filter:</label>
  <button class="filter-btn active" onclick="filterCards('all', this)">All</button>
  <button class="filter-btn" onclick="filterCards('strong_buy', this)">Strong Buy</button>
  <button class="filter-btn" onclick="filterCards('watch', this)">Watch</button>
  <button class="filter-btn" onclick="filterCards('monitor', this)">Monitor</button>
  <button class="filter-btn" id="fav-filter-btn" onclick="filterCards('favorites', this)">★ Favorites</button>
  <label style="margin-left:12px">Sort:</label>
  <select onchange="sortCards(this.value)">
    <option value="score">Overall Score</option>
    <option value="growth">Growth Quality</option>
    <option value="fcf">Free Cash Flow</option>
    <option value="quality">Business Quality</option>
    <option value="timing">Entry Timing</option>
  </select>
  <label style="margin-left:12px">Expand all sub-scores:</label>
  <button class="filter-btn" onclick="toggleAllSubs(true)">Expand</button>
  <button class="filter-btn" onclick="toggleAllSubs(false)">Collapse</button>
</div>

<!-- ── Cards grid ── -->
<div class="grid" id="card-grid">
{% for r in results %}
{% set score_cls = 'green' if r.total_score >= 72 else ('amber' if r.total_score >= 56 else ('orange' if r.total_score >= 40 else 'red')) %}
{% set rating_key = r.rating | lower | replace(' ', '_') %}
<div class="card rating-{{ rating_key }}"
     data-ticker="{{ r.ticker }}"
     data-score="{{ r.total_score }}"
     data-rating="{{ rating_key }}"
     data-fav="false"
     data-growth="{{ r.dimensions.growth_quality.score or 0 }}"
     data-fcf="{{ r.dimensions.free_cash_flow.score or 0 }}"
     data-quality="{{ r.dimensions.business_quality.score or 0 }}"
     data-timing="{{ r.dimensions.entry_timing.score or 0 }}">

  <!-- Card header -->
  <div class="card-head">
    <div class="card-head-left">
      <div class="ticker">{{ r.ticker }}</div>
      <div class="company">{{ r.name }}</div>
      <div class="tags">
        {% if r.sector %}<span class="tag">{{ r.sector }}</span>{% endif %}
        {% if r.country %}<span class="tag">{{ r.country }}</span>{% endif %}
        {% if r.market_cap %}<span class="tag">${{ "%.1f"|format(r.market_cap / 1e9) }}B</span>{% endif %}
        {% if r.analyst_count is not none %}
          <span class="tag" title="Analyst coverage">{{ r.analyst_count }} analysts</span>
        {% endif %}
      </div>
    </div>
    <div class="card-head-center">
      <div class="score-big {{ score_cls }}">{{ "%.0f"|format(r.total_score) }}</div>
      <span class="rating-badge badge-{{ rating_key }}">{{ r.rating }}</span>
    </div>
    <div class="card-head-right">
      <button class="fav-btn" id="fav-{{ r.ticker }}" onclick="toggleFav('{{ r.ticker }}')" title="Add to favorites">☆</button>
    </div>
  </div>

  <!-- 8 Dimension bars -->
  <div class="dimensions">
  {% set dim_labels = {
    'growth_quality':     'Growth Quality',
    'free_cash_flow':     'Free Cash Flow',
    'business_quality':   'Business Quality',
    'valuation':          'Valuation',
    'operating_leverage': 'Operating Leverage',
    'ownership_signals':  'Ownership Signals',
    'sentiment_momentum': 'Sentiment & Momentum',
    'entry_timing':       'Entry Timing'
  } %}
  {% set sub_labels = {
    'revenue_growth':         'Revenue growth YoY',
    'eps_growth':             'EPS growth YoY',
    'gross_margin_trend':     'Gross margin trend',
    'rule_of_40':             'Rule of 40',
    'fcf_margin':             'FCF margin',
    'fcf_growth':             'FCF growth YoY',
    'ocf_quality':            'OCF / Net income',
    'roic':                   'ROIC',
    'gross_margin':           'Gross margin level',
    'sbc_penalty':            'SBC % revenue',
    'ev_fcf':                 'EV / FCF',
    'peg':                    'PEG ratio',
    'ev_sales':               'EV / Sales',
    'op_margin_delta':        'Op. margin Δ YoY',
    'gross_margin_delta':     'Gross margin Δ YoY',
    'insider_ownership':      'Insider ownership %',
    'insider_activity':       'Net insider buys (90d)',
    'institutional_momentum': 'Inst. ownership level',
    'news_sentiment':         'News sentiment',
    'estimate_revisions':     'Estimate revisions',
    'earnings_surprise':      'Earnings surprise avg',
    'price_vs_ma200':         'Price vs 200-day MA',
    'rsi':                    'RSI',
    'short_interest':         'Short interest %',
    '52w_position':           '52-week range pos.'
  } %}
  {% for dim_key, dim_data in r.dimensions.items() %}
    {% set ds = dim_data.score %}
    {% set bar_cls = 'bar-green' if ds and ds >= 70 else ('bar-amber' if ds and ds >= 50 else ('bar-orange' if ds and ds >= 35 else ('bar-red' if ds else 'bar-gray'))) %}
    {% set num_cls = 'green' if ds and ds >= 70 else ('amber' if ds and ds >= 50 else ('orange' if ds and ds >= 35 else ('red' if ds else 'gray'))) %}
    {% set dim_id = r.ticker + '_' + dim_key %}
    <div class="dim-row">
      <div class="dim-header" onclick="toggleSub('{{ dim_id }}')">
        <span class="dim-label">
          {{ dim_labels.get(dim_key, dim_key) }}
          <span class="dim-weight">{{ "%.0f"|format(dim_data.weight * 100) }}%</span>
          <span class="expand-hint">▸</span>
        </span>
        <span class="dim-score-num {{ num_cls }}">
          {% if ds is not none %}{{ "%.0f"|format(ds) }}{% else %}—{% endif %}
        </span>
      </div>
      <div class="bar-track">
        <div class="bar-fill {{ bar_cls }}" style="width:{{ ds or 0 }}%"></div>
      </div>
      <!-- Sub-scores (hidden until expanded) -->
      <div class="sub-scores" id="{{ dim_id }}">
        {% for sub_key, sub_val in dim_data.subs.items() %}
        <div class="sub-row">
          <span class="sub-label">{{ sub_labels.get(sub_key, sub_key) }}</span>
          {% if sub_val is not none %}
            {% set sub_cls = 'bar-green' if sub_val >= 70 else ('bar-amber' if sub_val >= 50 else ('bar-orange' if sub_val >= 35 else 'bar-red')) %}
            {% set sub_num_cls = 'color:var(--green)' if sub_val >= 70 else ('color:var(--amber)' if sub_val >= 50 else ('color:var(--orange)' if sub_val >= 35 else 'color:var(--red)')) %}
            <div class="sub-bar-track">
              <div class="sub-bar-fill {{ sub_cls }}" style="width:{{ sub_val }}%"></div>
            </div>
            <span class="sub-num" style="{{ sub_num_cls }}">{{ "%.0f"|format(sub_val) }}</span>
          {% else %}
            <span class="sub-na">— no data</span>
          {% endif %}
        </div>
        {% endfor %}
      </div>
    </div>
  {% endfor %}
  </div>

  <!-- Key metrics -->
  <div class="metrics">
    {% set km = r.key_metrics %}
    {% macro mval(v, fmt='pct', label='') %}
      {% if v is not none %}
        {% if fmt == 'pct' %}
          {% set fv = "%.0f"|format(v * 100) + "%" %}
          {% set cls = 'positive' if v > 0 else ('negative' if v < 0 else 'neutral') %}
        {% elif fmt == 'x' %}
          {% set fv = "%.1f"|format(v) + "×" %}
          {% set cls = 'neutral' %}
        {% elif fmt == 'raw' %}
          {% set fv = "%.1f"|format(v) %}
          {% set cls = 'neutral' %}
        {% endif %}
      {% else %}
        {% set fv = '—' %}{% set cls = 'neutral' %}
      {% endif %}
      <div class="metric-cell">
        <div class="metric-val {{ cls }}">{{ fv }}</div>
        <div class="metric-lbl">{{ label }}</div>
      </div>
    {% endmacro %}
    {{ mval(km.revenue_growth, 'pct', 'Rev Growth') }}
    {{ mval(km.gross_margin,   'pct', 'Gross Margin') }}
    {{ mval(km.fcf_margin,     'pct', 'FCF Margin') }}
    {{ mval(km.roic,           'pct', 'ROIC') }}
    {{ mval(km.ev_fcf,         'x',   'EV/FCF') }}
    {{ mval(km.ev_sales,       'x',   'EV/Sales') }}
    {{ mval(km.price_vs_ma200, 'pct', 'vs 200-MA') }}
    {{ mval(km.rsi,            'raw', 'RSI') }}
  </div>

  <!-- Flag badges -->
  {% if r.flags %}
  <div class="flags">
    {% set flag_styles = {
      'Rule of 40 ✓':              'flag-green',
      'Rule of 40 ★ Exceptional':  'flag-green',
      'Founder-led':               'flag-blue',
      'Insider buying':            'flag-green',
      'Smart money building':      'flag-blue',
      'Consistent earnings beater':'flag-green',
      'Recent upgrade':            'flag-blue',
      'Margin expanding':          'flag-green',
      'High short interest':       'flag-red',
      'SBC concern':               'flag-red',
      'Earnings quality risk':     'flag-amber'
    } %}
    {% for flag in r.flags %}
      <span class="flag-pill {{ flag_styles.get(flag, 'flag-gray') }}">{{ flag }}</span>
    {% endfor %}
  </div>
  {% endif %}

  <!-- Rationale -->
  <div class="rationale">{{ r.rationale }}</div>

</div>
{% endfor %}
</div>

<footer>Generated by Growth Stock Screener · {{ run_date }}</footer>

<script>
// ── Favourites (persisted in localStorage) ───────────────────────────────
const FAV_KEY = 'screener_favorites';

function getFavs() {
  try { return new Set(JSON.parse(localStorage.getItem(FAV_KEY) || '[]')); }
  catch(e) { return new Set(); }
}

function saveFavs(set) {
  localStorage.setItem(FAV_KEY, JSON.stringify([...set]));
}

function toggleFav(ticker) {
  const favs = getFavs();
  const btn  = document.getElementById('fav-' + ticker);
  if (favs.has(ticker)) {
    favs.delete(ticker);
    btn.textContent = '☆';
    btn.classList.remove('starred');
    document.getElementById('fav-' + ticker).closest('.card').dataset.fav = 'false';
  } else {
    favs.add(ticker);
    btn.textContent = '★';
    btn.classList.add('starred');
    document.getElementById('fav-' + ticker).closest('.card').dataset.fav = 'true';
  }
  saveFavs(favs);
  // Refresh favorites filter if active
  const activeBtn = document.querySelector('.fav-active');
  if (activeBtn) filterCards('favorites', activeBtn);
}

function initFavs() {
  const favs = getFavs();
  document.querySelectorAll('.card').forEach(card => {
    const ticker = card.dataset.ticker;
    const btn = document.getElementById('fav-' + ticker);
    if (!btn) return;
    if (favs.has(ticker)) {
      btn.textContent = '★';
      btn.classList.add('starred');
      card.dataset.fav = 'true';
    } else {
      card.dataset.fav = 'false';
    }
  });
}

// ── Filter by rating ──────────────────────────────────────────────────────
function filterCards(rating, btn) {
  document.querySelectorAll('.filter-btn').forEach(b => {
    b.classList.remove('active');
    b.classList.remove('fav-active');
  });
  if (rating === 'favorites') {
    btn.classList.add('fav-active');
  } else {
    btn.classList.add('active');
  }
  const favs = getFavs();
  document.querySelectorAll('.card').forEach(card => {
    if (rating === 'all') {
      card.style.display = '';
    } else if (rating === 'favorites') {
      card.style.display = favs.has(card.dataset.ticker) ? '' : 'none';
    } else {
      card.style.display = card.dataset.rating === rating ? '' : 'none';
    }
  });
}

// ── Sort cards ────────────────────────────────────────────────────────────
function sortCards(key) {
  const grid = document.getElementById('card-grid');
  const cards = Array.from(grid.children).filter(c => c.classList.contains('card'));
  const field = { score:'score', growth:'growth', fcf:'fcf', quality:'quality', timing:'timing' }[key] || 'score';
  cards.sort((a, b) => parseFloat(b.dataset[field]) - parseFloat(a.dataset[field]));
  cards.forEach(c => grid.appendChild(c));
}

// ── Toggle sub-scores for one dimension ──────────────────────────────────
function toggleSub(id) {
  const el = document.getElementById(id);
  if (!el) return;
  el.classList.toggle('open');
  const arrow = el.previousElementSibling && el.previousElementSibling.querySelector('.expand-hint');
  if (arrow) arrow.textContent = el.classList.contains('open') ? '▾' : '▸';
}

// ── Expand / collapse all sub-scores ─────────────────────────────────────
function toggleAllSubs(open) {
  document.querySelectorAll('.sub-scores').forEach(el => {
    if (open) el.classList.add('open'); else el.classList.remove('open');
  });
  document.querySelectorAll('.expand-hint').forEach(el => {
    el.textContent = open ? '▾' : '▸';
  });
}

// ── Init on load ──────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', initFavs);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Flag colour helpers
# ---------------------------------------------------------------------------

_FLAG_STYLES = {
    "Rule of 40 ✓":               "flag-green",
    "Rule of 40 ★ Exceptional":   "flag-green",
    "Founder-led":                "flag-blue",
    "Insider buying":             "flag-green",
    "Smart money building":       "flag-blue",
    "Consistent earnings beater": "flag-green",
    "Recent upgrade":             "flag-blue",
    "Margin expanding":           "flag-green",
    "High short interest":        "flag-red",
    "SBC concern":                "flag-red",
    "Earnings quality risk":      "flag-amber",
}


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------

def render_html(
    results: list,
    total_screened: int,
    sector_filter: str = None,
    risk_profile: str = None,
) -> str:
    """Render results to HTML and save to reports/. Returns the file path."""

    os.makedirs(config.REPORTS_DIR, exist_ok=True)

    # Sort: strong buys first, then by score descending (skip excluded)
    show = [r for r in results if r["rating"] != "Skip"]
    show.sort(key=lambda r: r["total_score"], reverse=True)

    counts = {
        "strong_buy": sum(1 for r in results if r["rating"] == "Strong Buy"),
        "watch":      sum(1 for r in results if r["rating"] == "Watch"),
        "monitor":    sum(1 for r in results if r["rating"] == "Monitor"),
        "skip":       sum(1 for r in results if r["rating"] == "Skip"),
    }

    run_date = datetime.now().strftime("%Y-%m-%d %H:%M")
    tmpl     = Template(_HTML_TEMPLATE)
    html     = tmpl.render(
        results        = show,
        run_date       = run_date,
        total_screened = total_screened,
        counts         = counts,
        sector_filter  = sector_filter,
        risk_profile   = risk_profile,
    )

    filename = datetime.now().strftime("%Y-%m-%d_%H-%M") + ".html"
    filepath = os.path.join(config.REPORTS_DIR, filename)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(html)

    return filepath


# ---------------------------------------------------------------------------
# JSON export (for GitHub Pages SPA)
# ---------------------------------------------------------------------------

def render_json(
    results: list,
    path: str = "docs/data/results.json",
    total_screened: int = 0,
    sector_filter: str = None,
    risk_profile: str = "growth",
) -> str:
    """Serialize scored results to JSON for the static SPA. Returns the file path."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = {
        "meta": {
            "generated": datetime.now().isoformat(),
            "total_screened": total_screened,
            "sector_filter": sector_filter,
            "risk_profile": risk_profile,
        },
        "stocks": results,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    return path
