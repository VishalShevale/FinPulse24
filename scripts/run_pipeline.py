"""FinPulse24 4-Stories/Day Authority Pipeline.

Publishes up to 2 standalone AEO+SEO articles per 12-hour run (4 stories/day)
rotating across the 4 editorial desks:
1. Loads scripts/editorial_rules.md verbatim as the LLM system prompt.
2. Uses a 2-turn conversation chain (Turn 1: Topic analysis & 4-H2 outline;
   Turn 2: Auto-approval + structured ArticleSchema draft <= 800 words).
3. Runs Step 6 fact-check verification against scraped source text.
4. Decodes Google News URLs with googlenewsdecoder and maps URLs deterministically.
5. Merges-and-prepends new stories into data/feeds/<slug>.json without ever
   overwriting or regenerating published article slugs.
6. Updates data/pulse.json with a fresh UTC end-of-run timestamp.
"""

from __future__ import annotations

import argparse
import calendar
import html
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import httpx
import trafilatura
from google import genai
from google.genai import types as genai_types
from googlenewsdecoder import gnewsdecoder
from groq import Groq
from pydantic import BaseModel, ValidationError

from schemas import (
    AdditionalSource,
    ArticleDraftLLM,
    ArticleSchema,
    ArticleSection,
    CategoryFeedFile,
    FactCheckVerdict,
    MacroPulseFile,
    MacroPulseResponse,
    StorySelectionLLM,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
DATA_DIR = ROOT_DIR / "data"
FEEDS_DIR = DATA_DIR / "feeds"
CATEGORIES_PATH = DATA_DIR / "categories.json"
PULSE_PATH = DATA_DIR / "pulse.json"
EDITORIAL_RULES_PATH = SCRIPTS_DIR / "editorial_rules.md"

GEMINI_MODEL = "gemini-3.5-flash-lite"
GROQ_MODEL = "openai/gpt-oss-120b"

IST_ZONE = ZoneInfo("Asia/Kolkata")
REQUEST_TIMEOUT_SECONDS = 5.0
MAX_RAW_ARTICLES_PER_CATEGORY = 8
MAX_ARTICLE_CHARS = 1400
MAX_PROMPT_CHARS = 14000
PRIMARY_LOOKBACK_HOURS = 24
FALLBACK_LOOKBACK_HOURS = 48
DEFAULT_RATE_LIMIT_DELAY = 2.5
GROQ_RATE_LIMIT_DELAY = 5.0
STORIES_PER_RUN = 2

AUTO_APPROVAL_TURN2_PROMPT = (
    "Outline approved. Start writing the complete article. Hard maximum: 800 words "
    "(aim for 750–790 words). Use 4 auto-generated, news-specific H2 headings with clean "
    "kebab-case anchor ids, no separate conclusion, and no automatic FAQ. "
    "Return valid JSON matching the ArticleSchema."
)

USER_AGENT = (
    "Mozilla/5.0 (compatible; FinPulse24Bot/1.0; +https://github.com/VishalShevale/FinPulse24)"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
logger = logging.getLogger("finpulse24")

T = TypeVar("T", bound=BaseModel)


def load_verbatim_editorial_rules() -> str:
    """Load scripts/editorial_rules.md verbatim as the LLM system prompt."""
    return EDITORIAL_RULES_PATH.read_text(encoding="utf-8")


def strip_html(raw_text: str) -> str:
    """Strip HTML tags and normalize whitespace for fallback RSS descriptions."""
    if not raw_text:
        return ""
    unescaped = html.unescape(raw_text)
    no_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return re.sub(r"\s+", " ", no_tags).strip()


def format_utc_iso(dt: datetime) -> str:
    """Format a datetime as an ISO-8601 UTC string (YYYY-MM-DDTHH:MM:SSZ)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_published_at(raw_ts: Optional[str], fallback_iso: str) -> str:
    """Normalize an article timestamp to YYYY-MM-DDTHH:MM:SSZ UTC."""
    if raw_ts:
        try:
            dt = datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00"))
            return format_utc_iso(dt)
        except ValueError:
            pass
    return fallback_iso


def format_ist_edition(dt_utc: datetime) -> str:
    """Format IST edition label like 'Evening, 12 Dec 2026' or 'Morning, 12 Dec 2026'."""
    dt_ist = dt_utc.astimezone(IST_ZONE)
    period = "Evening" if dt_ist.hour >= 15 else "Morning"
    return f"{period}, {dt_ist.strftime('%d %b %Y')}"


def make_kebab_id(text: str) -> str:
    """Convert any heading into a clean lowercase kebab-case anchor id."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned[:72] or "section"


def make_permanent_article_slug(headline: str, dt_utc: datetime) -> str:
    """Generate a clean permanent slug from headline + IST date."""
    dt_ist = dt_utc.astimezone(IST_ZONE)
    date_suffix = dt_ist.strftime("%Y-%m-%d")
    base = re.sub(r"[^a-z0-9]+", "-", headline.lower()).strip("-")
    words = [w for w in base.split("-") if w][:10]
    short_base = "-".join(words) or "brief"
    return f"{short_base}-{date_suffix}"


def trim_meta_title(title: str, max_len: int = 59) -> str:
    """Ensure meta_title stays strictly under 60 characters."""
    clean = re.sub(r"\s+", " ", title).strip()
    if len(clean) <= max_len:
        return clean
    sliced = clean[:max_len].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return sliced if len(sliced) >= 12 else clean[:max_len]


def compute_reading_time(intro: str, sections: list[ArticleSection]) -> int:
    """Estimate reading time in minutes at 200 words per minute."""
    words = len(intro.split())
    for sec in sections:
        words += len(sec.heading.split())
        words += sum(len(p.split()) for p in sec.paragraphs)
        if sec.bullets:
            words += sum(len(b.split()) for b in sec.bullets)
    return max(1, math.ceil(words / 200))


def canonicalize_source_url(url: str) -> str:
    """Normalize article URLs by stripping tracking query params, fragments, and trailing slashes."""
    if not url or not isinstance(url, str):
        return ""
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return url.strip()
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return url.strip()
    clean_query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if not k.lower().startswith(("utm_", "fbclid", "gclid", "ocid", "ref", "mc_"))
            and k.lower() != "amp"
        ]
    )
    clean_path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), clean_path, "", clean_query, ""))


