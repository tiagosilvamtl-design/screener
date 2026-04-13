"""fetcher.py — All external data fetching.

Three sources:
  FMP /stable  : profile, key-metrics-ttm, financial-growth, grades-consensus
  yfinance     : technicals, fundamentals, insiders, earnings, recommendations
  Alpha Vantage: news sentiment

Stock discovery uses Wikipedia index lists (no API key, always free):
  US candidates : S&P 400 (mid-cap) + S&P 600 (small-cap)
  CA candidates : S&P/TSX Composite
  Exclusions    : S&P 500

Public API:
  fetch_candidates(sector, max_stocks) → list of enriched dicts for scorer
"""

import time
import logging
from datetime import datetime, timedelta
from typing import Optional

import requests
import yfinance as yf
import pandas as pd
from bs4 import BeautifulSoup

import config

logger = logging.getLogger(__name__)

FMP_BASE = "https://financialmodelingprep.com/stable"
AV_BASE  = "https://www.alphavantage.co/query"

# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _get(url: str, params: dict, retries: int = 2, timeout: int = 15) -> any:
    for attempt in range(retries + 1):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if not r.content:
                return None
            r.raise_for_status()
            return r.json()
        except requests.RequestException as exc:
            if attempt < retries:
                time.sleep(1.5 ** attempt)
            else:
                logger.warning("Request failed %s: %s", url.split("?")[0].split("/")[-1], exc)
    return None


def _fmp(endpoint: str, params: dict) -> any:
    data = _get(f"{FMP_BASE}/{endpoint}", {**params, "apikey": config.FMP_KEY})
    if isinstance(data, dict) and ("Error" in str(data) or "message" in str(data)):
        logger.debug("FMP error on %s: %s", endpoint, data)
        return None
    return data


def _av(params: dict) -> Optional[dict]:
    data = _get(AV_BASE, {**params, "apikey": config.AV_KEY})
    if data and ("Note" in data or "Information" in data):
        logger.warning("Alpha Vantage rate limit hit")
        return None
    return data


# ---------------------------------------------------------------------------
# Wikipedia index lists
# ---------------------------------------------------------------------------

_WIKI_CACHE: dict[str, list] = {}

def _wiki_tickers(url: str, table_index: int, symbol_col: int) -> list[str]:
    if url in _WIKI_CACHE:
        return _WIKI_CACHE[url]
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        soup  = BeautifulSoup(r.text, "html.parser")
        tables = soup.find_all("table", {"class": "wikitable"})
        if len(tables) <= table_index:
            return []
        rows = tables[table_index].find_all("tr")[1:]
        tickers = []
        for row in rows:
            cells = row.find_all(["td", "th"])
            if cells and len(cells) > symbol_col:
                t = cells[symbol_col].get_text(strip=True).replace(".", "-")
                if t:
                    tickers.append(t)
        _WIKI_CACHE[url] = tickers
        return tickers
    except Exception as exc:
        logger.warning("Wikipedia fetch failed (%s): %s", url, exc)
        return []


def _get_sp500_tickers() -> set[str]:
    tickers = _wiki_tickers(
        "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
        table_index=0, symbol_col=0,
    )
    return {t.upper() for t in tickers}


def _get_candidate_tickers(max_stocks: int) -> list[tuple[str, str]]:
    sp400 = _wiki_tickers("https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
                           table_index=0, symbol_col=0)
    sp600 = _wiki_tickers("https://en.wikipedia.org/wiki/List_of_S%26P_600_companies",
                           table_index=0, symbol_col=0)
    tsx   = _wiki_tickers("https://en.wikipedia.org/wiki/S%26P/TSX_Composite_Index",
                           table_index=2, symbol_col=0)

    seen: set[str] = set()
    us_candidates: list[tuple[str, str]] = []
    ca_candidates: list[tuple[str, str]] = []

    for t in sp400 + sp600:
        t = t.upper()
        if t not in seen:
            seen.add(t)
            us_candidates.append((t, "US"))

    for t in tsx:
        t_to = t.upper() + ".TO"
        if t_to not in seen:
            seen.add(t_to)
            ca_candidates.append((t_to, "CA"))

    # Interleave so the cap doesn't starve one market
    combined: list[tuple[str, str]] = []
    for pair in zip(us_candidates, ca_candidates):
        combined.extend(pair)
    longer = us_candidates if len(us_candidates) > len(ca_candidates) else ca_candidates
    combined.extend(longer[len(min(us_candidates, ca_candidates, key=len)):])

    return combined[:max_stocks]


