import fs from 'node:fs';
import path from 'node:path';

export type Sentiment = 'Bullish' | 'Bearish' | 'Policy Shift' | 'Actionable' | 'Neutral';

export interface DeskConfig {
  id: string;
  name: string;
  description: string;
  accent?: string;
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

export interface AdditionalSource {
  name: string;
  url: string;
}

export interface ArticleTable {
  headers: string[];
  rows: string[][];
}

export interface ArticleSection {
  id: string;
  heading: string;
  paragraphs: string[];
  bullets?: string[] | null;
  table?: ArticleTable | null;
}

export interface RawArticleRecord {
  slug?: string;
  category_slug?: string;
  edition?: string;
  headline?: string;
  title?: string;
  meta_title?: string;
  meta_description?: string;
  primary_keyword?: string;
  source_name: string;
  source_url: string;
  additional_sources?: AdditionalSource[] | null;
  published_at: string;
  sentiment: Sentiment;
  reading_time_mins?: number;
  tldr: string[];
  wallet_impact?: string | null;
  intro?: string;
  sections?: ArticleSection[];
}

export interface CuratedArticle {
  slug: string;
  category_slug: string;
  edition: string;
  headline: string;
  title: string;
  meta_title: string;
  meta_description: string;
  primary_keyword: string;
  source_name: string;
  source_url: string;
  additional_sources?: AdditionalSource[];
  published_at: string;
  sentiment: Sentiment;
  reading_time_mins: number;
  tldr: string[];
  wallet_impact?: string;
  intro: string;
  sections: ArticleSection[];
}

export interface CategoryFeed {
  slug: string;
  name: string;
  desk: string;
  desk_id: string;
  description: string;
  updated_at?: string;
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
  executive_summary?: string;
  key_metrics: KeyMetric[];
  key_takeaways: MacroPulseTakeaway[];
}

export interface EditorialArticleEntry {
  article: CuratedArticle;
  category: CategoryConfig;
  sectionName: string;
}

export interface SearchIndexItem {
  headline: string;
  excerpt: string;
  url: string;
  category: string;
  categorySlug: string;
  section: string;
  deskId: string;
  sourceName: string;
  publishedAt: string;
  publishedLabel: string;
  sentiment: Sentiment;
  keywords: string;
  kind: 'article' | 'category';
}

export const CATEGORY_PAGE_SIZE = 10;

export const SECTION_LABELS: Record<string, { name: string; anchor: string; summary: string }> = {
  'markets-desk': {
    name: 'Markets',
    anchor: 'markets',
    summary: 'Equities, Nifty & Sensex, mutual funds, SIP compounding, asset allocation, and digital assets.',
  },
  'tax-wealth-desk': {
    name: 'Tax & Wealth',
    anchor: 'tax-wealth',
    summary: 'Income tax regimes, personal finance, insurance protection, retirement planning, and fixed income.',
  },
  'macro-banking-desk': {
    name: 'Macro & Banking',
    anchor: 'macro-banking',
    summary: 'RBI monetary policy, inflation, GDP, banking rules, loans, credit cards, real estate, and FX.',
  },
  'tools-desk': {
    name: 'Tools & Guides',
    anchor: 'tools-guides',
    summary: 'Interactive calculators, MSME & business finance, financial literacy, and high-intent comparisons.',
  },
};

export function getSectionMeta(deskId: string, fallbackName = 'Markets') {
  return (
    SECTION_LABELS[deskId] || {
      name: fallbackName,
      anchor: deskId,
      summary: '',
    }
  );
}

const DATA_ROOT = path.resolve(process.cwd(), '..', 'data');
const STOPWORDS = new Set([
  'the',
  'a',
  'an',
  'in',
  'on',
  'of',
  'to',
  'for',
  'and',
  'or',
  'with',
  'as',
  'by',
  'at',
  'from',
  'into',
  'over',
  'after',
]);

function resolveDateOrNow(isoString?: string): Date {
  if (isoString) {
    const parsed = new Date(isoString);
    if (!Number.isNaN(parsed.getTime())) {
      return parsed;
    }
  }
  return new Date();
}

function makeFallbackSlug(headline: string, isoString?: string): string {
  const date = resolveDateOrNow(isoString);
  const istParts = new Intl.DateTimeFormat('en-CA', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    timeZone: 'Asia/Kolkata',
  }).format(date);
  const words = headline
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .split('-')
    .filter(Boolean)
    .slice(0, 10)
    .join('-');
  return `${words || 'brief'}-${istParts}`;
}