def headline_tokens(text: str) -> set[str]:
    """Extract normalized non-stopword tokens for duplicate event detection."""
    stop = {
        "the", "a", "an", "in", "on", "of", "to", "for", "and", "or", "with",
        "as", "by", "at", "from", "into", "over", "after", "rs", "india",
        "indian", "says", "report", "new", "amid", "ahead",
    }
    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    return tokens - stop


def is_near_duplicate_headline(candidate: str, existing_list: list[str]) -> bool:
    """Return True if a headline matches or heavily overlaps an already-published headline."""
    norm_cand = re.sub(r"[^a-z0-9]+", "", candidate.lower())
    cand_tok = headline_tokens(candidate)
    for ex in existing_list:
        norm_ex = re.sub(r"[^a-z0-9]+", "", ex.lower())
        if norm_cand and norm_cand == norm_ex:
            return True
        ex_tok = headline_tokens(ex)
        if cand_tok and ex_tok:
            min_len = min(len(cand_tok), len(ex_tok))
            overlap = len(cand_tok & ex_tok) / min_len
            threshold = 0.60 if min_len >= 4 else 0.75
            if overlap >= threshold:
                return True
    return False


def parse_entry_timestamp(entry: Any) -> Optional[datetime]:
    """Parse an RSS/Atom entry timestamp into a timezone-aware UTC datetime."""
    for struct_attr in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed_struct = getattr(entry, struct_attr, None) or entry.get(struct_attr)
        if parsed_struct:
            try:
                epoch = calendar.timegm(parsed_struct)
                return datetime.fromtimestamp(epoch, tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue

    for str_attr in ("published", "updated", "created"):
        raw_date = getattr(entry, str_attr, None) or entry.get(str_attr)
        if raw_date:
            try:
                dt = parsedate_to_datetime(str(raw_date))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except (TypeError, ValueError):
                try:
                    dt = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    return dt.astimezone(timezone.utc)
                except ValueError:
                    continue
    return None


def is_valid_article_url(url: str) -> bool:
    """Verify URL is http/https and points to a specific article path, not a root homepage."""
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    if parsed.path in ("", "/") and not parsed.query:
        return False
    return True


def resolve_live_url(raw_url: str) -> str:
    """Decode Google News RSS redirect URLs to the exact live publisher article URL."""
    url = raw_url.strip()
    if "news.google.com" not in url:
        return url
    try:
        decoded = gnewsdecoder(url, interval=0.5, timeout=REQUEST_TIMEOUT_SECONDS)
        if (
            isinstance(decoded, dict)
            and (decoded.get("status") or decoded.get("success"))
            and decoded.get("decoded_url")
        ):
            candidate = str(decoded["decoded_url"]).strip()
            if is_valid_article_url(candidate):
                return candidate
    except Exception as exc:
        logger.debug("Google News decode fallback for %s: %s", url, exc)
    return url


def infer_source_name(entry: Any, feed_title: str, raw_url: str, live_url: str) -> str:
    """Resolve publisher name from RSS entry metadata or live URL domain."""
    source_obj = entry.get("source")
    if isinstance(source_obj, dict) and source_obj.get("title"):
        return str(source_obj["title"]).strip()[:80]
    title = str(entry.get("title") or "")
    if "news.google.com" in raw_url and " - " in title:
        return title.rsplit(" - ", 1)[-1].strip()[:80]
    if feed_title and "google news" not in feed_title.lower():
        clean_feed = re.sub(r"\s*[-|].*$", "", feed_title).strip()
        if clean_feed:
            return clean_feed[:80]
    match = re.search(r"https?://(?:www\.)?([^/]+)", live_url)
    return (match.group(1) if match else "Financial Wire")[:80]


def extract_clean_text(http_client: httpx.Client, url: str, fallback_summary: str) -> str:
    """Fetch article HTML with a 5s timeout and extract text via trafilatura."""
    if not url:
        return fallback_summary[:MAX_ARTICLE_CHARS]
    try:
        response = http_client.get(url, timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=True)
        if response.status_code == 200 and response.text:
            extracted = trafilatura.extract(
                response.text,
                include_comments=False,
                include_tables=False,
                no_fallback=False,
            )
            if extracted and len(extracted.strip()) >= 120:
                return extracted.strip()[:MAX_ARTICLE_CHARS]
    except Exception as exc:
        logger.debug("Extraction fallback for %s (%s)", url, exc)
    return fallback_summary[:MAX_ARTICLE_CHARS]


def fetch_category_articles(
    category: dict[str, Any],
    http_client: httpx.Client,
    now_utc: datetime,
) -> tuple[list[dict[str, Any]], dict[int, dict[str, str]]]:
    """Fetch up to 8 recent articles and return (prompt_articles, raw_articles_by_id)."""
    feeds: list[str] = category.get("feeds", [])
    primary_cutoff = now_utc - timedelta(hours=PRIMARY_LOOKBACK_HOURS)
    fallback_cutoff = now_utc - timedelta(hours=FALLBACK_LOOKBACK_HOURS)

    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    recent_candidates: list[dict[str, Any]] = []
    extended_candidates: list[dict[str, Any]] = []

    for feed_url in feeds:
        try:
            resp = http_client.get(feed_url, timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=True)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
        except Exception as exc:
            logger.warning("Failed RSS fetch for %s (%s): %s", category["slug"], feed_url, exc)
            continue

        feed_title = str(parsed.feed.get("title", "")).strip()
        for entry in parsed.entries[:20]:
            raw_link = str(entry.get("link") or "").strip()
            raw_title = strip_html(str(entry.get("title") or ""))
            if not raw_link or not raw_title:
                continue

            norm_title = re.sub(r"[^a-z0-9]+", "", raw_title.lower())[:72]
            if raw_link in seen_urls or norm_title in seen_titles:
                continue

            published_dt = parse_entry_timestamp(entry) or now_utc
            if published_dt < fallback_cutoff:
                continue

            seen_urls.add(raw_link)
            seen_titles.add(norm_title)

            summary = strip_html(
                str(entry.get("summary") or entry.get("description") or raw_title)
            )
            item = {
                "raw_title": raw_title,
                "feed_title": feed_title,
                "raw_link": raw_link,
                "published_at": format_utc_iso(published_dt),
                "published_dt": published_dt,
                "summary": summary,
            }
            if published_dt >= primary_cutoff:
                recent_candidates.append(item)
            else:
                extended_candidates.append(item)

    recent_candidates.sort(key=lambda x: x["published_dt"], reverse=True)
    extended_candidates.sort(key=lambda x: x["published_dt"], reverse=True)

    selected = recent_candidates[:MAX_RAW_ARTICLES_PER_CATEGORY]
    if len(selected) < 4:
        needed = MAX_RAW_ARTICLES_PER_CATEGORY - len(selected)
        selected.extend(extended_candidates[:needed])

    prompt_articles: list[dict[str, Any]] = []
    raw_articles_by_id: dict[int, dict[str, str]] = {}

    for item in selected:
        live_url = resolve_live_url(item["raw_link"])
        if not is_valid_article_url(live_url):
            continue
        if any(meta["url"] == live_url for meta in raw_articles_by_id.values()):
            continue

        source_name = infer_source_name(
            {"title": item["raw_title"], "link": item["raw_link"]},
            item["feed_title"],
            item["raw_link"],
            live_url,
        )
        body = extract_clean_text(http_client, live_url, item["summary"])

        article_id = len(prompt_articles)
        raw_articles_by_id[article_id] = {
            "url": live_url,
            "source_name": source_name,
            "published_at": item["published_at"],
        }
        prompt_articles.append(
            {
                "article_id": article_id,
                "raw_title": item["raw_title"],
                "source_name": source_name,
                "published_at": item["published_at"],
                "content": body,
            }
        )

    return prompt_articles, raw_articles_by_id


def is_non_retryable_404(exc: Exception) -> bool:
    """Return True if an exception represents an HTTP 404 / missing model error."""
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status_code == 404:
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in ("404", "not_found", "model_not_found", "is not found for api version")
    )


