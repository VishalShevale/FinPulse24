"""FinPulse24 ETL + AI Curation Pipeline.

Fetches RSS feeds across 24 finance categories, decodes Google News RSS links
to exact live publisher URLs, extracts clean article text via trafilatura
(with RSS summary fallback), curates top 4 high-signal items per category via
Gemini 2.5 Flash (with Groq fallback) using deterministic article_id URL
mapping, and synthesizes a cross-category 12-Hour Macro Pulse into data/pulse.json.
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

GEMINI_MODEL = "gemini-2.5-flash"
GROQ_MODELS = ("llama-3.3-70b-versatile", "openai/gpt-oss-120b")

REQUEST_TIMEOUT_SECONDS = 5.0
MAX_RAW_ARTICLES_PER_CATEGORY = 12
PRIMARY_LOOKBACK_HOURS = 24
FALLBACK_LOOKBACK_HOURS = 48
DEFAULT_RATE_LIMIT_DELAY = 2.0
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
    """Fetch article HTML with a 5s timeout and extract text via trafilatura."""
    if not url:
        return fallback_summary[:1800]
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
                return extracted.strip()[:2200]
    except Exception as exc:
        logger.debug("Extraction fallback for %s (%s)", url, exc)
    return fallback_summary[:1800]


def fetch_category_articles(
    category: dict[str, Any],
    http_client: httpx.Client,
    now_utc: datetime,
) -> tuple[list[dict[str, Any]], dict[int, dict[str, str]]]:
    """Fetch up to 12 recent articles and return (prompt_articles, raw_articles_by_id)."""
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
                "published_at": published_dt.isoformat().replace("+00:00", "Z"),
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


def call_with_retries(fn: Callable[[], T], label: str, max_attempts: int = 2) -> T:
    """Run an LLM call with exponential backoff retries."""
    last_error: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except Exception as exc:
            last_error = exc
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
    """Generate validated structured output using Groq fallback models."""
    client = Groq(api_key=api_key)
    schema_hint = json.dumps(schema_cls.model_json_schema(), indent=2)
    augmented_system = (
        f"{system_prompt}\n\n"
        "You MUST respond with a single valid JSON object strictly matching this JSON Schema:\n"
        f"{schema_hint}"
    )

    last_exc: Optional[Exception] = None
    for model_name in GROQ_MODELS:
        try:
            def _invoke(model: str = model_name) -> T:
                completion = client.chat.completions.create(
                    model=model,
                    temperature=0.2,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": augmented_system},
                        {"role": "user", "content": user_prompt},
                    ],
                )
                content = completion.choices[0].message.content
                if not content:
                    raise ValueError(f"Empty response from Groq {model}")
                return schema_cls.model_validate_json(content)

            parsed = call_with_retries(_invoke, f"Groq({model_name})")
            return parsed, f"groq:{model_name}"
        except (Exception, ValidationError) as exc:
            last_exc = exc
            logger.warning("Groq model %s failed: %s", model_name, exc)

    assert last_exc is not None
    raise last_exc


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
    user_prompt = (
        f"Category: {category['name']} (Desk: {category['desk']})\n"
        f"Scope: {category['description']}\n\n"
        f"Raw Articles JSON:\n{json.dumps(prompt_articles, ensure_ascii=False)}"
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
                published_at=meta["published_at"],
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
            "stories": [
                {
                    "title": art.title,
                    "tldr": art.tldr,
                    "sentiment": art.sentiment.value,
                    "wallet_impact": art.wallet_impact,
                }
                for art in feed.articles[:2]
            ],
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
    user_prompt = f"Curated Category Digest:\n{json.dumps(digest, ensure_ascii=False)}"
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
        help="Seconds to sleep between category LLM calls (default: 2.0).",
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
    now_iso = now_utc.isoformat().replace("+00:00", "Z")

    updated_feeds: list[CategoryFeedFile] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml, text/html"}

    with httpx.Client(headers=headers, timeout=REQUEST_TIMEOUT_SECONDS) as http_client:
        for idx, category in enumerate(categories, start=1):
            slug = category["slug"]
            logger.info("[%d/%d] Processing category: %s", idx, len(categories), slug)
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
                    generated_at=now_iso,
                    provider_used=provider_used,
                    article_count=len(curated_articles),
                    articles=curated_articles,
                )
                out_path = FEEDS_DIR / f"{slug}.json"
                out_path.write_text(feed_file.model_dump_json(indent=2), encoding="utf-8")
                updated_feeds.append(feed_file)
                logger.info(
                    "Saved %d curated articles to %s via %s",
                    len(curated_articles),
                    out_path.name,
                    provider_used,
                )
            except Exception as exc:
                logger.error("Category %s failed and was skipped: %s", slug, exc)

            if idx < len(categories) and args.delay > 0:
                time.sleep(args.delay)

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
        pulse_file = MacroPulseFile(
            generated_at=now_iso,
            provider_used=pulse_provider,
            categories_covered=len(pulse_source_feeds),
            total_articles=sum(feed.article_count for feed in pulse_source_feeds),
            headline=normalize_rupee_text(pulse_resp.headline),
            key_metrics=pulse_resp.key_metrics,
            key_takeaways=pulse_resp.key_takeaways,
        )
        PULSE_PATH.write_text(pulse_file.model_dump_json(indent=2), encoding="utf-8")
        logger.info("Updated 12-Hour Macro Pulse via %s", pulse_provider)
    except Exception as exc:
        logger.error("Failed to generate 12-Hour Macro Pulse: %s", exc)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
