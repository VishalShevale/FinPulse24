"""Pydantic schemas for FinPulse24 structured LLM curation and JSON outputs."""

from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator


class Sentiment(str, Enum):
    """Market or personal-finance signal classification for a curated item."""

    BULLISH = "Bullish"
    BEARISH = "Bearish"
    POLICY_SHIFT = "Policy Shift"
    ACTIONABLE = "Actionable"
    NEUTRAL = "Neutral"


class CuratedArticleLLM(BaseModel):
    """Structured LLM output for a single curated brief referencing a raw article_id."""

    source_article_id: int = Field(
        ...,
        ge=0,
        description="Exact integer article_id from the provided Raw Articles JSON.",
    )
    title: str = Field(
        ...,
        min_length=8,
        max_length=180,
        description="Crisp, factual, non-clickbait headline using ₹ for Indian Rupee figures.",
    )
    tldr: List[str] = Field(
        ...,
        min_length=3,
        max_length=3,
        description="Exactly 3 concise, information-dense bullet points using ₹ (never Rs/Rs.).",
    )
    wallet_impact: str = Field(
        ...,
        min_length=15,
        max_length=320,
        description="1 sentence explaining how this affects a retail investor, earner, or borrower (use ₹).",
    )
    sentiment: Sentiment = Field(
        ...,
        description="Signal classification: Bullish, Bearish, Policy Shift, Actionable, or Neutral.",
    )

    @field_validator("tldr")
    @classmethod
    def validate_tldr_items(cls, items: List[str]) -> List[str]:
        """Ensure each TL;DR bullet is non-empty and trimmed."""
        cleaned = [item.strip() for item in items if item and item.strip()]
        if len(cleaned) != 3:
            raise ValueError("tldr must contain exactly 3 non-empty bullet points")
        return cleaned


class CategoryCurationResponse(BaseModel):
    """Structured LLM response for a single category batch."""

    articles: List[CuratedArticleLLM] = Field(
        ...,
        min_length=1,
        max_length=4,
        description="Top 4 deduplicated, high-signal finance developments.",
    )


class CuratedArticle(BaseModel):
    """On-disk curated article schema with deterministically mapped publisher URL."""

    title: str
    tldr: List[str]
    wallet_impact: str
    sentiment: Sentiment
    source_name: str
    source_url: str
    published_at: str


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
    articles: List[CuratedArticle]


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
        description="3 to 5 crisp headline numbers referenced in the feeds (e.g., Nifty 50, Monthly SIP, USD/INR, PPF).",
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
