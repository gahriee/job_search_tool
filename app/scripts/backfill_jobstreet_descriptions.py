"""Backfill missing job descriptions for JobStreet jobs stored in job_details.

Why this exists:
JobStreet jobs were previously saved without descriptions due to a nested
sync_playwright event loop issue. This script loads existing JobStreet jobs
that have empty descriptions, uses Playwright to fetch their full JD text,
and updates job_details in-place.

Usage:
    python -m app.scripts.backfill_jobstreet_descriptions                  # backfill passed_filters=1 jobs
    python -m app.scripts.backfill_jobstreet_descriptions --limit 10       # backfill first 10
    python -m app.scripts.backfill_jobstreet_descriptions --all            # backfill all, even passed_filters=0
"""
import argparse
import sys
import time

from app import dedup
from app.aggregator_clients import USER_AGENT, fetch_full_description


def main():
    parser = argparse.ArgumentParser(description="Backfill missing descriptions for JobStreet jobs.")
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of jobs to backfill (0 = unlimited)")
    parser.add_argument("--all", action="store_true", help="Include jobs that failed filters (default is passed_filters=1 only)")
    args = parser.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("[ERROR] Playwright is required. Run: pip install playwright && playwright install chromium")

    with dedup.connect() as conn:
        query = (
            "SELECT url, company, title FROM job_details "
            "WHERE (source = 'jobstreet' OR url LIKE '%jobstreet.com%') "
            "  AND (description IS NULL OR description = '') "
        )
        if not args.all:
            query += "  AND passed_filters = 1 "
        query += "ORDER BY fetched_at DESC"

        if args.limit > 0:
            query += f" LIMIT {args.limit}"

        rows = conn.execute(query).fetchall()
        total = len(rows)
        print(f"Found {total} JobStreet jobs with missing description.")
        if total == 0:
            return

        updated_count = 0
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(
                    user_agent=USER_AGENT,
                    extra_http_headers={"Referer": "https://ph.jobstreet.com/jobs"},
                )
                for idx, (url, company, title) in enumerate(rows, 1):
                    try:
                        full = fetch_full_description(url, page=page)
                        desc = full.get("description")
                        if desc:
                            conn.execute(
                                "UPDATE job_details SET description = ? WHERE url = ?",
                                (desc, url),
                            )
                            conn.commit()
                            updated_count += 1
                            print(f"[{idx}/{total}] (+{len(desc)} chars) {title} @ {company}", flush=True)
                        else:
                            print(f"[{idx}/{total}] (empty/failed) {title} @ {company}", flush=True)
                    except Exception as e:
                        print(f"[{idx}/{total}] (error: {e}) {title} @ {company}", flush=True)
                    time.sleep(0.3)
            finally:
                browser.close()

        print(f"\nSuccessfully backfilled {updated_count}/{total} job descriptions.")


if __name__ == "__main__":
    main()
