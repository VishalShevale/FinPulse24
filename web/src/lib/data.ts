import fs from 'node:fs';
import path from 'node:path';

export type Sentiment = 'Bullish' | 'Bearish' | 'Policy Shift' | 'Actionable' | 'Neutral';

export interface DeskConfig {
  id: string;
  name: string;
  description: string;
  accent: 'emerald' | 'sky' | 'amber' | 'violet';
}

export interface CategoryConfig {
  id: number;
  name: string;
  slug: string;
  desk: string;
  desk_id: string;
  description: string;
  feeds: string[];
}

export interface CategoriesFile {
  desks: DeskConfig[];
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
  desk: string;
  desk_id: string;
  description: string;
  generated_at: string;
  provider_used: string;
  article_count: number;
  articles: CuratedArticle[];
}

export interface KeyMetric {
  label: string;
  value: string;
  delta?: string | null;
}

export interface MacroPulseTakeaway {
  title: string;
  summary: string;
  desk: string;
  sentiment: Sentiment;
}

export interface MacroPulse {
  generated_at: string;
  provider_used: string;
  categories_covered: number;
  total_articles: number;
  headline: string;
  key_metrics: KeyMetric[];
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
      const parsed = JSON.parse(fs.readFileSync(filePath, 'utf-8')) as MacroPulse;
      return {
        ...parsed,
        key_metrics: Array.isArray(parsed.key_metrics) ? parsed.key_metrics : [],
        key_takeaways: Array.isArray(parsed.key_takeaways) ? parsed.key_takeaways : [],
      };
    }
  } catch {
    // Graceful empty state fallback
  }
  return {
    generated_at: new Date().toISOString(),
    provider_used: 'pending',
    categories_covered: 0,
    total_articles: 0,
    headline: 'Awaiting first automated 12-hour brief cycle.',
    key_metrics: [],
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
    // Graceful empty state fallback
  }
  return {
    slug: category.slug,
    name: category.name,
    desk: category.desk,
    desk_id: category.desk_id,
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

export function isValidSourceUrl(url?: string | null): boolean {
  if (!url || typeof url !== 'string') return false;
  const trimmed = url.trim();
  if (!trimmed || trimmed === '#') return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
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

export function formatTimeIST(isoString?: string): string {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return (
    new Intl.DateTimeFormat('en-IN', {
      day: '2-digit',
      month: 'short',
      hour: 'numeric',
      minute: '2-digit',
      hour12: true,
      timeZone: 'Asia/Kolkata',
    }).format(date) + ' IST'
  );
}