def call_with_retries(fn: Callable[[], Any], label: str, max_attempts: int = 2) -> Any:
    """Run an LLM call with exponential backoff retries, failing fast on 404s."""
    last_error: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except Exception as exc:
            last_error = exc
            if is_non_retryable_404(exc):
                logger.warning("%s returned 404/NOT_FOUND (%s); failing fast.", label, exc)
                raise
            wait_s = 2**attempt
            logger.warning(
                "%s attempt %d/%d failed: %s. Retrying in %ds...",
                label,
                attempt,
                max_attempts,
                exc,
                wait_s,
            )
            if attempt < max_attempts:
                time.sleep(wait_s)
    assert last_error is not None
    raise last_error


def _to_gemini_contents(messages: list[dict[str, str]]) -> list[genai_types.Content]:
    """Convert [{role, content}] messages into google-genai Content turns."""
    converted: list[genai_types.Content] = []
    for msg in messages:
        role = "model" if msg["role"] == "assistant" else "user"
        converted.append(
            genai_types.Content(
                role=role,
                parts=[genai_types.Part.from_text(text=msg["content"])],
            )
        )
    return converted


def run_llm_text_turn(
    gemini_key: str,
    groq_key: str,
    system_prompt: str,
    messages: list[dict[str, str]],
) -> tuple[str, str]:
    """Run a free-form text conversation turn (Gemini primary, Groq fallback)."""
    if gemini_key:
        try:
            client = genai.Client(api_key=gemini_key)

            def _invoke_gemini() -> str:
                response = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=_to_gemini_contents(messages),
                    config=genai_types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=0.2,
                    ),
                )
                text = (response.text or "").strip()
                if not text:
                    raise ValueError("Empty text response from Gemini")
                return text

            out = call_with_retries(_invoke_gemini, f"Gemini({GEMINI_MODEL})")
            return out, f"gemini:{GEMINI_MODEL}"
        except Exception as exc:
            logger.warning("Gemini text turn failed (%s); falling back to Groq.", exc)

    if groq_key:
        client = Groq(api_key=groq_key)

        def _invoke_groq() -> str:
            completion = client.chat.completions.create(
                model=GROQ_MODEL,
                temperature=0.2,
                messages=[{"role": "system", "content": system_prompt}, *messages],
            )
            text = (completion.choices[0].message.content or "").strip()
            if not text:
                raise ValueError(f"Empty text response from Groq {GROQ_MODEL}")
            return text

        out = call_with_retries(_invoke_groq, f"Groq({GROQ_MODEL})")
        return out, f"groq:{GROQ_MODEL}"

    raise RuntimeError("Neither GEMINI_API_KEY nor GROQ_API_KEY produced a valid text response.")


