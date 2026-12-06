import fs from 'node:fs';
import path from 'node:path';

export type Sentiment = 'Bullish' | 'Bearish' | 'Policy Shift' | 'Actionable' | 'Neutral';

export interface HubConfig {
  id: string;
  name: string;
  description: string;
  accent: 'emerald' | 'sky' | 'amber' | 'violet';
}

export interface CategoryConfig {
  id: number;
  name: string;
  slug: string;
  hub: string;
  hub_id: string;
  description: string;
  feeds: string[];
}

export interface CategoriesFile {
  hubs: HubConfig[];
  categories: CategoryConfig[];
}

export interface CuratedArticle {
  title: string;
  tldr: string[];
  wallet_impact: string;
  sentiment: Sentiment;
  source_name: string;
  source_url: string;
  published_at: string;
}

export interface CategoryFeed {
  slug: string;
  name: string;
  hub: string;
  hub_id: string;
  description: string;
  generated_at: string;
  provider_used: string;
  article_count: number;
  articles: CuratedArticle[];
}

export interface MacroPulseTakeaway {
  title: string;
  summary: string;
  hub: string;
  sentiment: Sentiment;
}

export interface MacroPulse {
  generated_at: string;
  provider_used: string;
  categories_covered: number;
  total_articles: number;
  headline: string;
  key_takeaways: MacroPulseTakeaway[];
}

const DATA_ROOT = path.resolve(process.cwd(), '..', 'data');

export function loadCategoriesConfig(): CategoriesFile {
  const filePath = path.join(DATA_ROOT, 'categories.json');
  const raw = fs.readFileSync(filePath, 'utf-8');
  return JSON.parse(raw) as CategoriesFile;
}

export function loadMacroPulse(): MacroPulse {
  const filePath = path.join(DATA_ROOT, 'pulse.json');
  try {
    if (fs.existsSync(filePath)) {
      return JSON.parse(fs.readFileSync(filePath, 'utf-8')) as MacroPulse;
    }
  } catch {
    // Fall back to graceful empty state below
  }
  return {
    generated_at: new Date().toISOString(),
    provider_used: 'pending',
    categories_covered: 0,
    total_articles: 0,
    headline: 'Awaiting first automated 12-hour AI curation cycle.',
    key_takeaways: [],
  };
}

export function loadCategoryFeed(category: CategoryConfig): CategoryFeed {
  const filePath = path.join(DATA_ROOT, 'feeds', `${category.slug}.json`);
  try {
    if (fs.existsSync(filePath)) {
      const parsed = JSON.parse(fs.readFileSync(filePath, 'utf-8')) as CategoryFeed;
      return {
        ...parsed,
        articles: Array.isArray(parsed.articles) ? parsed.articles : [],
        article_count: Array.isArray(parsed.articles) ? parsed.articles.length : 0,
      };
    }
  } catch {
    // Fall back to graceful empty feed
  }
  return {
    slug: category.slug,
    name: category.name,
    hub: category.hub,
    hub_id: category.hub_id,
    description: category.description,
    generated_at: '',
    provider_used: 'pending',
    article_count: 0,
    articles: [],
  };
}

export function loadAllCategoryFeeds(): Array<{ category: CategoryConfig; feed: CategoryFeed }> {
  const { categories } = loadCategoriesConfig();
  return categories.map((category) => ({
    category,
    feed: loadCategoryFeed(category),
  }));
}

export function formatTimestampIST(isoString?: string): string {
  if (!isoString) return 'Pending first run';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return (
    new Intl.DateTimeFormat('en-IN', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: true,
      timeZone: 'Asia/Kolkata',
    }).format(date) + ' IST'
  );
}