function makeEditionString(isoString?: string): string {
  const date = resolveDateOrNow(isoString);
  const hourStr = new Intl.DateTimeFormat('en-IN', {
    hour: 'numeric',
    hourCycle: 'h23',
    timeZone: 'Asia/Kolkata',
  }).format(date);
  const hour = Number.parseInt(hourStr, 10);
  const period = Number.isFinite(hour) && hour >= 15 ? 'Evening' : 'Morning';
  const dayMonthYear = new Intl.DateTimeFormat('en-IN', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    timeZone: 'Asia/Kolkata',
  }).format(date);
  return `${period}, ${dayMonthYear}`;
}

function trimMetaTitle(title: string): string {
  const clean = title.replace(/\s+/g, ' ').trim();
  if (clean.length < 60) return clean;
  const sliced = clean.slice(0, 56).replace(/\s+\S*$/, '').replace(/[,;:\-]+$/, '');
  return sliced.length >= 16 ? `${sliced}...` : clean.slice(0, 56);
}

function normalizeArticle(raw: RawArticleRecord, category: CategoryConfig): CuratedArticle {
  const headline = (raw.headline || raw.title || 'Untitled Brief').trim();
  const tldr = Array.isArray(raw.tldr) ? raw.tldr.filter(Boolean) : [];
  const slug = (raw.slug || makeFallbackSlug(headline, raw.published_at)).trim();
  const edition = (raw.edition || makeEditionString(raw.published_at)).trim();

  const rawSections = Array.isArray(raw.sections) ? raw.sections : [];
  const validSections = rawSections.filter((sec) => {
    const hasParas = Array.isArray(sec.paragraphs) && sec.paragraphs.some((p) => p && p.trim());
    const hasBullets = Array.isArray(sec.bullets) && sec.bullets.some((b) => b && b.trim());
    const hasTable =
      sec.table &&
      Array.isArray(sec.table.headers) &&
      sec.table.headers.length > 0 &&
      Array.isArray(sec.table.rows) &&
      sec.table.rows.length > 0;
    return hasParas || hasBullets || hasTable;
  });

  const sections: ArticleSection[] =
    validSections.length > 0
      ? validSections
      : [
          {
            id: 'key-developments',
            heading: `${category.name}: Key Developments`,
            paragraphs: tldr.length > 0 ? tldr : [headline],
            bullets: null,
            table: null,
          },
          ...(raw.wallet_impact
            ? [
                {
                  id: 'retail-wallet-impact',
                  heading: `How This Affects Your ${category.name} Decisions`,
                  paragraphs: [raw.wallet_impact],
                  bullets: null,
                  table: null,
                },
              ]
            : []),
        ];

  const intro = (raw.intro || tldr[0] || headline).trim();
  const wordCount =
    intro.split(/\s+/).length +
    sections.reduce(
      (acc, s) =>
        acc +
        s.heading.split(/\s+/).length +
        s.paragraphs.reduce((pa, p) => pa + p.split(/\s+/).length, 0) +
        (s.bullets ? s.bullets.reduce((ba, b) => ba + b.split(/\s+/).length, 0) : 0),
      0
    );

  return {
    slug,
    category_slug: raw.category_slug || category.slug,
    edition,
    headline,
    title: headline,
    meta_title: trimMetaTitle(raw.meta_title || headline),
    meta_description: (raw.meta_description || tldr[0] || headline).trim(),
    primary_keyword: (raw.primary_keyword || category.name).trim(),
    source_name: raw.source_name || 'Financial Wire',
    source_url: raw.source_url || '',
    additional_sources: Array.isArray(raw.additional_sources) ? raw.additional_sources : undefined,
    published_at: raw.published_at || '',
    sentiment: raw.sentiment || 'Neutral',
    reading_time_mins: raw.reading_time_mins || Math.max(1, Math.ceil(wordCount / 200)),
    tldr: tldr.slice(0, 3),
    wallet_impact: raw.wallet_impact || undefined,
    intro,
    sections,
  };
}