def run_llm_structured_conversation(
    gemini_key: str,
    groq_key: str,
    system_prompt: str,
    messages: list[dict[str, str]],
    schema_cls: type[T],
    preferred_provider: str = "",
) -> tuple[T, str]:
    """Run a structured JSON conversation turn (Gemini primary, Groq fallback)."""
    use_gemini_first = bool(gemini_key) and not preferred_provider.startswith("groq:")
    if use_gemini_first:
        try:
            client = genai.Client(api_key=gemini_key)

            def _invoke_gemini() -> T:
                response = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=_to_gemini_contents(messages),
                    config=genai_types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=0.2,
                        response_mime_type="application/json",
                        response_schema=schema_cls,
                    ),
                )
                raw_json = response.text
                if not raw_json:
                    raise ValueError("Empty structured response from Gemini")
                return schema_cls.model_validate_json(raw_json)

            parsed = call_with_retries(_invoke_gemini, f"Gemini({GEMINI_MODEL})")
            return parsed, f"gemini:{GEMINI_MODEL}"
        except Exception as exc:
            logger.warning("Gemini structured turn failed (%s); falling back to Groq.", exc)

    if groq_key:
        client = Groq(api_key=groq_key)
        schema_hint = json.dumps(schema_cls.model_json_schema(), separators=(",", ":"))
        augmented_system = (
            f"{system_prompt}\n\n"
            "Respond with a single valid JSON object strictly matching this JSON Schema:\n"
            f"{schema_hint}"
        )

        def _invoke_groq() -> T:
            completion = client.chat.completions.create(
                model=GROQ_MODEL,
                temperature=0.2,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": augmented_system}, *messages],
            )
            content = completion.choices[0].message.content
            if not content:
                raise ValueError(f"Empty structured response from Groq {GROQ_MODEL}")
            return schema_cls.model_validate_json(content)

        try:
            parsed = call_with_retries(_invoke_groq, f"Groq({GROQ_MODEL})")
            return parsed, f"groq:{GROQ_MODEL}"
        except (Exception, ValidationError) as exc:
            logger.warning("Groq model %s failed: %s", GROQ_MODEL, exc)
            raise

    raise RuntimeError("Neither GEMINI_API_KEY nor GROQ_API_KEY produced a valid structured output.")