# ---------------------------------------------------------------------------
# FMP endpoints
# ---------------------------------------------------------------------------

def _fetch_profile(ticker: str) -> dict:
    sym  = ticker.replace(".TO", "")
    data = _fmp("profile", {"symbol": sym})
    return data[0] if data and isinstance(data, list) and data else {}


def _fetch_key_metrics(ticker: str) -> dict:
    sym  = ticker.replace(".TO", "")
    data = _fmp("key-metrics-ttm", {"symbol": sym})
    return data[0] if data and isinstance(data, list) and data else {}


def _fetch_growth(ticker: str) -> dict:
    sym  = ticker.replace(".TO", "")
    data = _fmp("financial-growth", {"symbol": sym, "limit": 2})
    return data[0] if data and isinstance(data, list) and data else {}


def _fetch_grades(ticker: str) -> dict:
    sym  = ticker.replace(".TO", "")
    data = _fmp("grades-consensus", {"symbol": sym})
    if data and isinstance(data, list) and data:
        return data[0]
    elif isinstance(data, dict):
        return data
    return {}


# ---------------------------------------------------------------------------
# yfinance: technicals (price-based, uses fast_info + history)
# ---------------------------------------------------------------------------

def _fetch_technicals(ticker: str) -> dict:
    result = {
        "price": None, "ma200": None, "price_vs_ma200": None,
        "52w_low": None, "52w_high": None, "52w_position": None,
        "rel_volume": None, "rsi": None,
    }
    try:
        tkr  = yf.Ticker(ticker)
        info = tkr.fast_info

        price    = getattr(info, "last_price", None)
        ma200    = getattr(info, "two_hundred_day_average", None)
        low_52w  = getattr(info, "fifty_two_week_low", None)
        high_52w = getattr(info, "fifty_two_week_high", None)

        result.update({"price": price, "ma200": ma200, "52w_low": low_52w, "52w_high": high_52w})

        if price and ma200 and ma200 > 0:
            result["price_vs_ma200"] = round((price / ma200) - 1, 4)

        if price and low_52w and high_52w and (high_52w - low_52w) > 0:
            result["52w_position"] = round((price - low_52w) / (high_52w - low_52w), 4)

        hist = tkr.history(period="3mo", auto_adjust=True)
        if not hist.empty and len(hist) >= 5:
            avg_vol = hist["Volume"].iloc[:-1].mean()
            if avg_vol > 0:
                result["rel_volume"] = round(hist["Volume"].iloc[-1] / avg_vol, 2)
            closes = hist["Close"]
            if len(closes) >= 15:
                delta = closes.diff().dropna()
                gain  = delta.clip(lower=0).rolling(14).mean()
                loss  = (-delta.clip(upper=0)).rolling(14).mean()
                rs    = gain / loss.replace(0, float("nan"))
                rsi_s = 100 - (100 / (1 + rs))
                if not rsi_s.empty and pd.notna(rsi_s.iloc[-1]):
                    result["rsi"] = round(float(rsi_s.iloc[-1]), 1)
    except Exception as exc:
        logger.debug("yfinance technicals failed for %s: %s", ticker, exc)

    return result


# ---------------------------------------------------------------------------
# yfinance: fundamentals (uses full info dict + financials + cashflow)
# ---------------------------------------------------------------------------

