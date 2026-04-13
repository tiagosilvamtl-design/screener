"""scorer.py — 8-dimension scoring model.

Each dimension returns a score 0–100. Dimensions are combined using the
weights defined in config.WEIGHTS. Missing data is handled by re-weighting
the available sub-scores proportionally — a stock is never penalized for
a data gap, only for a bad metric.

Public API:
    score_stock(candidate: dict, weights: dict | None) → result dict
    get_rating(score: float) → str
"""

import re
import config

# ---------------------------------------------------------------------------
# Core math helpers
# ---------------------------------------------------------------------------

def _v(d: dict, *keys, default=None):
    """Safe nested dict access: _v(c, 'growth', 'revenueGrowth')."""
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
        if d is None:
            return default
    return d


def _scale(value, breakpoints: list[tuple]):
    """Piecewise-linear interpolation between (raw_value, score) breakpoints.

    Clamps to the score of the outermost breakpoints.
    Returns None if value is None.
    """
    if value is None:
        return None
    bps = sorted(breakpoints, key=lambda x: x[0])
    if value <= bps[0][0]:
        return float(bps[0][1])
    if value >= bps[-1][0]:
        return float(bps[-1][1])
    for i in range(len(bps) - 1):
        x0, y0 = bps[i]
        x1, y1 = bps[i + 1]
        if x0 <= value <= x1:
            t = (value - x0) / (x1 - x0)
            return float(y0 + t * (y1 - y0))
    return None


def _wavg(scores_weights: list[tuple]):
    """Weighted average of (score, weight) pairs.

    Skips None scores and re-normalizes remaining weights.
    Returns None only if every score is None.
    """
    total_w = sum(w for s, w in scores_weights if s is not None)
    if total_w == 0:
        return None
    total_s = sum(s * w for s, w in scores_weights if s is not None)
    return round(total_s / total_w, 2)


