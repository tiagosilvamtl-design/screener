"""main.py — Entry point for the growth stock screener.

Usage:
    python main.py                          # full run, all defaults
    python main.py --sector Technology      # filter by sector
    python main.py --max 500                # screen more stocks
    python main.py --risk conservative      # shift score weights
    python main.py --rescore                # re-score latest cache (no fetch)
    python main.py --rescore --risk aggressive
    python main.py --merge-all --export-json --no-html  # merge all caches → docs/
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime
from glob import glob

import config
import fetcher
import scorer
import reporter

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s  %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

CACHE_DIR = "cache"


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------

def _save_cache(candidates: list, sector: str, label: str = None) -> str:
    os.makedirs(CACHE_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M")
    name = f"{ts}_{label or 'all'}.json"
    path = os.path.join(CACHE_DIR, name)
    payload = {"sector": sector, "candidates": candidates}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    log.info("Cache saved → %s", path)
    return path


def _load_cache(path: str = None) -> tuple:
    """Load candidates from a cache file. Returns (candidates, sector, cache_path)."""
    if path is None:
        files = sorted(glob(os.path.join(CACHE_DIR, "*.json")))
        files = [f for f in files if not f.endswith("master.json")]
        if not files:
            log.error("No cache files found in %s/. Run without --rescore first.", CACHE_DIR)
            sys.exit(1)
        path = files[-1]
    log.info("Loading cache → %s", path)
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    return payload["candidates"], payload.get("sector"), path


def _merge_all_caches(cache_dir: str = "cache") -> tuple:
    """Merge all timestamped JSON files, deduplicating by ticker (first seen wins).
    Returns (candidates, master_path)."""
    files = sorted(glob(os.path.join(cache_dir, "*.json")))
    files = [f for f in files if not f.endswith("master.json")]
    seen = {}
    for f in files:
        with open(f, encoding="utf-8") as fh:
            payload = json.load(fh)
        for c in payload.get("candidates", []):
            ticker = c.get("ticker")
            if ticker and ticker not in seen:
                seen[ticker] = c
    candidates = list(seen.values())
    out = os.path.join(cache_dir, "master.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"sector": None, "candidates": candidates}, fh)
    log.info("Merged %d unique tickers → %s", len(candidates), out)
    return candidates, out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args():
    p = argparse.ArgumentParser(
        description="Growth stock screener — finds under-the-radar compounders."
    )
    p.add_argument(
        "--sector",
        default=None,
        help="Filter candidates to a single sector (e.g. Technology, Healthcare).",
    )
    p.add_argument(
        "--max",
        type=int,
        default=config.SCREEN["max_stocks"],
        help=f"Max stocks to screen (default: {config.SCREEN['max_stocks']}).",
    )
    p.add_argument(
        "--risk",
        default="growth",
        choices=list(config.RISK_PROFILES.keys()),
        help="Weight profile: growth (default), conservative, aggressive.",
    )
    p.add_argument(
        "--top",
        type=int,
        default=config.CONSOLE_TOP_N,
        help=f"Number of stocks to show in console summary (default: {config.CONSOLE_TOP_N}).",
    )
    p.add_argument(
        "--rescore",
        action="store_true",
        help="Skip fetching — re-score the latest cached candidates with current weights.",
    )
    p.add_argument(
        "--fresh-only",
        action="store_true",
        help="Fetch only tickers not already in the latest cache (discover new companies).",
    )
    p.add_argument(
        "--cache",
        default=None,
        metavar="FILE",
        help="Path to a specific cache file to use with --rescore.",
    )
    p.add_argument(
        "--no-html",
        action="store_true",
        help="Skip HTML report generation.",
    )
    p.add_argument(
        "--merge-all",
        action="store_true",
        help="Merge all cache files → cache/master.json, then score and report.",
    )
    p.add_argument(
        "--export-json",
        action="store_true",
        help="After scoring, write docs/data/results.json for the GitHub Pages SPA.",
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug-level logging.",
    )
    return p.parse_args()


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def main():
    args = _parse_args()

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)

    weights = config.RISK_PROFILES[args.risk]

    print(f"\n{'═'*60}")
    print(f"  GROWTH STOCK SCREENER")
    print(f"  Risk profile : {args.risk}")
    if args.merge_all:
        print(f"  Mode         : merge-all caches")
    elif args.rescore:
        print(f"  Mode         : rescore from cache")
    else:
        print(f"  Max stocks   : {args.max}")
    if args.sector:
        print(f"  Sector filter: {args.sector}")
    print(f"{'═'*60}\n")

    t0 = time.time()

    # ── Step 1: Fetch or load from cache ───────────────────────────────────
    if args.merge_all:
        log.info("Step 1/3  Merging all cache files…")
        candidates, master_path = _merge_all_caches(CACHE_DIR)
        sector = args.sector
        log.info("  → %d unique candidates merged", len(candidates))
    elif args.rescore:
        log.info("Step 1/3  Loading candidates from cache…")
        candidates, cached_sector, cache_path = _load_cache(args.cache)
        sector = args.sector or cached_sector
        log.info("  → %d candidates loaded from %s", len(candidates), os.path.basename(cache_path))
    else:
        skip_tickers = None
        if args.fresh_only:
            cache_files = sorted(glob(os.path.join(CACHE_DIR, "*.json")))
            cache_files = [f for f in cache_files if not f.endswith("master.json")]
            if cache_files:
                with open(cache_files[-1], encoding="utf-8") as f:
                    cached = json.load(f)
                skip_tickers = {c["ticker"] for c in cached.get("candidates", [])}
                log.info("--fresh-only: skipping %d tickers from latest cache", len(skip_tickers))
            else:
                log.info("--fresh-only: no cache found, fetching full universe")

        log.info("Step 1/3  Discovering candidates from index lists…")
        candidates = fetcher.fetch_candidates(
            max_stocks=args.max,
            sector=args.sector,
            skip_tickers=skip_tickers,
        )
        sector = args.sector
        log.info("  → %d candidates fetched in %.1fs", len(candidates), time.time() - t0)
        if candidates:
            label = "fresh" if args.fresh_only else "all"
            _save_cache(candidates, sector=args.sector, label=label)

    total_screened = len(candidates)

    if not candidates:
        print("\n  No candidates found. Try broadening your filters.")
        sys.exit(0)

    # ── Step 2: Score ───────────────────────────────────────────────────────
    log.info("Step 2/3  Scoring %d stocks…", total_screened)
    t1 = time.time()

    results = []
    for i, c in enumerate(candidates, 1):
        ticker = c.get("ticker", "???")
        if i % 10 == 0 or i == total_screened:
            log.info("  Scored %d/%d  (last: %s)", i, total_screened, ticker)
        result = scorer.score_stock(c, weights=weights)
        results.append(result)

    log.info("  → Scoring complete in %.1fs", time.time() - t1)

    n_strong = sum(1 for r in results if r["rating"] == "Strong Buy")
    n_watch  = sum(1 for r in results if r["rating"] == "Watch")
    n_monitor= sum(1 for r in results if r["rating"] == "Monitor")
    n_skip   = sum(1 for r in results if r["rating"] == "Skip")

    print(f"\n  Results: {n_strong} Strong Buy · {n_watch} Watch · "
          f"{n_monitor} Monitor · {n_skip} Excluded\n")

    # ── Step 3: Report ─────────────────────────────────────────────────────
    log.info("Step 3/3  Generating reports…")

    reporter.render_console(results, top_n=args.top)

    if not args.no_html:
        path = reporter.render_html(
            results,
            total_screened=total_screened,
            sector_filter=sector,
            risk_profile=args.risk,
        )
        print(f"  HTML report → {path}")
        print(f"  Open in browser: open {path}\n")

    if args.export_json:
        json_path = reporter.render_json(
            results,
            total_screened=total_screened,
            sector_filter=sector,
            risk_profile=args.risk,
        )
        print(f"  JSON export → {json_path}")

    log.info("Done. Total elapsed: %.1fs", time.time() - t0)


if __name__ == "__main__":
    main()
