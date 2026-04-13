import os
from dotenv import load_dotenv

load_dotenv()

# ── API Keys ──────────────────────────────────────────────────────────────────
FMP_KEY = os.getenv("FMP_KEY", "")
AV_KEY  = os.getenv("AV_KEY", "")

# ── Screening Parameters ──────────────────────────────────────────────────────
SCREEN = {
    "market_cap_min":   500_000_000,    # $500M floor
    "market_cap_max":  50_000_000_000,  # $50B ceiling — under-the-radar
    "volume_min":          200_000,
    "countries":        ["US", "CA"],
    "max_stocks":            300,
    "exclude_sp500":         True,
    "analyst_rating_max":      10,      # prefer thinly-followed stocks
}

# ── Dimension Weights (must sum to 1.0) ───────────────────────────────────────
WEIGHTS = {
    "growth_quality":     0.20,   # unchanged — growth story still primary
    "free_cash_flow":     0.12,   # -0.03 — trimmed slightly
    "business_quality":   0.12,   # -0.03 — trimmed slightly
    "valuation":          0.10,   # unchanged
    "operating_leverage": 0.12,   # +0.02 — margin expansion = early-stage signal
    "ownership_signals":  0.10,   # unchanged
    "sentiment_momentum": 0.06,   # -0.04 — reduced; sentiment lags price anyway
    "entry_timing":       0.18,   # +0.08 — price vs MA, RSI, 52w position
}

# ── Sub-weights within each dimension (each block must sum to 1.0) ────────────
DIMENSION_SUB_WEIGHTS = {
    "growth_quality": {
        "revenue_growth":    0.35,
        "eps_growth":        0.25,
        "gross_margin_trend": 0.20,
        "rule_of_40":        0.20,
    },
    "free_cash_flow": {
        "fcf_margin":     0.40,
        "fcf_growth":     0.30,
        "ocf_quality":    0.30,
    },
    "business_quality": {
        "roic":           0.35,
        "gross_margin":   0.35,
        "sbc_penalty":    0.30,
    },
    "valuation": {
        "ev_fcf":         0.40,
        "peg":            0.30,
        "ev_sales":       0.30,
    },
    "operating_leverage": {
        "op_margin_delta":    0.60,
        "gross_margin_delta": 0.40,
    },
    "ownership_signals": {
        "insider_ownership":        0.35,
        "insider_activity":         0.35,
        "institutional_momentum":   0.30,
    },
    "sentiment_momentum": {
        "news_sentiment":     0.35,
        "estimate_revisions": 0.35,
        "earnings_surprise":  0.30,
    },
    "entry_timing": {
        "price_vs_ma200": 0.30,   # -0.05 — still important but balanced
        "rsi":            0.30,   # +0.05 — RSI < 50 = not yet overbought
        "short_interest": 0.10,   # -0.10 — less relevant for early entry
        "52w_position":   0.30,   # +0.10 — near 52w low = hasn't run yet
    },
}

# ── Rating Thresholds ─────────────────────────────────────────────────────────
RATINGS = {
    "strong_buy": 72,   # >= 72
    "watch":      56,   # >= 56
    "monitor":    40,   # >= 40
    # < 40 → excluded
}

# ── Quality Flag Thresholds ───────────────────────────────────────────────────
FLAGS = {
    "rule_of_40":             40,    # rev_growth_pct + fcf_margin_pct > this → flag
    "rule_of_40_exceptional": 60,    # > this → "exceptional" badge
    "sbc_concern":            0.20,  # SBC / revenue > this → warning
    "short_interest_high":    0.15,  # short % of float > this → flag
    "op_margin_expansion":    0.03,  # op margin improved > 300 bps → flag
    "insider_net_buy_min":    1,     # net buy transactions in 90d > this → flag
    "institutional_low":      0.40,  # inst. ownership below this = under-the-radar
    "earnings_quality_risk":  0.70,  # OCF / Net Income < this → warning
}

# ── Sentiment (Alpha Vantage) ─────────────────────────────────────────────────
SENTIMENT = {
    "articles_per_ticker": 15,
    "positive_threshold":  0.15,
    "negative_threshold": -0.15,
}

# ── Technicals ────────────────────────────────────────────────────────────────
TECHNICALS = {
    "rsi_overbought":     75,
    "ma200_premium_max":  0.20,
    "52w_range_prefer":   0.50,
}

# ── Risk Profile Presets ──────────────────────────────────────────────────────
RISK_PROFILES = {
    "growth": {        # default — early entry bias
        "growth_quality": 0.20, "free_cash_flow": 0.12, "business_quality": 0.12,
        "valuation": 0.10, "operating_leverage": 0.12, "ownership_signals": 0.10,
        "sentiment_momentum": 0.06, "entry_timing": 0.18,
    },
    "conservative": {  # --risk conservative
        "growth_quality": 0.15, "free_cash_flow": 0.20, "business_quality": 0.20,
        "valuation": 0.15, "operating_leverage": 0.05, "ownership_signals": 0.10,
        "sentiment_momentum": 0.05, "entry_timing": 0.10,
    },
    "aggressive": {    # --risk aggressive — max growth, still entry-aware
        "growth_quality": 0.30, "free_cash_flow": 0.10, "business_quality": 0.08,
        "valuation": 0.08, "operating_leverage": 0.12, "ownership_signals": 0.08,
        "sentiment_momentum": 0.08, "entry_timing": 0.16,
    },
}

# ── Output ────────────────────────────────────────────────────────────────────
REPORTS_DIR   = "reports"
CONSOLE_TOP_N = 10
