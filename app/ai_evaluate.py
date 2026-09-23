"""Stage 2: AI evaluation via Gemini or Claude.

Reads every job that passed the deterministic filters (filters.py) but
hasn't been scored yet (dedup.get_unevaluated_candidates), sends it to
the AI model alongside your profile.yaml, and asks for a FUNCTIONAL FIT
judgment. Results are stored in the ai_evaluations table (see dedup.py)
and written out to data/scored_candidates.csv, best match first.

Setup:
    - For Gemini (Free Tier):
        Add to .env:
            GEMINI_API_KEY=AIzaSy...
            GEMINI_MODEL=gemini-2.5-flash   # or gemini-2.5-flash-lite / gemini-2.0-flash
    - For Anthropic:
        Add to .env:
            ANTHROPIC_API_KEY=sk-ant-...

Usage:
    python -m app.ai_evaluate              # evaluate everything unscored
    python -m app.ai_evaluate --limit 20   # cap this run
    python -m app.ai_evaluate --dry-run    # show what WOULD be sent, call nothing
"""
import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import httpx
import yaml
from dotenv import load_dotenv

from app import dedup
from app import filters

load_dotenv()

OUTPUT_CSV = Path("data/scored_candidates.csv")
REQUIRED_EVAL_FIELDS = ["match_score", "recommendation", "genuine_gaps", "transferable_strengths", "risk_factors"]

SYSTEM_PROMPT = """You are evaluating job postings for FUNCTIONAL FIT against a fresh graduate candidate's real \
experience — not title matching, not keyword matching. The candidate's profile is organized by \
competency (what they've actually done), not by job title, specifically so you judge whether their \
demonstrated capabilities transfer to this role's actual responsibilities.

Be honest and specific, not diplomatic. A generic "great candidate!" evaluation is useless — the \
candidate needs real signal on whether to spend an application on this. If the role is a stretch, \
say so and say why. If there's a real gap, name it precisely rather than softening it. Cite \
specific evidence from their profile when claiming a strength transfers."""

EVALUATION_SCHEMA_ANTHROPIC = {
    "name": "submit_evaluation",
    "description": "Submit a structured fit evaluation for this job posting.",
    "input_schema": {
        "type": "object",
        "properties": {
            "match_score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Overall functional fit score, 0-100.",
            },
            "recommendation": {
                "type": "string",
                "enum": ["apply", "consider", "skip"],
                "description": "apply = strong functional fit. consider = plausible but real gaps. skip = not a genuine fit.",
            },
            "genuine_gaps": {
                "type": "string",
                "description": "Real, specific gaps between candidate's experience and requirements. 2-3 sentences.",
            },
            "transferable_strengths": {
                "type": "string",
                "description": "Which competencies genuinely transfer to this role and why. 2-3 sentences.",
            },
            "risk_factors": {
                "type": "string",
                "description": "Seniority mismatch, domain mismatch, or stack risks. 2-3 sentences.",
            },
        },
        "required": REQUIRED_EVAL_FIELDS,
    },
}


def load_profile(path: str = "profile.yaml") -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def build_user_prompt(profile: dict, job: dict) -> str:
    raw_description = job.get("description", "")
    description = filters.strip_html(raw_description).strip() or "(no JD text available)"
    partial_note = ""
    if raw_description and filters.looks_truncated(raw_description):
        partial_note = (
            "\nNOTE: this description looks like a short snippet, not the full posting. "
            "Judge fit on title, company, location, and whatever specifics ARE present.\n"
        )
    return f"""CANDIDATE PROFILE:
{yaml.dump(profile, sort_keys=False, allow_unicode=True)}

---

JOB POSTING TO EVALUATE:
Company: {job['company']}
Title: {job['title']}
Location: {job['location']}
URL: {job['url']}
{partial_note}
Description:
{description}

---

Submit your structured assessment with match_score (0-100), recommendation ('apply'|'consider'|'skip'), genuine_gaps, transferable_strengths, and risk_factors."""


