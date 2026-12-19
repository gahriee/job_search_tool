"""Sanity tests for aggregator_clients.py logic.
Run with: python -m pytest app/tests/test_aggregator_clients.py
"""
from unittest.mock import patch, MagicMock

from app import aggregator_clients


def _fake_response(url, json_data=None, text=""):
    resp = MagicMock()
    resp.url = url
    resp.text = text
    resp.status_code = 200
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=json_data or {})
    return resp


def test_full_description_prefers_greenhouse_api():
    redirect_resp = _fake_response("https://job-boards.greenhouse.io/warnermusicgroup/jobs/1234567", text="<html>ignored</html>")
    job_resp = _fake_response("...", json_data={"content": "<p>Full JD from Greenhouse's own API.</p>"})

    with patch("httpx.get", side_effect=[redirect_resp, job_resp]) as mock_get:
        result = aggregator_clients.fetch_full_description("https://example.com/redirect/1")
    assert result["description"] == "<p>Full JD from Greenhouse's own API.</p>"
    assert result["ats"] == "greenhouse" and result["slug"] == "warnermusicgroup"
    assert mock_get.call_count == 2
    print("fetch_full_description: Greenhouse single-job API preferred, ats/slug reported — OK")


def test_full_description_prefers_lever_api():
    posting_id = "22d02404-b9c9-4b77-9448-add55d961444"
    redirect_resp = _fake_response(f"https://jobs.lever.co/altaml/{posting_id}", text="<html>ignored</html>")
    job_resp = _fake_response("...", json_data={"descriptionPlain": "Full JD from Lever's own API."})

    with patch("httpx.get", side_effect=[redirect_resp, job_resp]):
        result = aggregator_clients.fetch_full_description("https://example.com/redirect/2")
    assert result["description"] == "Full JD from Lever's own API."
    assert result["ats"] == "lever" and result["slug"] == "altaml"
    print("fetch_full_description: Lever single-job API preferred, ats/slug reported — OK")


def test_full_description_falls_back_to_html_scrape():
    html = "<html><head><style>.x{color:red}</style></head><body><h1>Software Engineer</h1><p>We need Python.</p></body></html>"
    redirect_resp = _fake_response("https://careers.example.com/job/42", text=html)

    with patch("httpx.get", side_effect=[redirect_resp]):
        result = aggregator_clients.fetch_full_description("https://example.com/redirect/3")
    assert result["description"] is not None
    assert "Software Engineer" in result["description"] and "Python" in result["description"]
    assert "color:red" not in result["description"]
    assert result["ats"] is None and result["slug"] is None
    print("fetch_full_description: unrecognized site falls back to HTML scrape — OK")


def test_full_description_returns_none_on_failure():
    with patch("httpx.get", side_effect=Exception("connection refused")), \
         patch("app.aggregator_clients.fetch_via_browser", return_value=None):
        result = aggregator_clients.fetch_full_description("https://example.com/redirect/4")
    assert result == {"description": None, "ats": None, "slug": None}
    print("fetch_full_description: network failure -> empty result, no crash — OK")

    assert aggregator_clients.fetch_full_description("") == {"description": None, "ats": None, "slug": None}
    print("fetch_full_description: empty url -> empty result — OK")


def test_linkedin_guest_api_parsing():
    """_parse_linkedin_html should extract structured job cards from guest API HTML."""
    sample_html = """
    <li>
      <div class="job-search-card">
        <a href="https://ph.linkedin.com/jobs/view/react-developer-12345?refId=xyz">
          <h3>React Developer</h3>
        </a>
        <h4>TechCorp PH</h4>
        <span class="job-search-card__location">Makati City, Metro Manila</span>
        <time datetime="2026-09-20"></time>
      </div>
    </li>
    <li>
      <div class="job-search-card">
        <a href="https://ph.linkedin.com/jobs/view/backend-engineer-67890">
          <h3>Backend Engineer (Node.js / Laravel)</h3>
        </a>
        <h4>Global Innovators</h4>
        <span class="job-search-card__location">Taguig, Metro Manila</span>
      </div>
    </li>
    """
    jobs = aggregator_clients._parse_linkedin_html(sample_html)
    assert len(jobs) == 2
    assert jobs[0]["title"] == "React Developer"
    assert jobs[0]["company"] == "TechCorp PH"
    assert jobs[0]["location"] == "Makati City, Metro Manila"
    assert jobs[0]["url"] == "https://ph.linkedin.com/jobs/view/react-developer-12345"
    assert jobs[0]["posted_at"] == "2026-09-20"

    assert jobs[1]["title"] == "Backend Engineer (Node.js / Laravel)"
    assert jobs[1]["company"] == "Global Innovators"
    assert jobs[1]["location"] == "Taguig, Metro Manila"
    assert jobs[1]["url"] == "https://ph.linkedin.com/jobs/view/backend-engineer-67890"
    print("test_linkedin_guest_api_parsing: HTML parsing and field extraction — OK")