def _fetch_yf_fundamentals(ticker: str) -> dict:
    """Margins, short interest, insider/institutional %, PEG, and 2-year
    annual income + cashflow for operating leverage calculation."""
    result = {
        # From info dict
        "market_cap":          None,   # for filter fallback when FMP profile fails
        "sector":              None,   # for sector filter fallback
        "company_name":        None,   # display name fallback
        "revenue_growth_yf":   None,   # TTM YoY revenue growth (yfinance)
        "earnings_growth_yf":  None,   # TTM YoY earnings growth (yfinance)
        "roic":                None,   # Net Income / Invested Capital (computed)
        "gross_margin":        None,
        "operating_margin":    None,
        "fcf_ttm":             None,   # TTM free cash flow ($)
        "revenue_ttm":         None,   # TTM revenue ($)
        "ocf_ttm":             None,   # TTM operating cash flow ($)
        "net_income_ttm":      None,
        "short_pct_float":     None,
        "insider_pct":         None,
        "institutional_pct":   None,
        "peg_ratio":           None,
        "forward_pe":          None,
        "enterprise_value":    None,   # for EV/FCF and EV/Sales fallback
        "ev_fcf":              None,   # enterprise_value / fcf_ttm
        "ev_sales":            None,   # enterprise_value / revenue_ttm
        # From annual financials (yr0 = most recent, yr1 = prior year)
        "revenue_yr0":         None,
        "revenue_yr1":         None,
        "gross_profit_yr0":    None,
        "gross_profit_yr1":    None,
        "op_income_yr0":       None,
        "op_income_yr1":       None,
        "net_income_yr0":      None,
        "net_income_yr1":      None,  # for EPS growth proxy
        # From annual cashflow
        "fcf_yr0":             None,
        "fcf_yr1":             None,
        "ocf_yr0":             None,
        "sbc_yr0":             None,   # stock-based compensation
    }
    try:
        tkr  = yf.Ticker(ticker)
        info = tkr.info

        result["market_cap"]        = info.get("marketCap")
        result["sector"]            = info.get("sector")
        result["company_name"]      = info.get("longName") or info.get("shortName")
        result["gross_margin"]      = info.get("grossMargins")
        result["operating_margin"]  = info.get("operatingMargins")
        result["fcf_ttm"]           = info.get("freeCashflow")
        result["revenue_ttm"]       = info.get("totalRevenue")
        result["ocf_ttm"]           = info.get("operatingCashflow")
        result["net_income_ttm"]    = info.get("netIncomeToCommon")
        result["short_pct_float"]   = info.get("shortPercentOfFloat")
        result["insider_pct"]       = info.get("heldPercentInsiders")
        result["institutional_pct"] = info.get("heldPercentInstitutions")
        result["peg_ratio"]         = info.get("pegRatio")
        result["forward_pe"]        = info.get("forwardPE")
        result["enterprise_value"]  = info.get("enterpriseValue")
        # TTM growth rates — yfinance computes these as YoY vs prior-year TTM
        result["revenue_growth_yf"] = info.get("revenueGrowth")
        result["earnings_growth_yf"]= info.get("earningsGrowth")

        # Compute EV/FCF and EV/Sales from yfinance as FMP fallback
        ev  = result["enterprise_value"]
        fcf = result["fcf_ttm"]
        rev = result["revenue_ttm"]
        if ev and fcf and fcf > 0:
            result["ev_fcf"]   = round(ev / fcf, 2)
        if ev and rev and rev > 0:
            result["ev_sales"] = round(ev / rev, 2)

        # Annual income statement (last 2 fiscal years)
        fin = tkr.financials
        if fin is not None and not fin.empty and len(fin.columns) >= 2:
            def _get_row(df, *names):
                for name in names:
                    if name in df.index:
                        return df.loc[name]
                return None

            rev  = _get_row(fin, "Total Revenue")
            gp   = _get_row(fin, "Gross Profit")
            oi   = _get_row(fin, "Operating Income", "EBIT")
            ni   = _get_row(fin, "Net Income")

            cols = list(fin.columns)  # sorted newest → oldest
            def _val(series, col_idx):
                if series is None or len(series) <= col_idx:
                    return None
                v = series.iloc[col_idx]
                return float(v) if pd.notna(v) else None

            result["revenue_yr0"]      = _val(rev, 0)
            result["revenue_yr1"]      = _val(rev, 1)
            result["gross_profit_yr0"] = _val(gp, 0)
            result["gross_profit_yr1"] = _val(gp, 1)
            result["op_income_yr0"]    = _val(oi, 0)
            result["op_income_yr1"]    = _val(oi, 1)
            result["net_income_yr0"]   = _val(ni, 0)
            result["net_income_yr1"]   = _val(ni, 1)

        # Annual cash flow (last 2 fiscal years)
        cf = tkr.cashflow
        if cf is not None and not cf.empty:
            def _get_cf(df, *names):
                for name in names:
                    if name in df.index:
                        return df.loc[name]
                return None

            fcf_row = _get_cf(cf, "Free Cash Flow")
            ocf_row = _get_cf(cf, "Operating Cash Flow")
            sbc_row = _get_cf(cf, "Stock Based Compensation")

            def _cfval(series, col_idx):
                if series is None or len(series) <= col_idx:
                    return None
                v = series.iloc[col_idx]
                return float(v) if pd.notna(v) else None

            result["fcf_yr0"] = _cfval(fcf_row, 0)
            result["fcf_yr1"] = _cfval(fcf_row, 1)
            result["ocf_yr0"] = _cfval(ocf_row, 0)
            result["sbc_yr0"] = _cfval(sbc_row, 0)

        # ROIC = Net Income / Invested Capital
        # Invested Capital = Total Equity + Total Debt - Cash
        try:
            bs = tkr.balance_sheet
            if bs is not None and not bs.empty:
                def _bs_row(df, *names):
                    for name in names:
                        if name in df.index:
                            v = df.loc[name].iloc[0]
                            return float(v) if pd.notna(v) else None
                    return None

                equity = _bs_row(bs, "Stockholders Equity", "Common Stock Equity",
                                 "Total Stockholder Equity")
                debt   = _bs_row(bs, "Total Debt", "Long Term Debt") or 0.0
                cash   = _bs_row(bs, "Cash And Cash Equivalents",
                                 "Cash Cash Equivalents And Short Term Investments") or 0.0
                ni     = result.get("net_income_ttm")

                if equity and ni and (equity + debt - cash) > 0:
                    result["roic"] = ni / (equity + debt - cash)
        except Exception:
            pass

    except Exception as exc:
        logger.debug("yfinance fundamentals failed for %s: %s", ticker, exc)

    return result