def evaluate_with_gemini(api_key: str, model_name: str, user_content: str, max_retries: int = 4) -> dict:
    models_to_try = [model_name]
    for fallback in ["gemini-2.5-flash", "gemini-flash-lite-latest", "gemini-2.5-flash-lite"]:
        if fallback not in models_to_try:
            models_to_try.append(fallback)

    last_err = None
    for current_model in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{current_model}:generateContent?key={api_key}"
        payload = {
            "system_instruction": {
                "parts": [{"text": SYSTEM_PROMPT}]
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": user_content}]
                }
            ],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": {
                    "type": "OBJECT",
                    "properties": {
                        "match_score": {"type": "INTEGER", "description": "Overall functional fit score, 0-100."},
                        "recommendation": {"type": "STRING", "enum": ["apply", "consider", "skip"]},
                        "genuine_gaps": {"type": "STRING", "description": "Real, specific gaps. 2-3 sentences."},
                        "transferable_strengths": {"type": "STRING", "description": "Specific strengths transferring to role. 2-3 sentences."},
                        "risk_factors": {"type": "STRING", "description": "Seniority, domain, or mismatch risks. 2-3 sentences."}
                    },
                    "required": REQUIRED_EVAL_FIELDS
                }
            }
        }

        for attempt in range(max_retries):
            try:
                resp = httpx.post(url, json=payload, timeout=60.0)
                if resp.status_code in (429, 503, 500):
                    time.sleep(3.0 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                candidates = data.get("candidates", [])
                if not candidates:
                    prompt_feedback = data.get("promptFeedback", {})
                    raise RuntimeError(f"No candidates returned (promptFeedback: {prompt_feedback})")

                first_candidate = candidates[0]
                content = first_candidate.get("content", {})
                parts = content.get("parts", [])
                if not parts or not parts[0].get("text"):
                    finish_reason = first_candidate.get("finishReason", "UNKNOWN")
                    raise RuntimeError(f"Candidate content empty (finishReason: {finish_reason})")

                part_text = parts[0]["text"]
                result = json.loads(part_text)

                for field in REQUIRED_EVAL_FIELDS:
                    if field not in result:
                        raise KeyError(f"Gemini response missing field: {field}")

                return result
            except Exception as e:
                last_err = e
                time.sleep(2.0 * (attempt + 1))

    raise RuntimeError(f"Gemini evaluation failed across models {models_to_try}: {last_err}")



def evaluate_with_groq(api_key: str, model_name: str, user_content: str, max_retries: int = 3) -> dict:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT + "\nYou must return valid JSON."},
            {"role": "user", "content": user_content}
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }

    last_err = None
    for attempt in range(max_retries):
        try:
            resp = httpx.post(url, json=payload, headers=headers, timeout=45.0)
            if resp.status_code in (429, 503):
                time.sleep(2.0 * (attempt + 1))
                continue
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["choices"][0]["message"]["content"]
            result = json.loads(raw_text)
            for field in REQUIRED_EVAL_FIELDS:
                if field not in result:
                    raise KeyError(f"Groq response missing field: {field}")
            return result
        except Exception as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))

    raise RuntimeError(f"Groq evaluation failed ({model_name}): {last_err}")