def test_fetch_linkedin_ph_with_mock():
    sample_html = """
    <li>
      <a href="https://ph.linkedin.com/jobs/view/full-stack-dev-111">
        <h3>Full Stack Developer</h3>
      </a>
      <h4>Fintech PH</h4>
      <span class="job-search-card__location">Pasig, Metro Manila</span>
    </li>
    """
    resp = _fake_response("https://www.linkedin.com/jobs-guest/...", text=sample_html)
    with patch("httpx.get", return_value=resp):
        jobs = aggregator_clients.fetch_linkedin_ph({"keywords": "Full Stack", "location": "Philippines", "max_pages": 1})

    assert len(jobs) == 1
    assert jobs[0]["title"] == "Full Stack Developer"
    assert jobs[0]["company"] == "Fintech PH"
    assert jobs[0]["location"] == "Pasig, Metro Manila"
    print("test_fetch_linkedin_ph_with_mock — OK")


def test_fetch_via_browser_with_page_mock():
    mock_page = MagicMock()
    mock_locator = MagicMock()
    mock_el = MagicMock()
    mock_el.count.return_value = 1
    sample_desc = "Detailed Job Description with lots of details and requirements for the role. " * 3
    mock_el.inner_text.return_value = sample_desc
    mock_locator.first = mock_el
    mock_page.locator.return_value = mock_locator

    with patch("playwright.sync_api.sync_playwright") as mock_playwright:
        result = aggregator_clients.fetch_via_browser("https://ph.jobstreet.com/job/123", page=mock_page)
        # Should not launch a new playwright instance when page is provided
        mock_playwright.assert_not_called()
    assert result == sample_desc.strip()
    mock_page.goto.assert_called_once()
    print("test_fetch_via_browser_with_page_mock — OK")


def test_fetch_full_description_jobstreet_forwards_page():
    mock_page = MagicMock()
    with patch("app.aggregator_clients.fetch_via_browser", return_value="Full JD text") as mock_fvb:
        result = aggregator_clients.fetch_full_description("https://ph.jobstreet.com/job/123", page=mock_page)
    mock_fvb.assert_called_once_with("https://ph.jobstreet.com/job/123", browser=None, page=mock_page)
    assert result["description"] == "Full JD text"
    print("test_fetch_full_description_jobstreet_forwards_page — OK")


def test_fetch_onlinejobs_with_mock():
    sample_html = """
    <a href="/jobseekers/job/ai-engineer-123" style="...">
      <div class="jobpost-cat-box latest-job-post">
        <h4>AI Engineer <span class="badge">Full Time</span></h4>
        <p data-temp="2026-10-25 10:00:00"><em>Posted on 2026-10-25</em></p>
        <dd class="col">$1000/mo</dd>
        <div class="desc">Looking for an AI engineer to build LLM tools.</div>
      </div>
    </a>
    """
    resp = _fake_response("https://www.onlinejobs.ph/jobseekers/jobsearch?jobkeyword=AI", text=sample_html)
    with patch("httpx.get", return_value=resp):
        jobs = aggregator_clients.fetch_onlinejobs({"keywords": "AI", "max_pages": 1})

    assert len(jobs) == 1
    assert jobs[0]["title"] == "AI Engineer"
    assert jobs[0]["company"] == "OnlineJobs.ph Client"
    assert "Remote" in jobs[0]["location"]
    assert jobs[0]["url"] == "https://www.onlinejobs.ph/jobseekers/job/ai-engineer-123"
    assert "$1000/mo" in jobs[0]["description"]
    print("test_fetch_onlinejobs_with_mock — OK")


def test_fetch_remotive_with_mock():
    sample_data = {
        "jobs": [
            {
                "company_name": "Acme Global",
                "title": "Junior Python Developer",
                "candidate_required_location": "Worldwide",
                "url": "https://remotive.com/jobs/1",
                "publication_date": "2026-10-25T00:00:00",
                "description": "<p>Python and FastAPI.</p>",
            }
        ]
    }
    resp = _fake_response("https://remotive.com/api/...", json_data=sample_data)
    with patch("httpx.get", return_value=resp):
        jobs = aggregator_clients.fetch_remotive({"search": "Python"})

    assert len(jobs) == 1
    assert jobs[0]["title"] == "Junior Python Developer"
    assert jobs[0]["company"] == "Acme Global"
    assert "Worldwide" in jobs[0]["location"]
    print("test_fetch_remotive_with_mock — OK")


def test_fetch_remoteok_with_mock():
    sample_data = [
        {"legal": "metadata"},
        {
            "company": "Cloud Corp",
            "position": "React Developer",
            "location": "Global",
            "url": "https://remoteok.com/jobs/2",
            "date": "2026-10-25",
            "description": "React and TypeScript",
        }
    ]
    resp = _fake_response("https://remoteok.com/api", json_data=sample_data)
    with patch("httpx.get", return_value=resp):
        jobs = aggregator_clients.fetch_remoteok({"tag": "react"})

    assert len(jobs) == 1
    assert jobs[0]["title"] == "React Developer"
    assert jobs[0]["company"] == "Cloud Corp"
    print("test_fetch_remoteok_with_mock — OK")


if __name__ == "__main__":
    test_full_description_prefers_greenhouse_api()
    test_full_description_prefers_lever_api()
    test_full_description_falls_back_to_html_scrape()
    test_full_description_returns_none_on_failure()
    test_linkedin_guest_api_parsing()
    test_fetch_linkedin_ph_with_mock()
    test_fetch_via_browser_with_page_mock()
    test_fetch_full_description_jobstreet_forwards_page()
    test_fetch_onlinejobs_with_mock()
    test_fetch_remotive_with_mock()
    test_fetch_remoteok_with_mock()
    print("\nAll assertions passed.")

