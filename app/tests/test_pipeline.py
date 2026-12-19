"""Sanity test for filters.py + dedup.py.
Validates:
  - Philippine hybrid (2-3 days onsite) and remote roles PASS
  - Global remote opportunities (US, Canada, Worldwide, OnlineJobs) PASS
  - Foreign domestic on-site roles (e.g. SF, London, Sydney with no remote) FAIL
  - Strict 100% on-site / 5-day in-office dealbreaker roles FAIL
  - Seniority dealbreakers (Staff, Principal, Senior Manager) and non-engineering titles FAIL
  - Dedup by URL and company+title works as expected
Run with: python -m app.tests.test_pipeline
"""
import os
from app import filters
from app import dedup

SAMPLE_JOBS = [
    # Should PASS: Junior Software Engineer in Makati (Hybrid 2 days onsite)
    {"company": "Canva Philippines", "title": "Junior Software Engineer",
     "location": "Makati, Metro Manila", "url": "https://example.com/jobs/1",
     "description": "Hybrid setup: 2 days in office, 3 days WFH. Python and React stack."},

    # Should PASS: Global Remote Python / React role (Canada Remote)
    {"company": "GitLab", "title": "Junior Full Stack Developer",
     "location": "Remote Canada", "url": "https://example.com/jobs/2",
     "description": "We use Python, FastAPI and React."},

    # Should PASS: Global Remote US client via OnlineJobs.ph
    {"company": "OnlineJobs.ph Client", "title": "AI Engineer",
     "location": "Remote (OnlineJobs.ph / International Client)", "url": "https://example.com/jobs/3",
     "description": "Build LLM assistants and automated agents with Python and Gemini."},

    # Should FAIL: 100% on-site dealbreaker in Manila
    {"company": "StrictCorp PH", "title": "Junior Developer",
     "location": "Makati, Metro Manila", "url": "https://example.com/jobs/4",
     "description": "Schedule is 100% on-site, 5 days per week in office. No work from home."},

    # Should FAIL: Foreign on-site posting (no remote option)
    {"company": "US Local Corp", "title": "Junior Software Engineer",
     "location": "San Francisco, CA", "url": "https://example.com/jobs/5",
     "description": "Must report to downtown SF office daily."},

    # Should FAIL: Non-engineering title
    {"company": "Canva Philippines", "title": "Marketing Operations Manager",
     "location": "Makati, Metro Manila", "url": "https://example.com/jobs/6",
     "description": ""},

    # Should FAIL: Seniority dealbreaker (Staff level)
    {"company": "GitLab", "title": "Staff Software Engineer",
     "location": "Remote", "url": "https://example.com/jobs/7",
     "description": "10+ years experience required."},

    # Should FAIL: Stack dealbreaker (Java/Spring Boot only, no core stack)
    {"company": "LegacyCorp", "title": "Junior Backend Developer",
     "location": "Remote - Worldwide", "url": "https://example.com/jobs/8",
     "description": "5+ years of Java and Spring Boot required."},

    # Duplicate of entry #1 by URL -> caught by dedup
    {"company": "Canva Philippines", "title": "Junior Software Engineer",
     "location": "Makati, Metro Manila", "url": "https://example.com/jobs/1",
     "description": "Python and React stack."},

    # Repost of entry #1 with new URL -> caught by company+title dedup
    {"company": "Canva Philippines", "title": "Junior Software Engineer",
     "location": "Makati, Metro Manila", "url": "https://example.com/jobs/1-repost",
     "description": "Python and React stack."},
]

TEST_DB = "data/test_seen_jobs.sqlite3"


def main():
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)

    print("=== Filter results ===")
    filtered = []
    for job in SAMPLE_JOBS:
        ok = filters.passes_filters(job)
        print(f"{'PASS' if ok else 'DROP':5s} | {job['company']:20s} | {job['title'][:45]:45s} | {job['location']}")
        if ok:
            filtered.append(job)

    print(f"\n{len(filtered)}/{len(SAMPLE_JOBS)} passed title+location+stack filters\n")

    print("=== Dedup results (processing filtered jobs in order) ===")
    kept = []
    with dedup.connect(TEST_DB) as conn:
        for job in filtered:
            if dedup.is_new(conn, job):
                dedup.mark_seen(conn, job)
                kept.append(job)
                print(f"NEW  | {job['company']:20s} | {job['title'][:45]:45s} | {job['url']}")
            else:
                print(f"DUPE | {job['company']:20s} | {job['title'][:45]:45s} | {job['url']}")

    print(f"\nFinal candidates after filters+dedup: {len(kept)}")

    # 3 unique pass filters (Canva SWE, GitLab SWE, OnlineJobs AI Engineer)
    # Entry 1 was duplicated twice (once by URL, once by title), so 5 total pass filter, 3 unique kept
    assert len(filtered) == 5, f"expected 5 to pass filters, got {len(filtered)}"
    assert len(kept) == 3, f"expected 3 unique after dedup, got {len(kept)}"

    # Specific unit checks
    assert filters.location_is_allowed("Remote Poland")
    assert filters.location_is_allowed("Remote Australia")
    assert filters.location_is_allowed("Remote Canada")
    assert filters.location_is_allowed("Makati City, Metro Manila")
    assert filters.location_is_allowed("Antipolo, Rizal")
    assert not filters.location_is_allowed("San Francisco, CA")
    assert not filters.location_is_allowed("London, United Kingdom")
    assert not filters.location_is_allowed("Cebu City")

    assert filters.workplace_is_disqualified("Makati", "Must be 100% on-site, 5 days a week in office.")
    assert not filters.workplace_is_disqualified("Makati", "Hybrid setup: 2 days in office, 3 days remote.")

    assert not filters.title_is_relevant("Marketing Operations Manager")
    assert not filters.title_is_relevant("Staff Software Engineer")
    assert filters.title_is_relevant("Junior Software Engineer")
    assert filters.title_is_relevant("Prompt Engineer")
    assert filters.title_is_relevant("AI Engineer")

    assert filters.jd_stack_mismatch("5+ years of Java and Spring Boot required.")
    assert not filters.jd_stack_mismatch("Java services and a Python/FastAPI stack.")
    assert not filters.jd_stack_mismatch("")

    print("\nAll assertions passed.")


if __name__ == "__main__":
    main()