def evaluate_with_openrouter(api_key: str, model_name: str, user_content: str, max_retries: int = 3) -> dict:
    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/gahriee/job_search_tool",
        "X-Title": "Job Search Tool"
    }

    models_to_try = [model_name]
    for fallback in ["google/gemma-4-31b-it:free", "cohere/north-mini-code:free", "liquid/lfm-2.5-2.6b:free", "openrouter/auto"]:
        if fallback not in models_to_try:
            models_to_try.append(fallback)

    last_err = None
    for current_model in models_to_try:
        payload = {
            "model": current_model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT + "\nRespond with valid JSON object only. Do not include introductory text."},
                {"role": "user", "content": user_content}
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }

        for attempt in range(max_retries):
            try:
                resp = httpx.post(url, json=payload, headers=headers, timeout=45.0)
                if resp.status_code in (429, 503, 500):
                    time.sleep(2.0 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                raw_text = data["choices"][0]["message"]["content"].strip()
                # Clean markdown backticks if returned
                if raw_text.startswith("```"):
                    raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
                    raw_text = re.sub(r"\s*```$", "", raw_text)

                result = json.loads(raw_text)
                for field in REQUIRED_EVAL_FIELDS:
                    if field not in result:
                        raise KeyError(f"OpenRouter response missing field: {field}")
                return result
            except Exception as e:
                last_err = e
                time.sleep(1.5 * (attempt + 1))

    raise RuntimeError(f"OpenRouter evaluation failed across models {models_to_try}: {last_err}")


def evaluate_with_anthropic(client, model_name: str, user_content: str) -> dict:
    resp = client.messages.create(
        model=model_name,
        max_tokens=1536,
        system=SYSTEM_PROMPT,
        tools=[EVALUATION_SCHEMA_ANTHROPIC],
        tool_choice={"type": "tool", "name": "submit_evaluation"},
        messages=[{"role": "user", "content": user_content}],
    )
    for block in resp.content:
        if block.type == "tool_use" and block.name == "submit_evaluation":
            return block.input
    raise RuntimeError("Anthropic model did not return structured evaluation tool output.")


def write_csv(conn, path: Path = OUTPUT_CSV) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = list(dedup.iter_scored_candidates(conn))
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "match_score", "recommendation", "company", "title", "location",
            "transferable_strengths", "genuine_gaps", "risk_factors", "url", "posted_at",
        ])
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Max number of jobs to evaluate this run")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be evaluated, call no API")
    parser.add_argument("--provider", choices=["gemini", "groq", "openrouter", "anthropic"], default=None, help="Force specific AI provider")
    parser.add_argument("--model", type=str, default=None, help="Override model name")
    parser.add_argument("--force", action="store_true", help="Re-evaluate all candidates, including already scored ones")
    parser.add_argument("--re-eval-missing-jds", action="store_true", help="Re-evaluate jobs that were previously scored when JD was missing/unavailable")
    args = parser.parse_args()

    # Determine provider
    groq_key = os.environ.get("GROQ_API_KEY")
    openrouter_key = os.environ.get("OPENROUTER_API_KEY")
    gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")

    provider = (args.provider or os.environ.get("AI_PROVIDER") or "").lower()
    if not provider:
        if openrouter_key:
            provider = "openrouter"
        elif groq_key:
            provider = "groq"
        elif gemini_key:
            provider = "gemini"
        elif anthropic_key and not anthropic_key.startswith("sk-ant-..."):
            provider = "anthropic"
        else:
            provider = "openrouter"

    if provider == "groq":
        model_name = args.model or os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
        if not groq_key and not args.dry_run:
            sys.exit("GROQ_API_KEY not set in .env. Get a free key at https://console.groq.com/keys")
    elif provider == "openrouter":
        model_name = args.model or os.environ.get("OPENROUTER_MODEL", "google/gemma-4-31b-it:free")
        if not openrouter_key and not args.dry_run:
            sys.exit("OPENROUTER_API_KEY not set in .env. Get a free key at https://openrouter.ai/keys")
    elif provider == "gemini":
        model_name = args.model or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
        if not gemini_key and not args.dry_run:
            sys.exit(
                "GEMINI_API_KEY not set in .env.\n"
                "Get a free API key at https://aistudio.google.com/ and add to .env:\n"
                "GEMINI_API_KEY=your_key_here\n"
                "GEMINI_MODEL=gemini-2.5-flash"
            )
    else:
        model_name = args.model or os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5")
        if not anthropic_key and not args.dry_run:
            sys.exit("ANTHROPIC_API_KEY env var not set in .env.")

    profile = load_profile()

    with dedup.connect() as conn:
        queue = dedup.get_candidates_to_evaluate(conn, force=args.force, missing_jds_only=args.re_eval_missing_jds)
        if args.limit:
            queue = queue[: args.limit]

        print(f"{len(queue)} candidate(s) queued for AI evaluation using {provider.upper()} ({model_name}).", flush=True)
        if not queue:
            sys.exit(0)

        if args.dry_run:
            for job in queue:
                print(f"WOULD EVALUATE | {job['company']:20s} | {job['title']}")
            sys.exit(0)

        anthropic_client = None
        if provider == "anthropic":
            import anthropic
            anthropic_client = anthropic.Anthropic(api_key=anthropic_key)

        for i, job in enumerate(queue, 1):
            user_content = build_user_prompt(profile, job)
            try:
                if provider == "groq":
                    evaluation = evaluate_with_groq(groq_key, model_name, user_content)
                    time.sleep(1.0)
                elif provider == "openrouter":
                    evaluation = evaluate_with_openrouter(openrouter_key, model_name, user_content)
                    time.sleep(2.0)
                elif provider == "gemini":
                    evaluation = evaluate_with_gemini(gemini_key, model_name, user_content)
                    time.sleep(4.5)  # Stay strictly under Gemini free tier 15 RPM limit
                else:
                    evaluation = evaluate_with_anthropic(anthropic_client, model_name, user_content)
            except Exception as e:
                print(f"[WARN] {job['company']} — {job['title']}: evaluation failed — {e}", file=sys.stderr, flush=True)
                continue

            for attempt in range(5):
                try:
                    dedup.save_evaluation(conn, job["url"], evaluation, model_name)
                    break
                except sqlite3.OperationalError as db_err:
                    if "locked" in str(db_err).lower() and attempt < 4:
                        time.sleep(1.0 * (attempt + 1))
                        continue
                    raise
            print(f"[{i}/{len(queue)}] {evaluation['match_score']:3d} {evaluation['recommendation']:9s} | "
                  f"{job['company']:20s} | {job['title']}", flush=True)

        total = write_csv(conn)
        print(f"\nWrote {total} scored candidates to {OUTPUT_CSV} (sorted by match_score desc).", flush=True)