function tokenizeHeadline(text: string): Set<string> {
  const tokens = text.toLowerCase().match(/[a-z0-9]+/g) || [];
  return new Set(tokens.filter((t) => !STOPWORDS.has(t)));
}

function assertNoCategoryDuplicates(categorySlug: string, articles: CuratedArticle[]): void {
  const seenSlugs = new Set<string>();
  const seenHeadlines: Array<{ norm: string; tokens: Set<string>; raw: string }> = [];

  for (const art of articles) {
    if (seenSlugs.has(art.slug)) {
      throw new Error(
        `Duplicate article slug detected in category "${categorySlug}": "${art.slug}".`
      );
    }
    seenSlugs.add(art.slug);

    const norm = art.headline.toLowerCase().replace(/[^a-z0-9]+/g, '');
    const tokens = tokenizeHeadline(art.headline);
    for (const prev of seenHeadlines) {
      if (norm === prev.norm) {
        throw new Error(
          `Duplicate headline detected in category "${categorySlug}": "${art.headline}".`
        );
      }
      if (tokens.size >= 4 && prev.tokens.size >= 4) {
        let intersection = 0;
        for (const t of tokens) {
          if (prev.tokens.has(t)) intersection += 1;
        }
        const overlap = intersection / Math.min(tokens.size, prev.tokens.size);
        if (overlap >= 0.85) {
          throw new Error(
            `Near-identical headlines detected in category "${categorySlug}": "${art.headline}" vs "${prev.raw}".`
          );
        }
      }
    }
    seenHeadlines.push({ norm, tokens, raw: art.headline });
  }
}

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
    headline: 'Twice-daily Indian market & personal finance intelligence across 24 specialized beats.',
    executive_summary:
      'Morning and evening editions synthesize equity flows, RBI policy, tax rules, and household credit signals across four editorial desks.',
    key_metrics: [],
    key_takeaways: [],
  };
}