def select_best_story_for_category(
    category: dict[str, Any],
    prompt_articles: list[dict[str, Any]],
    existing_headlines: list[str],
    existing_urls: set[str],
    raw_articles_by_id: dict[int, dict[str, str]],
    gemini_key: str,
    groq_key: str,
) -> tuple[Optional[StorySelectionLLM], str]:
    """Filter out already-published items and pick the single highest-impact event."""
    fresh_items = [
        item
        for item in prompt_articles
        if canonicalize_source_url(raw_articles_by_id[item["article_id"]]["url"]) not in existing_urls
        and not is_near_duplicate_headline(item["raw_title"], existing_headlines)
    ]
    if not fresh_items:
        return None, ""

    compact_candidates = [
        {
            "article_id": item["article_id"],
            "raw_title": item["raw_title"],
            "source_name": item["source_name"],
            "snippet": item["content"][:320],
        }
        for item in fresh_items[:6]
    ]
    selector_system = (
        "You are an assignment editor at FinPulse24. Select the ONE highest-impact "
        "financial story for retail investors, taxpayers, borrowers, or founders. "
        "Drop listicles/PR fluff. If multiple candidates cover the exact same event, list "
        "their article_ids in merged_article_ids."
    )
    selector_user = (
        f"Category: {category['name']} ({category['desk']})\n"
        f"Candidates:\n{json.dumps(compact_candidates, ensure_ascii=False, separators=(',', ':'))}"
    )
    selection, provider = run_llm_structured_conversation(
        gemini_key=gemini_key,
        groq_key=groq_key,
        system_prompt=selector_system,
        messages=[{"role": "user", "content": selector_user}],
        schema_cls=StorySelectionLLM,
    )
    return selection, provider


def draft_and_verify_article(
    editorial_system_prompt: str,
    category: dict[str, Any],
    source_bundle: list[dict[str, Any]],
    gemini_key: str,
    groq_key: str,
    delay_seconds: float,
) -> tuple[ArticleDraftLLM, str]:
    """Execute the 2-turn auto-approval chain + Step 6 fact-check verification."""
    # Trim source text if combined payload exceeds MAX_PROMPT_CHARS
    trimmed_bundle = [dict(item) for item in source_bundle]
    turn1_user = (
        f"New Topic Assignment for FinPulse24 ({category['desk']} · {category['name']}):\n"
        f"Draft a comprehensive standalone financial news explainer (~750–790 words, hard max 800 words) "
        "based STRICTLY on the verified facts in these scraped sources.\n"
        "Perform Step 1 (Topic analysis), Step 2 (Source fact review), and Step 3 (4-H2 outline planning), "
        "and STOP at Step 4 for outline approval.\n\n"
        f"Scraped Source Material:\n{json.dumps(trimmed_bundle, ensure_ascii=False, separators=(',', ':'))}"
    )
    if len(turn1_user) > MAX_PROMPT_CHARS:
        for item in trimmed_bundle:
            item["content"] = item["content"][:700]
        turn1_user = (
            f"New Topic Assignment for FinPulse24 ({category['desk']} · {category['name']}):\n"
            "Perform Step 1–3 topic analysis and 4-H2 outline planning, and STOP at Step 4.\n\n"
            f"Scraped Source Material:\n{json.dumps(trimmed_bundle, ensure_ascii=False, separators=(',', ':'))}"
        )

    # Turn 1: Topic Analysis & Outline (stops at Step 4)
    messages: list[dict[str, str]] = [{"role": "user", "content": turn1_user}]
    turn1_outline, p1 = run_llm_text_turn(
        gemini_key=gemini_key,
        groq_key=groq_key,
        system_prompt=editorial_system_prompt,
        messages=messages,
    )
    if delay_seconds > 0:
        time.sleep(GROQ_RATE_LIMIT_DELAY if p1.startswith("groq:") else delay_seconds)

    # Turn 2: Auto-Approval & Full Drafting (JSON matching ArticleDraftLLM)
    messages.append({"role": "assistant", "content": turn1_outline})
    messages.append({"role": "user", "content": AUTO_APPROVAL_TURN2_PROMPT})
    draft, p2 = run_llm_structured_conversation(
        gemini_key=gemini_key,
        groq_key=groq_key,
        system_prompt=editorial_system_prompt,
        messages=messages,
        schema_cls=ArticleDraftLLM,
        preferred_provider=p1,
    )
    if delay_seconds > 0:
        time.sleep(GROQ_RATE_LIMIT_DELAY if p2.startswith("groq:") else delay_seconds)

    # Step 6: Fact-Check Verification against scraped source text
    fact_check_system = (
        "You are a strict financial copy editor executing Step 6 Fact-Check Verification. "
        "Compare every number, percentage, rupee figure, date, and named entity in the drafted "
        "article against the scraped source text. Never allow invented statistics or dates. "
        "If every figure and entity is source-supported, set passed=true. Otherwise set passed=false, "
        "list unsupported_claims, and return corrected_article with unsupported figures removed or "
        "qualified strictly to what the source text supports."
    )
    fact_check_user = (
        f"Scraped Source Text:\n{json.dumps(trimmed_bundle, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"Drafted Article JSON:\n{draft.model_dump_json()}"
    )
    verdict, p3 = run_llm_structured_conversation(
        gemini_key=gemini_key,
        groq_key=groq_key,
        system_prompt=fact_check_system,
        messages=[{"role": "user", "content": fact_check_user}],
        schema_cls=FactCheckVerdict,
        preferred_provider=p2,
    )
    if not verdict.passed and verdict.corrected_article is not None:
        logger.info("Applied Step 6 fact-check corrections (%d flags).", len(verdict.unsupported_claims))
        draft = verdict.corrected_article

    # Normalize anchor IDs and meta_title length
    cleaned_sections: list[ArticleSection] = []
    seen_sec_ids: set[str] = set()
    for sec in draft.sections:
        sec_id = make_kebab_id(sec.id or sec.heading)
        if sec_id in seen_sec_ids:
            sec_id = f"{sec_id}-{len(seen_sec_ids) + 1}"
        seen_sec_ids.add(sec_id)
        cleaned_sections.append(
            ArticleSection(
                id=sec_id,
                heading=sec.heading.strip(),
                paragraphs=[p.strip() for p in sec.paragraphs if p and p.strip()],
                bullets=[b.strip() for b in sec.bullets if b and b.strip()] if sec.bullets else None,
                table=sec.table,
            )
        )
    draft.sections = cleaned_sections
    draft.meta_title = trim_meta_title(draft.meta_title)
    return draft, p3


