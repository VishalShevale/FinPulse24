"""FinPulse24 ETL + AI Curation Pipeline.

Fetches RSS feeds across 24 finance categories, decodes Google News RSS links
to exact live publisher URLs, extracts clean article text via trafilatura
(with RSS summary fallback), curates top 4 high-signal items per category via
Gemini 3.5 Flash-Lite (with Groq openai/gpt-oss-120b fallback) using
deterministic article_id URL mapping, and synthesizes a cross-category
12-Hour Macro Pulse into data/pulse.json.
"""

from __future__ import annotations

import argparse
import calendar
import html
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import urlparse

import feedparser
import httpx
import trafilatura
from google import genai
from google.genai import types as genai_types
from googlenewsdecoder import gnewsdecoder
from groq import Groq
from pydantic import BaseModel, ValidationError

from schemas import (
    CategoryCurationResponse,
    CategoryFeedFile,
    CuratedArticle,
    MacroPulseFile,
    MacroPulseResponse,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
FEEDS_DIR = DATA_DIR / "feeds"
CATEGORIES_PATH = DATA_DIR / "categories.json"
PULSE_PATH = DATA_DIR / "pulse.json"

GEMINI_MODEL = "gemini-3.5-flash-lite"
GROQ_MODEL = "openai/gpt-oss-120b"

REQUEST_TIMEOUT_SECONDS = 5.0
MAX_RAW_ARTICLES_PER_CATEGORY = 8
MAX_ARTICLE_CHARS = 600
MAX_CATEGORY_PROMPT_CHARS = 14000
PRIMARY_LOOKBACK_HOURS = 24
FALLBACK_LOOKBACK_HOURS = 48
DEFAULT_RATE_LIMIT_DELAY = 2.5
GROQ_RATE_LIMIT_DELAY = 5.0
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


def strip_html(raw_text: str) -> str:
    """Strip HTML tags and normalize whitespace for fallback RSS descriptions."""
    if not raw_text:
        return ""
    unescaped = html.unescape(raw_text)
    no_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return re.sub(r"\s+", " ", no_tags).strip()


def normalize_rupee_text(text: str) -> str:
    """Normalize any residual 'Rs.' / 'Rs ' currency prefixes to '₹'."""
    if not text:
        return text
    return re.sub(r"\bRs\.?\s*(?=\d)", "₹", text)


def format_utc_iso(dt: datetime) -> str:
    """Format a datetime as an ISO-8601 UTC string (YYYY-MM-DDTHH:MM:SSZ)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_published_at(raw_ts: Optional[str], fallback_iso: str) -> str:
    """Normalize an article timestamp to YYYY-MM-DDTHH:MM:SSZ UTC, falling back if invalid."""
    if raw_ts:
        try:
            dt = datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00"))
            return format_utc_iso(dt)
        except ValueError:
            pass
    return fallback_iso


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
    # Reject root homepages like https://economictimes.indiatimes.com or https://www.rbi.org.in/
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
    """Fetch article HTML with a 5s timeout and extract text capped at 600 chars."""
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
        for entry in parsed.entries[:25]:
            raw_link = str(entry.get("link") or "").strip()
            raw_title = strip_html(str(entry.get("title") or ""))
            if not raw_link or not raw_title:
                continue

            norm_title = re.sub(r"[^a-z0-9]+", "", raw_title.lower())[:72]
            if raw_link in seen_urls or norm_title in seen_titles:
                continue

            published_dt = parse_entry_timestamp(entry)
            if published_dt is None:
                published_dt = now_utc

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

    for idx, item in enumerate(selected):
        live_url = resolve_live_url(item["raw_link"])
        if not is_valid_article_url(live_url):
            logger.debug("Skipping non-article URL %s", live_url)
            continue

        # Deduplicate again after decoding in case two feeds pointed to the same URL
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


def call_with_retries(fn: Callable[[], T], label: str, max_attempts: int = 2) -> T:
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


def generate_structured_gemini(
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    schema_cls: type[T],
) -> tuple[T, str]:
    """Generate validated structured output using Google Gemini."""
    client = genai.Client(api_key=api_key)

    def _invoke() -> T:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=user_prompt,
            config=genai_types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
                response_mime_type="application/json",
                response_schema=schema_cls,
            ),
        )
        raw_json = response.text
        if not raw_json:
            raise ValueError("Empty response from Gemini")
        return schema_cls.model_validate_json(raw_json)

    parsed = call_with_retries(_invoke, f"Gemini({GEMINI_MODEL})")
    return parsed, f"gemini:{GEMINI_MODEL}"


def generate_structured_groq(
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    schema_cls: type[T],
) -> tuple[T, str]:
    """Generate validated structured output using Groq openai/gpt-oss-120b fallback."""
    client = Groq(api_key=api_key)
    schema_hint = json.dumps(schema_cls.model_json_schema(), separators=(",", ":"))
    augmented_system = (
        f"{system_prompt}\n\n"
        "Respond with a single valid JSON object strictly matching this JSON Schema:\n"
        f"{schema_hint}"
    )

    def _invoke() -> T:
        completion = client.chat.completions.create(
            model=GROQ_MODEL,
            temperature=0.2,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": augmented_system},
                {"role": "user", "content": user_prompt},
            ],
        )
        content = completion.choices[0].message.content
        if not content:
            raise ValueError(f"Empty response from Groq {GROQ_MODEL}")
        return schema_cls.model_validate_json(content)

    try:
        parsed = call_with_retries(_invoke, f"Groq({GROQ_MODEL})")
        return parsed, f"groq:{GROQ_MODEL}"
    except (Exception, ValidationError) as exc:
        logger.warning("Groq model %s failed: %s", GROQ_MODEL, exc)
        raise


def run_llm_structured(
    gemini_key: str,
    groq_key: str,
    system_prompt: str,
    user_prompt: str,
    schema_cls: type[T],
) -> tuple[T, str]:
    """Try Gemini primary, then automatically fall back to Groq."""
    if gemini_key:
        try:
            return generate_structured_gemini(gemini_key, system_prompt, user_prompt, schema_cls)
        except Exception as exc:
            logger.warning("Gemini failed (%s); falling back to Groq.", exc)

    if groq_key:
        return generate_structured_groq(groq_key, system_prompt, user_prompt, schema_cls)

    raise RuntimeError("Neither GEMINI_API_KEY nor GROQ_API_KEY produced a valid response.")


def curate_category(
    category: dict[str, Any],
    prompt_articles: list[dict[str, Any]],
    raw_articles_by_id: dict[int, dict[str, str]],
    gemini_key: str,
    groq_key: str,
) -> tuple[list[CuratedArticle], str]:
    """Curate up to 4 articles and deterministically map source_article_id -> live URL."""
    system_prompt = (
        "You are a senior institutional financial editor for FinPulse24, serving Indian and "
        "global retail investors, taxpayers, and borrowers. "
        "Given raw finance articles (each identified by an integer article_id):\n"
        "1. Deduplicate stories covering the same event.\n"
        "2. Drop PR fluff, sponsored content, stock tips clickbait, and trivial noise.\n"
        "3. Select the TOP 4 highest-signal developments (or fewer if fewer than 4 quality "
        "stories exist).\n"
        "4. Return the exact integer source_article_id corresponding to the chosen input item.\n"
        "5. Rewrite each headline to be crisp, factual, and non-clickbait.\n"
        "6. Write exactly 3 concise TL;DR bullet points backed by facts/numbers from the text.\n"
        "7. Write a 1-sentence 'wallet_impact' explaining the direct impact on a retail "
        "investor, earner, or borrower.\n"
        "8. Classify sentiment strictly as one of: Bullish, Bearish, Policy Shift, Actionable, Neutral.\n"
        "9. STRICT CURRENCY RULE: Always format Indian Rupee amounts using the ₹ symbol "
        "(e.g., ₹25,600 Cr, ₹2 Lakh, ₹1.25 Lakh). NEVER write 'Rs' or 'Rs.'."
    )
    trimmed_articles = list(prompt_articles)

    def _build_user_prompt(items: list[dict[str, Any]]) -> str:
        return (
            f"Category: {category['name']} (Desk: {category['desk']})\n"
            f"Scope: {category['description']}\n\n"
            f"Raw Articles JSON:\n{json.dumps(items, ensure_ascii=False, separators=(',', ':'))}"
        )

    user_prompt = _build_user_prompt(trimmed_articles)
    while (
        len(system_prompt) + len(user_prompt) > MAX_CATEGORY_PROMPT_CHARS
        and len(trimmed_articles) > 1
    ):
        trimmed_articles.pop()
        user_prompt = _build_user_prompt(trimmed_articles)

    if len(trimmed_articles) < len(prompt_articles):
        logger.info(
            "Trimmed %s payload from %d to %d articles (%d chars) to stay within token budget.",
            category["slug"],
            len(prompt_articles),
            len(trimmed_articles),
            len(user_prompt),
        )
    llm_resp, provider_used = run_llm_structured(
        gemini_key=gemini_key,
        groq_key=groq_key,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        schema_cls=CategoryCurationResponse,
    )

    curated_articles: list[CuratedArticle] = []
    used_ids: set[int] = set()
    fallback_iso = format_utc_iso(datetime.now(timezone.utc))
    for item in llm_resp.articles:
        if item.source_article_id in used_ids:
            continue
        meta = raw_articles_by_id.get(item.source_article_id)
        if not meta:
            logger.warning(
                "Skipping item with invalid source_article_id=%s in %s",
                item.source_article_id,
                category["slug"],
            )
            continue

        live_url = meta["url"]
        if not is_valid_article_url(live_url):
            logger.warning(
                "Skipping item with invalid/root source_url=%s in %s",
                live_url,
                category["slug"],
            )
            continue

        used_ids.add(item.source_article_id)
        curated_articles.append(
            CuratedArticle(
                title=normalize_rupee_text(item.title),
                tldr=[normalize_rupee_text(b) for b in item.tldr],
                wallet_impact=normalize_rupee_text(item.wallet_impact),
                sentiment=item.sentiment,
                source_name=meta["source_name"],
                source_url=live_url,
                published_at=normalize_published_at(meta.get("published_at"), fallback_iso),
            )
        )

    return curated_articles, provider_used


def synthesize_macro_pulse(
    category_feeds: list[CategoryFeedFile],
    gemini_key: str,
    groq_key: str,
) -> tuple[MacroPulseResponse, str]:
    """Synthesize the top 3 cross-category developments & key metrics into 12-Hour Macro Pulse."""
    digest = [
        {
            "category": feed.name,
            "desk": feed.desk,
            "headline": feed.articles[0].title,
            "sentiment": feed.articles[0].sentiment.value,
            "wallet_impact": feed.articles[0].wallet_impact,
        }
        for feed in category_feeds
        if feed.articles
    ]
    system_prompt = (
        "You are the Chief Macro Strategist at FinPulse24. Synthesize the top curated stories "
        "across all 4 finance desks (Markets Desk, Tax & Wealth Desk, Macro & Banking Desk, Tools Desk) "
        "into a 12-Hour Macro Pulse executive brief.\n"
        "- Produce one crisp executive headline.\n"
        "- Extract 3 to 5 key_metrics (label, value, optional delta) grounded strictly in numbers "
        "present in the digest (e.g., Nifty 50, Monthly SIP, USD/INR, PPF, Repo Rate).\n"
        "- Produce exactly 3 cross-category key_takeaways (title, crisp 2-line summary, desk, sentiment).\n"
        "- STRICT CURRENCY RULE: Always use ₹ for Indian Rupees (never 'Rs' or 'Rs.')."
    )
    user_prompt = (
        "Curated Category Digest (Top Story per Beat):\n"
        f"{json.dumps(digest, ensure_ascii=False, separators=(',', ':'))}"
    )
    return run_llm_structured(
        gemini_key=gemini_key,
        groq_key=groq_key,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        schema_cls=MacroPulseResponse,
    )


def load_existing_feeds() -> list[CategoryFeedFile]:
    """Load existing category JSON files for accurate macro pulse totals."""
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
    parser = argparse.ArgumentParser(description="Run the FinPulse24 ETL + AI curation pipeline.")
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run only the first 3 categories for fast local verification.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_RATE_LIMIT_DELAY,
        help="Seconds to sleep between Gemini category LLM calls (default: 2.5; Groq uses min 5.0s).",
    )
    args = parser.parse_args()

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not gemini_key and not groq_key:
        logger.error("Missing API keys: set GEMINI_API_KEY and/or GROQ_API_KEY.")
        return 1

    config = json.loads(CATEGORIES_PATH.read_text(encoding="utf-8"))
    categories: list[dict[str, Any]] = config["categories"]
    if args.test:
        categories = categories[:3]
        logger.info("Running in --test mode (%d categories).", len(categories))

    FEEDS_DIR.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(timezone.utc)
    now_iso = format_utc_iso(now_utc)

    updated_feeds: list[CategoryFeedFile] = []
    updated_feed_paths: list[Path] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml, text/html"}

    with httpx.Client(headers=headers, timeout=REQUEST_TIMEOUT_SECONDS) as http_client:
        last_provider_used = ""
        for idx, category in enumerate(categories, start=1):
            slug = category["slug"]
            logger.info("[%d/%d] Processing category: %s", idx, len(categories), slug)
            provider_used = ""
            try:
                prompt_articles, raw_articles_by_id = fetch_category_articles(
                    category, http_client, now_utc
                )
                if not prompt_articles:
                    logger.warning("No recent articles found for %s; keeping existing feed.", slug)
                    continue

                curated_articles, provider_used = curate_category(
                    category=category,
                    prompt_articles=prompt_articles,
                    raw_articles_by_id=raw_articles_by_id,
                    gemini_key=gemini_key,
                    groq_key=groq_key,
                )
                last_provider_used = provider_used
                if not curated_articles:
                    logger.warning(
                        "No articles passed URL/ID validation for %s; keeping existing feed.", slug
                    )
                    continue

                feed_file = CategoryFeedFile(
                    slug=slug,
                    name=category["name"],
                    desk=category["desk"],
                    desk_id=category["desk_id"],
                    description=category["description"],
                    updated_at=now_iso,
                    generated_at=now_iso,
                    provider_used=provider_used,
                    article_count=len(curated_articles),
                    articles=curated_articles,
                )
                out_path = FEEDS_DIR / f"{slug}.json"
                out_path.write_text(feed_file.model_dump_json(indent=2), encoding="utf-8")
                updated_feeds.append(feed_file)
                updated_feed_paths.append(out_path)
                logger.info(
                    "Saved %d curated articles to %s via %s",
                    len(curated_articles),
                    out_path.name,
                    provider_used,
                )
            except Exception as exc:
                logger.error("Category %s failed and was skipped: %s", slug, exc)

            if idx < len(categories):
                sleep_seconds = (
                    max(args.delay, GROQ_RATE_LIMIT_DELAY)
                    if provider_used.startswith("groq:")
                    else args.delay
                )
                if sleep_seconds > 0:
                    time.sleep(sleep_seconds)

        if last_provider_used.startswith("groq:"):
            time.sleep(GROQ_RATE_LIMIT_DELAY)

    all_feeds = load_existing_feeds()
    pulse_source_feeds = all_feeds if all_feeds else updated_feeds
    if not pulse_source_feeds:
        logger.error("No category feeds available to synthesize 12-Hour Macro Pulse.")
        return 1

    try:
        pulse_resp, pulse_provider = synthesize_macro_pulse(
            category_feeds=pulse_source_feeds,
            gemini_key=gemini_key,
            groq_key=groq_key,
        )
        end_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for feed_obj, feed_path in zip(updated_feeds, updated_feed_paths):
            feed_obj.updated_at = end_iso
            feed_obj.generated_at = end_iso
            feed_path.write_text(feed_obj.model_dump_json(indent=2), encoding="utf-8")

        pulse_file = MacroPulseFile(
            generated_at=end_iso,
            provider_used=pulse_provider,
            categories_covered=len(pulse_source_feeds),
            total_articles=sum(feed.article_count for feed in pulse_source_feeds),
            headline=normalize_rupee_text(pulse_resp.headline),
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