# ---------------------------------------------------------------------------
# yfinance: insider activity (last 90 days)
# ---------------------------------------------------------------------------

def _fetch_insider_activity(ticker: str) -> dict:
    """Net insider buy/sell signal from Form 4 data (last 90 days).

    Ignores stock awards/grants — only counts open-market purchases and sales.
    Returns:
        buy_count    : int
        sell_count   : int
        net          : int  (buys - sells; positive = net buying)
        flag_buying  : bool
    """
    result = {"buy_count": 0, "sell_count": 0, "net": 0, "flag_buying": False}
    try:
        tkr = yf.Ticker(ticker)
        ins = tkr.insider_transactions
        if ins is None or ins.empty:
            return result

        cutoff = datetime.now() - timedelta(days=90)

        # 'Start Date' is the transaction date column
        date_col = "Start Date"
        if date_col not in ins.columns:
            return result

        ins = ins.copy()
        ins[date_col] = pd.to_datetime(ins[date_col], errors="coerce")
        recent = ins[ins[date_col] >= cutoff]

        for _, row in recent.iterrows():
            tx = str(row.get("Transaction", "")).lower()
            if "purchase" in tx or "buy" in tx:
                result["buy_count"] += 1
            elif "sale" in tx or "sell" in tx:
                result["sell_count"] += 1
            # stock awards, option exercises → ignored

        result["net"] = result["buy_count"] - result["sell_count"]
        result["flag_buying"] = result["net"] >= config.FLAGS["insider_net_buy_min"]

    except Exception as exc:
        logger.debug("yfinance insider activity failed for %s: %s", ticker, exc)

    return result


# ---------------------------------------------------------------------------
# yfinance: earnings surprise history (last 4 quarters)
# ---------------------------------------------------------------------------

def _fetch_earnings_surprises(ticker: str) -> dict:
    """Average earnings surprise % over the last 4 reported quarters.

    Returns:
        avg_surprise : float | None  (e.g. 0.15 = beat by 15% on average)
        quarters     : list of float
        consistent_beat : bool  (all 4Q positive surprise)
    """
    result = {"avg_surprise": None, "quarters": [], "consistent_beat": False}
    try:
        tkr = yf.Ticker(ticker)
        eh  = tkr.earnings_history
        if eh is None or eh.empty:
            return result

        col = "surprisePercent"
        if col not in eh.columns:
            return result

        surprises = eh[col].dropna().tail(4).tolist()
        if not surprises:
            return result

        result["quarters"]        = [round(s, 4) for s in surprises]
        result["avg_surprise"]    = round(sum(surprises) / len(surprises), 4)
        result["consistent_beat"] = all(s > 0 for s in surprises)

    except Exception as exc:
        logger.debug("yfinance earnings surprises failed for %s: %s", ticker, exc)

    return result