def load_category_archive(slug: str) -> list[dict[str, Any]]:
    """Read existing articles array from data/feeds/<slug>.json without losing history."""
    path = FEEDS_DIR / f"{slug}.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        articles = data.get("articles", [])
        return articles if isinstance(articles, list) else []
    except Exception as exc:
        logger.warning("Could not read existing archive %s: %s", path.name, exc)
        return []


def collect_global_seen(categories: list[dict[str, Any]]) -> tuple[list[str], set[str]]:
    """Collect existing headlines, meta titles, and canonical URLs across all 24 feeds."""
    headlines: list[str] = []
    urls: set[str] = set()
    for cat in categories:
        for art in load_category_archive(cat["slug"]):
            hl = art.get("headline") or art.get("title")
            if hl:
                headlines.append(str(hl))
            mt = art.get("meta_title")
            if mt:
                headlines.append(str(mt))
            if art.get("source_url"):
                urls.add(canonicalize_source_url(str(art["source_url"])))
            for add in art.get("additional_sources") or []:
                if isinstance(add, dict) and add.get("url"):
                    urls.add(canonicalize_source_url(str(add["url"])))
    return headlines, urls


def build_desk_rotation(categories: list[dict[str, Any]], now_utc: datetime) -> list[str]:
    """Return desk_ids ordered for this 12h edition so all 4 desks rotate fairly."""
    desk_ids = list(dict.fromkeys(cat["desk_id"] for cat in categories))
    dt_ist = now_utc.astimezone(IST_ZONE)
    edition_slot = dt_ist.toordinal() * 2 + (1 if dt_ist.hour >= 15 else 0)
    offset = edition_slot % len(desk_ids)
    return desk_ids[offset:] + desk_ids[:offset]


def synthesize_macro_pulse(
    category_feeds: list[CategoryFeedFile],
    gemini_key: str,
    groq_key: str,
) -> tuple[MacroPulseResponse, str]:
    """Synthesize the compact top-1 digest across all categories into data/pulse.json."""
    digest: list[dict[str, str]] = []
    for feed in category_feeds:
        if not feed.articles:
            continue
        top = feed.articles[0]
        headline = str(top.get("headline") or top.get("title") or "").strip()
        if not headline:
            continue
        tldr = top.get("tldr") or []
        impact = str(top.get("wallet_impact") or (tldr[0] if tldr else "")).strip()
        sentiment_val = str(top.get("sentiment") or "Neutral")
        digest.append(
            {
                "category": feed.name,
                "desk": feed.desk,
                "headline": headline,
                "sentiment": sentiment_val,
                "wallet_impact": impact,
            }
        )

    system_prompt = (
        "You are the Chief Macro Strategist at FinPulse24. Synthesize the top curated stories "
        "across all 4 finance desks (Markets Desk, Tax & Wealth Desk, Macro & Banking Desk, Tools Desk) "
        "into a 12-Hour Macro Pulse executive brief.\n"
        "- Produce one crisp executive headline.\n"
        "- Extract 3 to 5 key_metrics (label, value, optional delta) grounded strictly in numbers "
        "present in the digest (e.g., Nifty 50, Monthly SIP, USD/INR, PPF, Repo Rate). For Repo Rate, "
        "use two-decimal format (e.g., 6.00%) and set delta to the latest single MPC decision (e.g., +50 bps · Dec 2026) rather than a cumulative cycle total.\n"
        "- Produce exactly 3 cross-category key_takeaways (title, crisp 2-line summary, desk, sentiment).\n"
        "- STRICT CURRENCY RULE: Always use ₹ for Indian Rupees (never 'Rs' or 'Rs.')."
    )
    user_prompt = (
        "Curated Category Digest (Top Story per Beat):\n"
        f"{json.dumps(digest, ensure_ascii=False, separators=(',', ':'))}"
    )
    return run_llm_structured_conversation(
        gemini_key=gemini_key,
        groq_key=groq_key,
        system_prompt=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
        schema_cls=MacroPulseResponse,
    )