export function loadCategoryFeed(category: CategoryConfig): CategoryFeed {
  const filePath = path.join(DATA_ROOT, 'feeds', `${category.slug}.json`);
  if (fs.existsSync(filePath)) {
    const parsed = JSON.parse(fs.readFileSync(filePath, 'utf-8')) as {
      updated_at?: string;
      generated_at?: string;
      provider_used?: string;
      articles?: RawArticleRecord[];
    };
    const rawArticles = Array.isArray(parsed.articles) ? parsed.articles : [];
    const articles = rawArticles.map((raw) => normalizeArticle(raw, category));
    assertNoCategoryDuplicates(category.slug, articles);

    return {
      slug: category.slug,
      name: category.name,
      desk: category.desk,
      desk_id: category.desk_id,
      description: category.description,
      updated_at: parsed.updated_at,
      generated_at: parsed.generated_at || parsed.updated_at || '',
      provider_used: parsed.provider_used || 'pending',
      article_count: articles.length,
      articles,
    };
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

/**
 * Collect chronological, cross-category deduplicated articles across all 24 feeds
 * for the Homepage Latest Intelligence stream and Wire Bar.
 */
export function loadLatestUniqueArticles(): EditorialArticleEntry[] {
  const all = loadAllCategoryFeeds();
  const flat: EditorialArticleEntry[] = [];

  for (const { category, feed } of all) {
    const sectionName = getSectionMeta(category.desk_id, category.desk).name;
    for (const article of feed.articles) {
      flat.push({ article, category, sectionName });
    }
  }

  flat.sort((a, b) => {
    const ta = new Date(a.article.published_at || 0).getTime();
    const tb = new Date(b.article.published_at || 0).getTime();
    return tb - ta;
  });

  const unique: EditorialArticleEntry[] = [];
  const seenUrls = new Set<string>();
  const seenNormTitles = new Set<string>();

  for (const entry of flat) {
    const url = (entry.article.source_url || '').trim();
    const normTitle = entry.article.headline.toLowerCase().replace(/[^a-z0-9]+/g, '').slice(0, 72);
    if (url && seenUrls.has(url)) continue;
    if (normTitle && seenNormTitles.has(normTitle)) continue;
    if (url) seenUrls.add(url);
    if (normTitle) seenNormTitles.add(normTitle);
    unique.push(entry);
  }

  return unique;
}

export function buildSearchIndex(): SearchIndexItem[] {
  const all = loadAllCategoryFeeds();
  const items: SearchIndexItem[] = [];

  for (const { category, feed } of all) {
    const sectionName = getSectionMeta(category.desk_id, category.desk).name;
    items.push({
      headline: category.name,
      excerpt: category.description,
      url: `/${category.slug}/`,
      category: category.name,
      categorySlug: category.slug,
      section: sectionName,
      deskId: category.desk_id,
      sourceName: `${feed.article_count} articles`,
      publishedAt: feed.updated_at || feed.generated_at || '',
      publishedLabel: sectionName,
      sentiment: 'Neutral',
      keywords: `${category.name} ${sectionName} ${category.description}`.toLowerCase(),
      kind: 'category',
    });
  }

  for (const { article, category, sectionName } of loadLatestUniqueArticles()) {
    items.push({
      headline: article.headline,
      excerpt: article.meta_description || article.intro,
      url: `/${category.slug}/${article.slug}/`,
      category: category.name,
      categorySlug: category.slug,
      section: sectionName,
      deskId: category.desk_id,
      sourceName: article.source_name,
      publishedAt: article.published_at,
      publishedLabel: formatTimeIST(article.published_at),
      sentiment: article.sentiment,
      keywords: `${article.headline} ${article.primary_keyword} ${category.name} ${sectionName} ${article.source_name}`.toLowerCase(),
      kind: 'article',
    });
  }

  return items;
}

export function groupArticlesByEdition(
  articles: CuratedArticle[]
): Array<{ edition: string; items: CuratedArticle[] }> {
  const groups: Array<{ edition: string; items: CuratedArticle[] }> = [];
  const byEdition = new Map<string, CuratedArticle[]>();
  for (const art of articles) {
    const key = art.edition || makeEditionString(art.published_at);
    let bucket = byEdition.get(key);
    if (!bucket) {
      bucket = [];
      byEdition.set(key, bucket);
      groups.push({ edition: key, items: bucket });
    }
    bucket.push(art);
  }
  return groups;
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

export function getEditionLabel(isoString?: string): 'MORNING EDITION' | 'EVENING EDITION' {
  const date = resolveDateOrNow(isoString);
  const istHourStr = new Intl.DateTimeFormat('en-IN', {
    hour: 'numeric',
    hourCycle: 'h23',
    timeZone: 'Asia/Kolkata',
  }).format(date);
  const hour = Number.parseInt(istHourStr, 10);
  return Number.isFinite(hour) && hour >= 15 ? 'EVENING EDITION' : 'MORNING EDITION';
}

export function formatEditionDateIST(isoString?: string): string {
  const date = resolveDateOrNow(isoString);
  return new Intl.DateTimeFormat('en-IN', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    timeZone: 'Asia/Kolkata',
  })
    .format(date)
    .toUpperCase();
}

export function formatTimestampIST(isoString?: string): string {
  const date = resolveDateOrNow(isoString);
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

export function formatClockIST(isoString?: string): string {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '';
  return (
    new Intl.DateTimeFormat('en-IN', {
      hour: 'numeric',
      minute: '2-digit',
      hour12: true,
      timeZone: 'Asia/Kolkata',
    }).format(date) + ' IST'
  );
}