# ---------------------------------------------------------------------------
# yfinance: analyst recommendation trend (estimate momentum)
# ---------------------------------------------------------------------------

def _fetch_estimate_momentum(ticker: str) -> dict:
    """Compare current analyst consensus (0m) to 3-months-ago (-3m).

    Bullish count = strongBuy + buy. An increase signals improving coverage.
    Returns:
        current_bullish  : int
        prev_bullish     : int
        delta_bullish    : int  (positive = improving)
        has_recent_upgrade : bool  (any upgrade in upgrades_downgrades)
    """
    result = {
        "current_bullish": None, "prev_bullish": None,
        "delta_bullish": None, "has_recent_upgrade": False,
    }
    try:
        tkr = yf.Ticker(ticker)
        rec = tkr.recommendations
        if rec is not None and not rec.empty:
            # Rows: period 0m (current), -1m, -2m, -3m
            def _bullish(period_str):
                row = rec[rec["period"] == period_str]
                if row.empty:
                    return None
                return int(row["strongBuy"].iloc[0]) + int(row["buy"].iloc[0])

            curr = _bullish("0m")
            prev = _bullish("-3m")
            result["current_bullish"] = curr
            result["prev_bullish"]    = prev
            if curr is not None and prev is not None:
                result["delta_bullish"] = curr - prev

        # Check for recent upgrades (last 30 days)
        ud = tkr.upgrades_downgrades
        if ud is not None and not ud.empty:
            cutoff = datetime.now() - timedelta(days=30)
            ud.index = pd.to_datetime(ud.index, utc=True).tz_localize(None)
            recent = ud[ud.index >= cutoff]
            upgrades = recent[recent["Action"].str.lower().isin(["up", "upgrade"])]
            result["has_recent_upgrade"] = not upgrades.empty

    except Exception as exc:
        logger.debug("yfinance estimate momentum failed for %s: %s", ticker, exc)

    return result


# ---------------------------------------------------------------------------
# Alpha Vantage: news sentiment
# ---------------------------------------------------------------------------

def _fetch_sentiment(ticker: str) -> dict:
    av_ticker = ticker.replace(".TO", "").replace(".V", "")
    n = config.SENTIMENT["articles_per_ticker"]
    data = _av({"function": "NEWS_SENTIMENT", "tickers": av_ticker,
                "limit": n, "sort": "LATEST"})

    if not data or "feed" not in data:
        return {"avg_score": 0.0, "article_count": 0, "direction": "neutral"}

    scores = []
    for article in data["feed"]:
        for ts in article.get("ticker_sentiment", []):
            if ts.get("ticker", "").upper() == av_ticker.upper():
                try:
                    scores.append(float(ts["ticker_sentiment_score"]))
                except (ValueError, KeyError):
                    pass

    if not scores:
        return {"avg_score": 0.0, "article_count": 0, "direction": "neutral"}

    avg = sum(scores) / len(scores)
    pos_t = config.SENTIMENT["positive_threshold"]
    neg_t = config.SENTIMENT["negative_threshold"]
    direction = "positive" if avg >= pos_t else ("negative" if avg <= neg_t else "neutral")
    return {"avg_score": round(avg, 4), "article_count": len(scores), "direction": direction}


# ---------------------------------------------------------------------------
# Filter helper
# ---------------------------------------------------------------------------