def load_existing_feeds() -> list[CategoryFeedFile]:
    """Load all category JSON files from data/feeds/ for Macro Pulse totals."""
    feeds: list[CategoryFeedFile] = []
    if not FEEDS_DIR.exists():
        return feeds
    for path in sorted(FEEDS_DIR.glob("*.json")):
        try:
            feeds.append(CategoryFeedFile.model_validate_json(path.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning("Skipping unreadable feed file %s: %s", path.name, exc)
    return feeds


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the FinPulse24 4-stories/day pipeline.")
    parser.add_argument(
        "--test",
        action="store_true",
        help="Publish 1 story from the first eligible desk for fast local verification.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_RATE_LIMIT_DELAY,
        help="Seconds to sleep between Gemini calls (default: 2.5; Groq uses min 5.0s).",
    )
    args = parser.parse_args()

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not gemini_key and not groq_key:
        logger.error("Missing API keys: set GEMINI_API_KEY and/or GROQ_API_KEY.")
        return 1

    editorial_system_prompt = load_verbatim_editorial_rules()
    config = json.loads(CATEGORIES_PATH.read_text(encoding="utf-8"))
    categories: list[dict[str, Any]] = config["categories"]

    FEEDS_DIR.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(timezone.utc)
    target_stories = 1 if args.test else STORIES_PER_RUN

    ordered_desks = build_desk_rotation(categories, now_utc)
    existing_headlines, existing_urls = collect_global_seen(categories)
    published_count = 0
    published_desks: set[str] = set()
    updated_feed_paths: list[Path] = []
    last_provider_used = ""

    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml, text/html"}

    with httpx.Client(headers=headers, timeout=REQUEST_TIMEOUT_SECONDS) as http_client:
        # Pass 1 rotates desks to distribute stories evenly; Pass 2 fills remaining quota if needed
        candidate_categories: list[dict[str, Any]] = []
        for desk_id in ordered_desks:
            desk_cats = [c for c in categories if c["desk_id"] == desk_id]
            if desk_cats:
                candidate_categories.append(desk_cats[0])
        for desk_id in ordered_desks:
            for c in categories:
                if c["desk_id"] == desk_id and c not in candidate_categories:
                    candidate_categories.append(c)

        if args.test:
            candidate_categories = candidate_categories[:4]

        for category in candidate_categories:
            if published_count >= target_stories:
                break
            if category["desk_id"] in published_desks and len(published_desks) < len(ordered_desks):
                # Prefer a fresh desk first; we only revisit a desk if all others failed
                continue

            slug = category["slug"]
            logger.info("Evaluating category for standalone story: %s", slug)
            try:
                prompt_articles, raw_articles_by_id = fetch_category_articles(
                    category, http_client, now_utc
                )
                if not prompt_articles:
                    continue

                selection, sel_provider = select_best_story_for_category(
                    category=category,
                    prompt_articles=prompt_articles,
                    existing_headlines=existing_headlines,
                    existing_urls=existing_urls,
                    raw_articles_by_id=raw_articles_by_id,
                    gemini_key=gemini_key,
                    groq_key=groq_key,
                )
                if not selection:
                    continue
                last_provider_used = sel_provider
                if args.delay > 0:
                    time.sleep(
                        GROQ_RATE_LIMIT_DELAY if sel_provider.startswith("groq:") else args.delay
                    )

                primary_meta = raw_articles_by_id.get(selection.primary_article_id)
                if not primary_meta or not is_valid_article_url(primary_meta["url"]):
                    continue
                canonical_primary_url = canonicalize_source_url(primary_meta["url"])
                if canonical_primary_url in existing_urls:
                    logger.info("Skipping globally duplicate source URL in %s: %s", slug, primary_meta["url"])
                    continue

                source_bundle = [
                    item
                    for item in prompt_articles
                    if item["article_id"] == selection.primary_article_id
                    or item["article_id"] in selection.merged_article_ids
                ]
                additional_sources: list[AdditionalSource] = []
                for mid in selection.merged_article_ids:
                    if mid == selection.primary_article_id:
                        continue
                    m_meta = raw_articles_by_id.get(mid)
                    if m_meta and is_valid_article_url(m_meta["url"]) and m_meta["url"] != primary_meta["url"]:
                        additional_sources.append(
                            AdditionalSource(name=m_meta["source_name"], url=m_meta["url"])
                        )

                draft, draft_provider = draft_and_verify_article(
                    editorial_system_prompt=editorial_system_prompt,
                    category=category,
                    source_bundle=source_bundle,
                    gemini_key=gemini_key,
                    groq_key=groq_key,
                    delay_seconds=args.delay,
                )
                last_provider_used = draft_provider

                existing_archive = load_category_archive(slug)
                existing_slugs = {str(a.get("slug", "")) for a in existing_archive}

                if (
                    is_near_duplicate_headline(draft.headline, existing_headlines)
                    or is_near_duplicate_headline(draft.meta_title, existing_headlines)
                ):
                    logger.info("Skipping globally duplicate event in %s: %s", slug, draft.headline)
                    continue

                article_slug = make_permanent_article_slug(draft.headline, now_utc)
                if article_slug in existing_slugs:
                    article_slug = f"{article_slug}-{len(existing_archive) + 1}"

                published_iso = normalize_published_at(
                    primary_meta.get("published_at"), format_utc_iso(now_utc)
                )
                end_stamp = format_utc_iso(datetime.now(timezone.utc))

                final_article = ArticleSchema(
                    slug=article_slug,
                    category_slug=slug,
                    edition=format_ist_edition(now_utc),
                    headline=draft.headline.strip(),
                    meta_title=trim_meta_title(draft.meta_title),
                    meta_description=draft.tldr[0],
                    primary_keyword=draft.primary_keyword.strip(),
                    source_name=primary_meta["source_name"],
                    source_url=primary_meta["url"],
                    additional_sources=additional_sources or None,
                    published_at=published_iso,
                    sentiment=draft.sentiment,
                    reading_time_mins=compute_reading_time(draft.intro, draft.sections),
                    tldr=draft.tldr,
                    intro=draft.intro.strip(),
                    sections=draft.sections,
                )

                merged_articles = [final_article.model_dump(exclude_none=True), *existing_archive]
                feed_file = CategoryFeedFile(
                    slug=slug,
                    name=category["name"],
                    desk=category["desk"],
                    desk_id=category["desk_id"],
                    description=category["description"],
                    updated_at=end_stamp,
                    generated_at=end_stamp,
                    provider_used=draft_provider,
                    article_count=len(merged_articles),
                    articles=merged_articles,
                )
                out_path = FEEDS_DIR / f"{slug}.json"
                out_path.write_text(feed_file.model_dump_json(indent=2), encoding="utf-8")
                updated_feed_paths.append(out_path)

                existing_headlines.append(final_article.headline)
                existing_headlines.append(final_article.meta_title)
                existing_urls.add(canonical_primary_url)
                for add_src in additional_sources:
                    existing_urls.add(canonicalize_source_url(add_src.url))
                published_desks.add(category["desk_id"])
                published_count += 1
                logger.info(
                    "Published standalone story [%d/%d] %s/%s via %s",
                    published_count,
                    target_stories,
                    slug,
                    article_slug,
                    draft_provider,
                )
            except Exception as exc:
                logger.error("Category %s failed during story drafting: %s", slug, exc)

    if last_provider_used.startswith("groq:"):
        time.sleep(GROQ_RATE_LIMIT_DELAY)

    all_feeds = load_existing_feeds()
    if not all_feeds:
        logger.error("No category feeds available to synthesize 12-Hour Macro Pulse.")
        return 1

    try:
        pulse_resp, pulse_provider = synthesize_macro_pulse(
            category_feeds=all_feeds,
            gemini_key=gemini_key,
            groq_key=groq_key,
        )
        end_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for fpath in updated_feed_paths:
            fobj = CategoryFeedFile.model_validate_json(fpath.read_text(encoding="utf-8"))
            fobj.updated_at = end_iso
            fobj.generated_at = end_iso
            fpath.write_text(fobj.model_dump_json(indent=2), encoding="utf-8")

        pulse_file = MacroPulseFile(
            generated_at=end_iso,
            provider_used=pulse_provider,
            categories_covered=len(all_feeds),
            total_articles=sum(feed.article_count for feed in all_feeds),
            headline=pulse_resp.headline.strip(),
            key_metrics=pulse_resp.key_metrics,
            key_takeaways=pulse_resp.key_takeaways,
        )
        PULSE_PATH.write_text(pulse_file.model_dump_json(indent=2), encoding="utf-8")
        logger.info("Updated 12-Hour Macro Pulse (%s) via %s", end_iso, pulse_provider)
    except Exception as exc:
        logger.error("Failed to generate 12-Hour Macro Pulse: %s", exc)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