def _pct(v):
    """Return float or None, coercing falsy-but-zero values carefully."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Scoring curves (all tunable here)
# ---------------------------------------------------------------------------

_CURVES = {
    "revenue_growth":    [(-0.20, 0), (0.0, 20), (0.10, 45), (0.20, 65),
                          (0.30, 78), (0.50, 90), (0.70, 100)],
    "eps_growth":        [(-0.30, 0), (0.0, 25), (0.10, 45), (0.20, 60),
                          (0.30, 72), (0.50, 88), (0.80, 100)],
    "gross_margin_trend":[(-0.10, 0), (-0.03, 20), (0.0, 40),
                          (0.05, 65), (0.10, 82), (0.20, 100)],
    "rule_of_40":        [(0, 15), (20, 35), (40, 72), (60, 90), (80, 100)],
    "fcf_margin":        [(-0.20, 0), (0.0, 25), (0.05, 42), (0.10, 58),
                          (0.20, 76), (0.30, 90), (0.40, 100)],
    "fcf_growth":        [(-0.50, 0), (0.0, 25), (0.15, 48), (0.30, 65),
                          (0.50, 80), (1.0, 95), (2.0, 100)],
    "ocf_quality":       [(0.0, 15), (0.5, 30), (0.8, 45), (1.0, 58),
                          (1.5, 75), (2.0, 88), (3.0, 100)],
    "roic":              [(0.0, 10), (0.05, 30), (0.10, 50), (0.15, 65),
                          (0.20, 78), (0.30, 90), (0.40, 100)],
    "gross_margin_lvl":  [(0.0, 0), (0.20, 20), (0.40, 50), (0.55, 68),
                          (0.70, 82), (0.85, 93), (1.0, 100)],
    "sbc_ratio":         [(0.0, 100), (0.05, 88), (0.10, 70), (0.15, 45),
                          (0.20, 15), (0.30, 0)],
    "ev_fcf":            [(5, 100), (15, 82), (30, 62), (50, 38),
                          (80, 15), (150, 0)],
    "ev_sales":          [(1, 100), (3, 76), (5, 58), (8, 42),
                          (12, 25), (20, 8), (30, 0)],
    "peg":               [(0.5, 100), (1.0, 80), (1.5, 65), (2.0, 45),
                          (3.0, 20), (5.0, 0)],
    "op_margin_delta":   [(-0.05, 0), (-0.02, 20), (0.0, 40), (0.01, 55),
                          (0.03, 75), (0.05, 88), (0.10, 100)],
    "gm_delta":          [(-0.05, 0), (-0.02, 20), (0.0, 42), (0.02, 60),
                          (0.05, 80), (0.08, 100)],
    "insider_ownership": [(0.0, 20), (0.05, 42), (0.10, 62), (0.15, 75),
                          (0.20, 85), (0.30, 95), (0.50, 100)],
    "insider_activity":  [(-5, 0), (-2, 20), (0, 45), (1, 65),
                          (2, 80), (4, 92), (6, 100)],
    "inst_momentum":     [(0.0, 80), (0.20, 72), (0.40, 55), (0.60, 35),
                          (0.80, 18), (1.0, 5)],
    "news_sentiment":    [(-0.40, 0), (-0.15, 25), (0.0, 45), (0.15, 65),
                          (0.30, 82), (0.50, 100)],
    "estimate_revisions":[(-8, 0), (-3, 20), (0, 45), (2, 62),
                          (5, 80), (10, 100)],
    "earnings_surprise": [(-0.20, 0), (-0.05, 25), (0.0, 42), (0.05, 60),
                          (0.10, 75), (0.20, 90), (0.30, 100)],
    "price_vs_ma200":    [(-0.30, 78), (-0.15, 90), (-0.05, 82), (0.0, 70),
                          (0.10, 55), (0.20, 35), (0.30, 15), (0.40, 0)],
    "rsi":               [(0, 78), (25, 90), (40, 80), (55, 65),
                          (65, 48), (72, 25), (75, 5)],
    "short_interest":    [(0.0, 68), (0.05, 65), (0.08, 58), (0.12, 45),
                          (0.15, 32), (0.20, 18), (0.30, 5)],
    "52w_position":      [(0.0, 90), (0.25, 75), (0.50, 52),
                          (0.75, 30), (1.0, 10)],
}


# ---------------------------------------------------------------------------
# Dimension 1 — Growth Quality (20%)
# ---------------------------------------------------------------------------

def _score_growth_quality(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["growth_quality"]
    g    = c.get("growth") or {}
    fund = c.get("yf_fund") or {}

    rev_growth = _pct(g.get("revenueGrowth"))
    eps_growth = _pct(g.get("epsgrowth"))
    gp_growth  = _pct(g.get("grossProfitGrowth"))

    # yfinance fallbacks when FMP financial-growth is unavailable (non-S&P 500)
    if rev_growth is None:
        rev_growth = _pct(fund.get("revenue_growth_yf"))  # TTM YoY from yfinance info
    if rev_growth is None and fund.get("revenue_yr0") and fund.get("revenue_yr1") and fund["revenue_yr1"] > 0:
        rev_growth = (fund["revenue_yr0"] - fund["revenue_yr1"]) / abs(fund["revenue_yr1"])
    if eps_growth is None:
        eps_growth = _pct(fund.get("earnings_growth_yf"))  # TTM YoY from yfinance info
    if eps_growth is None and fund.get("net_income_yr0") and fund.get("net_income_yr1") and fund["net_income_yr1"] != 0:
        eps_growth = (fund["net_income_yr0"] - fund["net_income_yr1"]) / abs(fund["net_income_yr1"])
    if gp_growth is None and fund.get("gross_profit_yr0") and fund.get("gross_profit_yr1") and fund["gross_profit_yr1"] > 0:
        gp_growth = (fund["gross_profit_yr0"] - fund["gross_profit_yr1"]) / abs(fund["gross_profit_yr1"])

    # Rule of 40: (rev growth %) + (FCF margin %)
    fcf   = _pct(fund.get("fcf_ttm"))
    rev   = _pct(fund.get("revenue_ttm"))
    # Fallback: compute from annual
    if (fcf is None or rev is None) and fund.get("fcf_yr0") and fund.get("revenue_yr0"):
        fcf = fund["fcf_yr0"]
        rev = fund["revenue_yr0"]

    fcf_margin_pct = (fcf / rev * 100) if (fcf and rev and rev > 0) else None
    rev_growth_pct = (rev_growth * 100) if rev_growth is not None else None
    rule_of_40_val = None
    if rev_growth_pct is not None and fcf_margin_pct is not None:
        rule_of_40_val = rev_growth_pct + fcf_margin_pct

    subs = {
        "revenue_growth":    _scale(rev_growth, _CURVES["revenue_growth"]),
        "eps_growth":        _scale(eps_growth, _CURVES["eps_growth"]),
        "gross_margin_trend":_scale(gp_growth,  _CURVES["gross_margin_trend"]),
        "rule_of_40":        _scale(rule_of_40_val, _CURVES["rule_of_40"]),
    }

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {"rule_of_40_val": rule_of_40_val}


# ---------------------------------------------------------------------------
# Dimension 2 — Free Cash Flow (15%)
# ---------------------------------------------------------------------------

def _score_free_cash_flow(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["free_cash_flow"]
    g    = c.get("growth") or {}
    fund = c.get("yf_fund") or {}

    # FCF margin: prefer TTM, fall back to most recent annual
    fcf = _pct(fund.get("fcf_ttm"))
    rev = _pct(fund.get("revenue_ttm"))
    if (fcf is None or rev is None):
        fcf = _pct(fund.get("fcf_yr0"))
        rev = _pct(fund.get("revenue_yr0"))
    fcf_margin = (fcf / rev) if (fcf is not None and rev and rev > 0) else None

    # FCF growth from FMP (more reliable), fall back to yf annual
    fcf_growth = _pct(g.get("freeCashFlowGrowth"))
    if fcf_growth is None and fund.get("fcf_yr0") and fund.get("fcf_yr1") and fund["fcf_yr1"] != 0:
        fcf_growth = (fund["fcf_yr0"] - fund["fcf_yr1"]) / abs(fund["fcf_yr1"])

    # OCF quality: OCF / Net Income (>1 = earnings backed by cash)
    ocf = _pct(fund.get("ocf_ttm") or fund.get("ocf_yr0"))
    ni  = _pct(fund.get("net_income_ttm") or fund.get("net_income_yr0"))
    ocf_ratio = (ocf / ni) if (ocf is not None and ni and ni > 0) else None

    subs = {
        "fcf_margin":  _scale(fcf_margin,  _CURVES["fcf_margin"]),
        "fcf_growth":  _scale(fcf_growth,  _CURVES["fcf_growth"]),
        "ocf_quality": _scale(ocf_ratio,   _CURVES["ocf_quality"]),
    }

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {"fcf_margin": fcf_margin, "ocf_ratio": ocf_ratio}


# ---------------------------------------------------------------------------
# Dimension 3 — Business Quality (15%)
# ---------------------------------------------------------------------------

def _score_business_quality(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["business_quality"]
    m    = c.get("metrics") or {}
    fund = c.get("yf_fund") or {}

    roic        = _pct(m.get("returnOnInvestedCapitalTTM")) or _pct(fund.get("roic"))
    gross_marg  = _pct(fund.get("gross_margin"))
    # SBC %: prefer FMP key-metrics (TTM), fall back to yf annual
    sbc_ratio_fmp = _pct(m.get("stockBasedCompensationToRevenueTTM"))
    sbc_ratio = sbc_ratio_fmp
    if sbc_ratio is None and fund.get("sbc_yr0") and fund.get("revenue_yr0") and fund["revenue_yr0"] > 0:
        sbc_ratio = fund["sbc_yr0"] / fund["revenue_yr0"]
        # yf cashflow stores SBC as positive number
        sbc_ratio = abs(sbc_ratio)

    subs = {
        "roic":        _scale(roic,       _CURVES["roic"]),
        "gross_margin":_scale(gross_marg, _CURVES["gross_margin_lvl"]),
        "sbc_penalty": _scale(sbc_ratio,  _CURVES["sbc_ratio"]),
    }

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {"sbc_ratio": sbc_ratio}


# ---------------------------------------------------------------------------
# Dimension 4 — Valuation (10%)
# ---------------------------------------------------------------------------

def _score_valuation(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["valuation"]
    m    = c.get("metrics") or {}
    fund = c.get("yf_fund") or {}

    # FMP first; fall back to values computed from yfinance enterprise value
    ev_fcf  = _pct(m.get("evToFreeCashFlowTTM")) or _pct(fund.get("ev_fcf"))
    ev_sales= _pct(m.get("evToSalesTTM"))        or _pct(fund.get("ev_sales"))
    peg     = _pct(fund.get("peg_ratio"))

    # EV/FCF: skip if negative (unprofitable on FCF basis — score on EV/Sales only)
    ev_fcf_score  = _scale(ev_fcf,  _CURVES["ev_fcf"])  if (ev_fcf and ev_fcf > 0) else None
    ev_sales_score= _scale(ev_sales,_CURVES["ev_sales"]) if ev_sales is not None else None
    peg_score     = _scale(peg,     _CURVES["peg"])      if (peg and peg > 0) else None

    subs = {"ev_fcf": ev_fcf_score, "peg": peg_score, "ev_sales": ev_sales_score}

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {}


# ---------------------------------------------------------------------------
# Dimension 5 — Operating Leverage (10%)
# ---------------------------------------------------------------------------

def _score_operating_leverage(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["operating_leverage"]
    fund = c.get("yf_fund") or {}
    g    = c.get("growth") or {}

    # Operating margin delta from yfinance annual (most reliable)
    op_delta = None
    rev0 = _pct(fund.get("revenue_yr0"))
    rev1 = _pct(fund.get("revenue_yr1"))
    oi0  = _pct(fund.get("op_income_yr0"))
    oi1  = _pct(fund.get("op_income_yr1"))
    if all(v is not None for v in [rev0, rev1, oi0, oi1]) and rev0 > 0 and rev1 > 0:
        op_margin_yr0 = oi0 / rev0
        op_margin_yr1 = oi1 / rev1
        op_delta = op_margin_yr0 - op_margin_yr1  # positive = expanding

    # Gross margin delta from yfinance annual
    gm_delta = None
    gp0 = _pct(fund.get("gross_profit_yr0"))
    gp1 = _pct(fund.get("gross_profit_yr1"))
    if all(v is not None for v in [gp0, gp1, rev0, rev1]) and rev0 > 0 and rev1 > 0:
        gm_yr0 = gp0 / rev0
        gm_yr1 = gp1 / rev1
        gm_delta = gm_yr0 - gm_yr1

    subs = {
        "op_margin_delta":    _scale(op_delta, _CURVES["op_margin_delta"]),
        "gross_margin_delta": _scale(gm_delta, _CURVES["gm_delta"]),
    }

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {"op_delta": op_delta, "gm_delta": gm_delta}


# ---------------------------------------------------------------------------
# Dimension 6 — Ownership Signals (10%)
# ---------------------------------------------------------------------------

def _score_ownership(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["ownership_signals"]
    fund = c.get("yf_fund") or {}
    ins  = c.get("yf_insiders") or {}

    insider_pct    = _pct(fund.get("insider_pct"))
    inst_pct       = _pct(fund.get("institutional_pct"))
    insider_net    = ins.get("net")  # int: positive = net buying

    # Institutional: reward low (<40%) ownership — "smart money building" territory
    # Without two time points we use static level as a proxy
    inst_score = _scale(inst_pct, _CURVES["inst_momentum"]) if inst_pct is not None else None

    subs = {
        "insider_ownership":      _scale(insider_pct, _CURVES["insider_ownership"]),
        "insider_activity":       _scale(insider_net,  _CURVES["insider_activity"]),
        "institutional_momentum": inst_score,
    }

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {}


# ---------------------------------------------------------------------------
# Dimension 7 — Sentiment & Estimate Momentum (10%)
# ---------------------------------------------------------------------------

def _score_sentiment_momentum(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["sentiment_momentum"]
    sent = c.get("sentiment") or {}
    earn = c.get("yf_earnings") or {}
    mom  = c.get("yf_momentum") or {}

    sentiment_avg   = _pct(sent.get("avg_score"))
    avg_surprise    = _pct(earn.get("avg_surprise"))
    delta_bullish   = mom.get("delta_bullish")  # int or None

    subs = {
        "news_sentiment":     _scale(sentiment_avg, _CURVES["news_sentiment"]),
        "estimate_revisions": _scale(delta_bullish, _CURVES["estimate_revisions"]),
        "earnings_surprise":  _scale(avg_surprise,  _CURVES["earnings_surprise"]),
    }

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {}


# ---------------------------------------------------------------------------
# Dimension 8 — Entry Timing & Technicals (10%)
# ---------------------------------------------------------------------------

def _score_entry_timing(c: dict):
    sw   = config.DIMENSION_SUB_WEIGHTS["entry_timing"]
    tech = c.get("technicals") or {}
    fund = c.get("yf_fund") or {}

    price_vs_ma  = _pct(tech.get("price_vs_ma200"))
    rsi          = _pct(tech.get("rsi"))
    pos_52w      = _pct(tech.get("52w_position"))
    short_pct    = _pct(fund.get("short_pct_float"))

    # Hard skip: RSI > overbought threshold → timing score zeroed
    rsi_score = None
    if rsi is not None:
        if rsi > config.TECHNICALS["rsi_overbought"]:
            rsi_score = 0.0
        else:
            rsi_score = _scale(rsi, _CURVES["rsi"])

    subs = {
        "price_vs_ma200": _scale(price_vs_ma, _CURVES["price_vs_ma200"]),
        "rsi":            rsi_score,
        "short_interest": _scale(short_pct,   _CURVES["short_interest"]),
        "52w_position":   _scale(pos_52w,     _CURVES["52w_position"]),
    }

    score = _wavg([(subs[k], sw[k]) for k in sw])
    return score, subs, {}


# ---------------------------------------------------------------------------
# Quality flags
# ---------------------------------------------------------------------------

def _compute_flags(c: dict, extras: dict):
    """Compute qualitative badges. These appear on the report card but
    do not directly modify the numerical score."""
    flags = []
    fund  = c.get("yf_fund") or {}
    ins   = c.get("yf_insiders") or {}
    mom   = c.get("yf_momentum") or {}
    g     = c.get("growth") or {}
    prof  = c.get("profile") or {}

    # ── Rule of 40 ──────────────────────────────────────────────────────────
    r40 = extras.get("rule_of_40_val")
    if r40 is not None:
        if r40 >= config.FLAGS["rule_of_40_exceptional"]:
            flags.append("Rule of 40 ★ Exceptional")
        elif r40 >= config.FLAGS["rule_of_40"]:
            flags.append("Rule of 40 ✓")

    # ── Founder-led ─────────────────────────────────────────────────────────
    ceo  = (prof.get("ceo") or "").strip().lower()
    desc = (prof.get("description") or "").lower()
    if ceo and ("founded by" in desc or "co-founded" in desc):
        # Check if CEO name appears near "founded" in description
        ceo_last = ceo.split()[-1] if ceo.split() else ""
        if ceo_last and ceo_last in desc:
            flags.append("Founder-led")

    # ── Insider buying ───────────────────────────────────────────────────────
    if ins.get("flag_buying"):
        flags.append("Insider buying")

    # ── Smart money building ────────────────────────────────────────────────
    inst_pct = _pct(fund.get("institutional_pct"))
    if inst_pct is not None and inst_pct < config.FLAGS["institutional_low"]:
        if mom.get("delta_bullish") is not None and mom["delta_bullish"] > 0:
            flags.append("Smart money building")

    # ── High short interest ─────────────────────────────────────────────────
    short_pct = _pct(fund.get("short_pct_float"))
    if short_pct is not None and short_pct > config.FLAGS["short_interest_high"]:
        flags.append("High short interest")

    # ── SBC concern ────────────────────────────────────────────────────────
    sbc = extras.get("sbc_ratio")
    if sbc is not None and sbc > config.FLAGS["sbc_concern"]:
        flags.append("SBC concern")

    # ── Margin expanding ────────────────────────────────────────────────────
    op_delta = extras.get("op_delta")
    if op_delta is not None and op_delta > config.FLAGS["op_margin_expansion"]:
        flags.append("Margin expanding")

    # ── Earnings quality risk ───────────────────────────────────────────────
    ocf_ratio = extras.get("ocf_ratio")
    if ocf_ratio is not None and 0 < ocf_ratio < config.FLAGS["earnings_quality_risk"]:
        flags.append("Earnings quality risk")

    # ── Consistent earnings beater ──────────────────────────────────────────
    earn = c.get("yf_earnings") or {}
    if earn.get("consistent_beat"):
        flags.append("Consistent earnings beater")

    # ── Recent analyst upgrade ──────────────────────────────────────────────
    if mom.get("has_recent_upgrade"):
        flags.append("Recent upgrade")

    return flags


# ---------------------------------------------------------------------------
# Plain-English rationale (2–3 sentences)
# ---------------------------------------------------------------------------

def _build_rationale(c: dict, dim_scores: dict, flags: list[str], total: float):
    prof  = c.get("profile") or {}
    fund  = c.get("yf_fund") or {}
    g     = c.get("growth") or {}

    name   = prof.get("companyName") or fund.get("company_name") or c.get("ticker", "")
    sector = prof.get("sector") or fund.get("sector") or "Unknown sector"

    # ── Sentence 1: growth story ────────────────────────────────────────────
    rev_g = _pct(g.get("revenueGrowth"))
    rev_str = f"{rev_g:.0%} revenue growth" if rev_g is not None else "solid revenue growth"

    gq = dim_scores.get("growth_quality") or 0
    if gq >= 70:
        s1 = f"{name} ({sector}) is showing exceptional fundamentals with {rev_str}."
    elif gq >= 50:
        s1 = f"{name} ({sector}) is posting {rev_str} with improving fundamentals."
    else:
        s1 = f"{name} ({sector}) shows modest growth at {rev_str}."

    # ── Sentence 2: key opportunity signal ─────────────────────────────────
    highlights = []
    if "Rule of 40 ★ Exceptional" in flags or "Rule of 40 ✓" in flags:
        highlights.append("passes the Rule of 40")
    if "Margin expanding" in flags:
        highlights.append("operating margins are expanding")
    if "Insider buying" in flags:
        highlights.append("insiders are buying on the open market")
    if "Consistent earnings beater" in flags:
        highlights.append("has beaten EPS estimates 4 quarters in a row")
    if "Smart money building" in flags:
        highlights.append("institutional ownership is low and building")

    timing_score = dim_scores.get("entry_timing") or 0
    tech = c.get("technicals") or {}
    ma_pct = _pct(tech.get("price_vs_ma200"))
    if ma_pct is not None and ma_pct < -0.10:
        highlights.append(f"trading {abs(ma_pct):.0%} below its 200-day moving average")

    if highlights:
        s2 = "Key signals: " + "; ".join(highlights[:3]) + "."
    else:
        val_score = dim_scores.get("valuation") or 0
        if val_score >= 60:
            s2 = "Valuation looks reasonable relative to growth."
        else:
            s2 = "Valuation is the primary constraint on the score."

    # ── Sentence 3: main risk ───────────────────────────────────────────────
    risks = []
    if "High short interest" in flags:
        risks.append("high short interest signals elevated market skepticism")
    if "SBC concern" in flags:
        risks.append("stock-based compensation is diluting shareholders")
    if "Earnings quality risk" in flags:
        risks.append("reported earnings significantly exceed operating cash flow")
    if ma_pct is not None and ma_pct > 0.20:
        risks.append("price is extended above the 200-day moving average")
    bq = dim_scores.get("business_quality") or 0
    if bq < 40:
        risks.append("business quality metrics (ROIC / margins) need monitoring")

    if risks:
        s3 = f"Main risk: {risks[0].capitalize()}."
    else:
        s3 = "No major structural risks flagged at this time."

    return f"{s1} {s2} {s3}"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_rating(score: float):
    thresholds = config.RATINGS
    if score >= thresholds["strong_buy"]:
        return "Strong Buy"
    elif score >= thresholds["watch"]:
        return "Watch"
    elif score >= thresholds["monitor"]:
        return "Monitor"
    else:
        return "Skip"


def score_stock(c: dict, weights: dict = None):
    """Score a single enriched candidate across 8 dimensions.

    Args:
        c       : enriched candidate dict from fetcher.fetch_candidates()
        weights : dimension weights dict (defaults to config.WEIGHTS)

    Returns:
        Full result dict including total_score, rating, dimensions,
        flags, key_metrics, and rationale.
    """
    if weights is None:
        weights = config.WEIGHTS

    # Run all 8 dimensions
    gq_score,   gq_subs,  gq_extra  = _score_growth_quality(c)
    fcf_score,  fcf_subs, fcf_extra = _score_free_cash_flow(c)
    bq_score,   bq_subs,  bq_extra  = _score_business_quality(c)
    val_score,  val_subs, val_extra = _score_valuation(c)
    ol_score,   ol_subs,  ol_extra  = _score_operating_leverage(c)
    own_score,  own_subs, own_extra = _score_ownership(c)
    sent_score, sent_subs,sent_extra= _score_sentiment_momentum(c)
    tim_score,  tim_subs, tim_extra = _score_entry_timing(c)

    dim_scores = {
        "growth_quality":     gq_score,
        "free_cash_flow":     fcf_score,
        "business_quality":   bq_score,
        "valuation":          val_score,
        "operating_leverage": ol_score,
        "ownership_signals":  own_score,
        "sentiment_momentum": sent_score,
        "entry_timing":       tim_score,
    }

    # Weighted total (re-weights if any dimension has no data)
    total = _wavg([(dim_scores[d], weights[d]) for d in weights])
    total = round(total, 1) if total is not None else 0.0

    # Extras dict for flags / rationale
    all_extras = {**gq_extra, **fcf_extra, **bq_extra, **ol_extra}

    flags = _compute_flags(c, all_extras)

    # ── Key metrics snapshot for HTML report ─────────────────────────────
    prof   = c.get("profile") or {}
    g      = c.get("growth") or {}
    m      = c.get("metrics") or {}
    fund   = c.get("yf_fund") or {}
    tech   = c.get("technicals") or {}

    rev_g  = _pct(g.get("revenueGrowth"))
    eps_g  = _pct(g.get("epsgrowth"))
    gross_m= _pct(fund.get("gross_margin"))
    fcf_ttm= _pct(fund.get("fcf_ttm"))
    rev_ttm= _pct(fund.get("revenue_ttm"))
    fcf_m  = (fcf_ttm / rev_ttm) if (fcf_ttm and rev_ttm and rev_ttm > 0) else None
    roic   = _pct(m.get("returnOnInvestedCapitalTTM")) or _pct(fund.get("roic"))
    ev_fcf = _pct(m.get("evToFreeCashFlowTTM")) or _pct(fund.get("ev_fcf"))
    ev_sal = _pct(m.get("evToSalesTTM"))        or _pct(fund.get("ev_sales"))

    return {
        "ticker":       c["ticker"],
        "name":         prof.get("companyName") or fund.get("company_name") or c["ticker"],
        "sector":       prof.get("sector") or fund.get("sector") or "",
        "country":      prof.get("country") or c.get("market", ""),
        "market_cap":   prof.get("marketCap") or fund.get("market_cap"),
        "analyst_count":c.get("analyst_count"),
        "total_score":  total,
        "rating":       get_rating(total),
        "dimensions": {
            "growth_quality":     {"score": gq_score,   "subs": gq_subs,   "weight": weights["growth_quality"]},
            "free_cash_flow":     {"score": fcf_score,  "subs": fcf_subs,  "weight": weights["free_cash_flow"]},
            "business_quality":   {"score": bq_score,   "subs": bq_subs,   "weight": weights["business_quality"]},
            "valuation":          {"score": val_score,  "subs": val_subs,  "weight": weights["valuation"]},
            "operating_leverage": {"score": ol_score,   "subs": ol_subs,   "weight": weights["operating_leverage"]},
            "ownership_signals":  {"score": own_score,  "subs": own_subs,  "weight": weights["ownership_signals"]},
            "sentiment_momentum": {"score": sent_score, "subs": sent_subs, "weight": weights["sentiment_momentum"]},
            "entry_timing":       {"score": tim_score,  "subs": tim_subs,  "weight": weights["entry_timing"]},
        },
        "flags": flags,
        "key_metrics": {
            "revenue_growth":  rev_g,
            "eps_growth":      eps_g,
            "gross_margin":    gross_m,
            "fcf_margin":      fcf_m,
            "roic":            roic,
            "ev_fcf":          ev_fcf,
            "ev_sales":        ev_sal,
            "price_vs_ma200":  tech.get("price_vs_ma200"),
            "rsi":             tech.get("rsi"),
            "short_pct_float": fund.get("short_pct_float"),
            "price":           tech.get("price"),
        },
        "rationale": _build_rationale(c, dim_scores, flags, total),
    }