def _passes_filters(c: dict, sector_filter: Optional[str]) -> bool:
    """Return True if candidate passes market-cap and sector filters.

    FMP profile is checked first; yfinance fundamentals used as fallback.
    A candidate with no market-cap data from either source is dropped.
    """
    fund = c.get("yf_fund") or {}
    prof = c.get("profile") or {}

    # Market cap — FMP → yfinance
    mkt_cap = prof.get("marketCap") or fund.get("market_cap") or 0
    if mkt_cap < config.SCREEN["market_cap_min"]:
        return False

    # Sector filter (case-insensitive substring match)
    if sector_filter:
        fmp_sector = (prof.get("sector") or "").lower()
        yf_sector  = (fund.get("sector") or "").lower()
        term = sector_filter.lower()
        if term not in fmp_sector and term not in yf_sector:
            return False

    return True


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def fetch_candidates(
    sector: Optional[str] = None,
    max_stocks: int = None,
    skip_tickers: set = None,
) -> list[dict]:
    """Discover and enrich all candidates. Returns list of dicts for scorer.

    Args:
        skip_tickers: set of ticker strings to exclude (already cached).
    """
    if max_stocks is None:
        max_stocks = config.SCREEN["max_stocks"]

    logger.info("Building ticker universe …")
    all_candidates = _get_candidate_tickers(max_stocks if not skip_tickers else 9999)

    sp500 = _get_sp500_tickers() if config.SCREEN["exclude_sp500"] else set()
    logger.info("S&P 500 exclusion list: %d tickers", len(sp500))

    filtered = [(t, mkt) for t, mkt in all_candidates
                if t.replace(".TO", "") not in sp500]

    if skip_tickers:
        before = len(filtered)
        filtered = [(t, mkt) for t, mkt in filtered if t not in skip_tickers]
        logger.info("Skipping %d already-cached tickers → %d remaining",
                    before - len(filtered), len(filtered))
        filtered = filtered[:max_stocks]
    logger.info("%d candidates after S&P 500 exclusion", len(filtered))

    enriched = []
    total = len(filtered)

    for i, (ticker, market) in enumerate(filtered):
        logger.debug("[%d/%d] %s", i + 1, total, ticker)

        # ── FMP fundamentals (best-effort — 402/429 expected on free tier) ─
        profile = _fetch_profile(ticker) or {}
        metrics = _fetch_key_metrics(ticker)
        growth  = _fetch_growth(ticker)
        grades  = _fetch_grades(ticker)

        analyst_count = sum(
            grades.get(k, 0) or 0
            for k in ("strongBuy", "buy", "hold", "sell", "strongSell")
        ) if grades else None

        enriched.append({
            "ticker":         ticker,
            "market":         market,
            "profile":        profile,
            "metrics":        metrics,
            "growth":         growth,
            "grades":         grades,
            "analyst_count":  analyst_count,
            # filled below
            "yf_fund":        None,
            "yf_insiders":    None,
            "yf_earnings":    None,
            "yf_momentum":    None,
            "technicals":     None,
            "sentiment":      None,
        })
        time.sleep(0.15)

    logger.info("FMP done: %d candidates pre-filter", len(enriched))

    # ── yfinance: technicals + fundamentals ───────────────────────────────
    logger.info("Fetching yfinance data …")
    for c in enriched:
        t = c["ticker"]
        c["technicals"]  = _fetch_technicals(t)
        c["yf_fund"]     = _fetch_yf_fundamentals(t)
        c["yf_insiders"] = _fetch_insider_activity(t)
        c["yf_earnings"] = _fetch_earnings_surprises(t)
        c["yf_momentum"] = _fetch_estimate_momentum(t)
        time.sleep(0.2)

    # ── Apply sector + market-cap filters (FMP first, yfinance fallback) ──
    def _profile_val(c, fmp_key, yf_key):
        return (c["profile"] or {}).get(fmp_key) or (c["yf_fund"] or {}).get(yf_key)

    pre_filter = len(enriched)
    enriched = [
        c for c in enriched
        if _passes_filters(c, sector)
    ]
    logger.info("After filters: %d / %d candidates kept", len(enriched), pre_filter)

    # ── Alpha Vantage: sentiment (25 calls/day max) ───────────────────────
    # Sort by rough growth quality first so AV budget goes to best candidates
    def _rough_score(c):
        g = c.get("growth") or {}
        return (g.get("revenueGrowth") or 0) + (g.get("epsgrowth") or 0)

    enriched.sort(key=_rough_score, reverse=True)

    logger.info("Fetching Alpha Vantage sentiment (max 25 calls) …")
    av_calls = 0
    for c in enriched:
        if av_calls >= 25:
            logger.info("AV limit reached (%d calls). Remaining → neutral.", av_calls)
            break
        c["sentiment"] = _fetch_sentiment(c["ticker"])
        av_calls += 1
        time.sleep(12)

    logger.info("Enrichment complete — %d candidates ready for scoring.", len(enriched))
    return enriched
