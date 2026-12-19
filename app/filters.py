"""Deterministic pre-filters: title allowlist + exclusion keywords +
location allowlist + JD stack dealbreakers.

These run BEFORE any AI call — the whole point is to keep the AI-scored
volume small and cheap. The actual keyword/pattern lists live in
`filters.yaml` at the repo root (loaded below) so they can be edited
without touching code.

Design note (2026-08-11 rewrite): an EXCLUSION-only approach doesn't scale
to a company like Affirm that posts hundreds of non-engineering roles
(Analyst, Compliance, Marketing, Customer Success, Talent Brand, Sales
Development...) — you can't blacklist your way out of that. So title
filtering is allowlist-first: the title must look like an engineering
role AT ALL before we even consider it, then a smaller exclusion list
catches engineering-adjacent titles that aren't a fit (sales engineer,
hardware/mechanical engineer, etc).
"""
import re

import yaml

FILTERS_CONFIG_PATH = "filters.yaml"


def _load_config(path: str = FILTERS_CONFIG_PATH) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


_config = _load_config()

PRIORITY_TITLE_KEYWORDS = _config["priority_title_keywords"]
TITLE_ALLOW_KEYWORDS = _config["title_allow_keywords"]
EXCLUSION_KEYWORDS = _config["exclusion_keywords"]
LOCATION_ALLOW_PATTERNS = _config["location_allow_patterns"]
LOCATION_EXCLUSION_PATTERNS = _config.get("location_exclusion_patterns", [])
WORKPLACE_EXCLUSION_PATTERNS = _config.get("workplace_exclusion_patterns", [])
STACK_DEALBREAKERS = _config["stack_dealbreakers"]
STACK_CORE = _config["stack_core"]
TRUNCATED_DESCRIPTION_MIN_CHARS = _config["truncated_description_min_chars"]

def _compile_keyword_alternation(keywords: list[str], config_key: str) -> re.Pattern:
    if not keywords:
        raise ValueError(
            f"filters.yaml's '{config_key}' is empty — this would silently "
            "match every title instead of none. Add at least one keyword."
        )
    patterns = []
    for k in keywords:
        k = k.strip()
        if not k:
            continue
        # If the string contains regex metacharacters, treat as regex pattern
        if "\\" in k or "(" in k or "[" in k or "^" in k or "$" in k:
            patterns.append(k)
        elif k.lower() == "c#":
            patterns.append(r"(?:\bc#|\bc\s*#)")
        elif k.lower() in ("c++", "cpp"):
            patterns.append(r"(?:\bc\+\+|\bc\s*\+\+|\bcpp\b)")
        elif k.startswith("."):
            patterns.append(re.escape(k) + r"\b")
        else:
            patterns.append(r"\b" + re.escape(k) + r"\b")
    return re.compile("(" + "|".join(patterns) + ")", re.IGNORECASE)


_priority_re = _compile_keyword_alternation(PRIORITY_TITLE_KEYWORDS, "priority_title_keywords")
_title_allow_re = _compile_keyword_alternation(TITLE_ALLOW_KEYWORDS, "title_allow_keywords")
_exclusion_re = _compile_keyword_alternation(EXCLUSION_KEYWORDS, "exclusion_keywords")
_location_res = [re.compile(p, re.IGNORECASE) for p in LOCATION_ALLOW_PATTERNS]
_location_exclusion_res = [re.compile(p, re.IGNORECASE) for p in LOCATION_EXCLUSION_PATTERNS]
_workplace_exclusion_res = [re.compile(p, re.IGNORECASE) for p in WORKPLACE_EXCLUSION_PATTERNS]
_dealbreaker_res = [re.compile(p, re.IGNORECASE) for p in STACK_DEALBREAKERS]
_core_res = [re.compile(p, re.IGNORECASE) for p in STACK_CORE]

_html_tag_re = re.compile(r"<[^>]+>")


def strip_html(html_or_text: str) -> str:
    """Cheap HTML-to-text: good enough for keyword matching, not for display."""
    if not html_or_text:
        return ""
    return _html_tag_re.sub(" ", html_or_text)


def looks_truncated(description: str) -> bool:
    """True if `description` looks like a short aggregator teaser rather
    than a full job posting — either it visibly cuts off mid-sentence, or
    it's just too short to contain real requirements/responsibilities.

    Shared by aggregator_clients.py (decide whether it's worth the extra
    request to fetch a full JD) and ai_evaluate.py (fall back to telling
    the model the description is partial, for the cases a full-JD fetch
    still couldn't recover — blocked site, dead link, genuinely short
    posting)."""
    text = strip_html(description or "").strip()
    if not text:
        return True
    if text.endswith("…") or text.endswith("...") or text.rstrip().endswith(".."):
        return True
    return len(text) < TRUNCATED_DESCRIPTION_MIN_CHARS


def title_is_relevant(title: str) -> bool:
    title = title or ""
    # Explicit exclusions (Senior, Lead, Staff, Principal, Architect, Manager, etc.) always veto
    if _exclusion_re.search(title):
        return False
    # Junior / Associate / Entry-level / Intern / Fresh-grad priority match
    if _priority_re.search(title):
        return True
    # General engineering title match (mid / unspecified level)
    if not _title_allow_re.search(title):
        return False
    return True



def location_is_allowed(location: str) -> bool:
    loc = location or ""
    # Hard location exclusions (e.g. Cebu, Visayas, Mindanao) always veto
    if any(p.search(loc) for p in _location_exclusion_res):
        return False
    return any(p.search(loc) for p in _location_res)


def workplace_is_disqualified(location: str, description: str = "") -> bool:
    """True if the job explicitly requires full-time onsite (4-5 days or 100% onsite)
    or forbids remote/WFH when remote/hybrid (max 2-3 days onsite) is desired."""
    if not _workplace_exclusion_res:
        return False
    combined = f"{location}\n{strip_html(description)}"
    return any(p.search(combined) for p in _workplace_exclusion_res)


def jd_stack_mismatch(description: str) -> bool:
    """True if the JD looks like a dealbreaker-language role with no
    mention of your own core stack. Only meaningful when `description` is
    non-empty — callers should treat an empty description as "unknown,
    don't reject on stack alone"."""
    text = strip_html(description)
    if not text:
        return False
    has_dealbreaker = any(p.search(text) for p in _dealbreaker_res)
    has_core = any(p.search(text) for p in _core_res)
    return has_dealbreaker and not has_core


def passes_filters(job: dict) -> bool:
    """job must have 'title' and 'location' keys (plain strings); may
    optionally have a 'description' key (HTML or plain text)."""
    if not title_is_relevant(job.get("title", "")):
        return False
    if not location_is_allowed(job.get("location", "")):
        return False
    if workplace_is_disqualified(job.get("location", ""), job.get("description", "")):
        return False
    if jd_stack_mismatch(job.get("description", "")):
        return False
    return True
