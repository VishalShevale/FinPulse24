"""Pydantic schemas for FinPulse24 4-stories/day AEO+SEO articles and Macro Pulse."""

from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator


class Sentiment(str, Enum):
    """Market or personal-finance signal classification."""

    BULLISH = "Bullish"
    BEARISH = "Bearish"
    POLICY_SHIFT = "Policy Shift"
    ACTIONABLE = "Actionable"
    NEUTRAL = "Neutral"


class AdditionalSource(BaseModel):
    """Secondary corroborating publisher source merged into the same story."""

    name: str = Field(..., min_length=2, max_length=80)
    url: str = Field(..., min_length=8)


class ArticleTable(BaseModel):
    """Optional structured comparison or breakdown table inside a section."""

    headers: List[str] = Field(..., min_length=2, max_length=6)
    rows: List[List[str]] = Field(..., min_length=1, max_length=12)


class ArticleSection(BaseModel):
    """Single H2 section within a standalone news analysis article."""

    id: str = Field(
        ...,
        min_length=2,
        max_length=80,
        description="Clean kebab-case anchor id derived from heading.",
    )
    heading: str = Field(..., min_length=6, max_length=140)
    paragraphs: List[str] = Field(default_factory=list)
    bullets: Optional[List[str]] = None
    table: Optional[ArticleTable] = None


class ArticleDraftLLM(BaseModel):
    """Turn 2 structured JSON draft output returned by the LLM."""

    headline: str = Field(..., min_length=12, max_length=180)
    meta_title: str = Field(..., min_length=12, max_length=60)
    primary_keyword: str = Field(..., min_length=3, max_length=80)
    sentiment: Sentiment
    tldr: List[str] = Field(..., min_length=3, max_length=3)
    intro: str = Field(..., min_length=40, max_length=900)
    sections: List[ArticleSection] = Field(..., min_length=4, max_length=4)

    @field_validator("tldr")
    @classmethod
    def validate_tldr_items(cls, items: List[str]) -> List[str]:
        cleaned = [item.strip() for item in items if item and item.strip()]
        if len(cleaned) != 3:
            raise ValueError("tldr must contain exactly 3 non-empty bullet points")
        return cleaned


class StorySelectionLLM(BaseModel):
    """Selects the single highest-impact event and optional duplicate outlets to merge."""

    primary_article_id: int = Field(..., ge=0)
    merged_article_ids: List[int] = Field(default_factory=list)
    impact_score: int = Field(..., ge=1, le=10)
    reason: str = Field(..., min_length=10, max_length=240)


class FactCheckVerdict(BaseModel):
    """Step 6 editorial fact-check verification against scraped source text."""

    passed: bool
    unsupported_claims: List[str] = Field(default_factory=list)
    corrected_article: Optional[ArticleDraftLLM] = None


class ArticleSchema(BaseModel):
    """Permanent on-disk article schema stored in data/feeds/<category-slug>.json."""

    slug: str
    category_slug: str
    edition: str
    headline: str
    meta_title: str = Field(..., max_length=60)
    meta_description: str
    primary_keyword: str
    source_name: str
    source_url: str
    additional_sources: Optional[List[AdditionalSource]] = None
    published_at: str
    sentiment: Sentiment
    reading_time_mins: int = Field(..., ge=1)
    tldr: List[str] = Field(..., min_length=3, max_length=3)
    intro: str
    sections: List[ArticleSection] = Field(..., min_length=1)


class LegacyBriefCompatibility(BaseModel):
    """Backward-compatible parser for older pre-archive feed entries."""

    slug: Optional[str] = None
    category_slug: Optional[str] = None
    edition: Optional[str] = None
    headline: Optional[str] = None
    title: Optional[str] = None
    meta_title: Optional[str] = None
    meta_description: Optional[str] = None
    primary_keyword: Optional[str] = None
    source_name: str
    source_url: str
    additional_sources: Optional[List[AdditionalSource]] = None
    published_at: str
    sentiment: Sentiment
    reading_time_mins: Optional[int] = None
    tldr: List[str]
    wallet_impact: Optional[str] = None
    intro: Optional[str] = None
    sections: Optional[List[ArticleSection]] = None


class CategoryFeedFile(BaseModel):
    """On-disk schema for data/feeds/<slug>.json."""

    slug: str
    name: str
    desk: str
    desk_id: str
    description: str
    updated_at: Optional[str] = None
    generated_at: Optional[str] = None
    provider_used: str
    article_count: int
    articles: List[dict]


class KeyMetric(BaseModel):
    """Single key market/personal-finance datapoint for the top ticker strip."""

    label: str = Field(..., min_length=2, max_length=32)
    value: str = Field(..., min_length=1, max_length=32)
    delta: Optional[str] = Field(default=None, max_length=24)


class MacroPulseTakeaway(BaseModel):
    """One of the top 3 cross-category developments in the 12-hour pulse."""

    title: str = Field(..., min_length=6, max_length=140)
    summary: str = Field(..., min_length=20, max_length=350)
    desk: str = Field(..., min_length=3, max_length=60)
    sentiment: Sentiment


class MacroPulseResponse(BaseModel):
    """Structured LLM output for the 12-Hour Macro Pulse summary."""

    headline: str = Field(
        ...,
        min_length=10,
        max_length=180,
        description="Executive 1-line synthesis across all finance desks using ₹ for INR figures.",
    )
    key_metrics: List[KeyMetric] = Field(
        ...,
        min_length=3,
        max_length=5,
        description="3 to 5 crisp headline numbers referenced in the feeds.",
    )
    key_takeaways: List[MacroPulseTakeaway] = Field(
        ...,
        min_length=3,
        max_length=3,
        description="Top 3 cross-category developments from the past 12 hours.",
    )


class MacroPulseFile(BaseModel):
    """On-disk schema for data/pulse.json."""

    generated_at: str
    provider_used: str
    categories_covered: int
    total_articles: int
    headline: str
    key_metrics: List[KeyMetric]
    key_takeaways: List[MacroPulseTakeaway]
