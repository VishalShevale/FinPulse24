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
  canonical_path: string;
  is_canonical: boolean;
  edition: string;
  headline: string;
  /** Alias preserved for homepage compatibility without modifying index.astro. */
  title: string;
  meta_title: string;
  page_title: string;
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

export const CATEGORY_PAGE_SIZE = 10;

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

const SPECIFIC_CATEGORY_ORDER = [
  'credit-card',
  'insurance',
  'retirement-planning',
  'taxation-income-tax',
  'loans-borrowing',
  'banking',
  'stock-market',
  'mutual-fund',
  'sip-wealth-creation',
  'crypto-digital-assets',
  'real-estate-finance',
  'forex-international',
  'investment',
  'advanced-investing',
  'economy-macroeconomics',
  'business-finance',
  'govt-savings-fixed-income',
  'salary-side-hustles',
  'personal-finance',
  'trending-finance',
  'financial-literacy',
  'financial-planning-audiences',
  'financial-calculators',
  'high-intent-comparisons',
];

function normalizeSourceUrl(url?: string): string {
  if (!url || typeof url !== 'string') return '';
  const trimmed = url.trim();
  if (!trimmed || trimmed === '#') return '';
  try {
    const parsed = new URL(trimmed);
    const cleanParams = new URLSearchParams();
    for (const [k, v] of parsed.searchParams.entries()) {
      const lower = k.toLowerCase();
      if (
        !lower.startsWith('utm_') &&
        lower !== 'fbclid' &&
        lower !== 'gclid' &&
        lower !== 'ocid' &&
        lower !== 'ref' &&
        lower !== 'mc_cid' &&
        lower !== 'mc_eid' &&
        lower !== 'amp'
      ) {
        cleanParams.append(k, v);
      }
    }
    const qs = cleanParams.toString();
    const cleanPath = parsed.pathname.replace(/\/+$/, '') || '/';
    return `${parsed.protocol.toLowerCase()}//${parsed.host.toLowerCase()}${cleanPath}${qs ? `?${qs}` : ''}`;
  } catch {
    return trimmed;
  }
}

function formatUniqueArticleTitle(rawMetaTitle: string, headline: string): string {
  const base = (rawMetaTitle || headline).replace(/\s+/g, ' ').trim();
  if (/finpulse24/i.test(base)) {
    return base;
  }
  return `${base} | FinPulse24`;
}

function normalizeArticle(
  raw: RawArticleRecord,
  category: CategoryConfig
): CuratedArticle & { _hasExplicitSlug: boolean } {
  const headline = (raw.headline || raw.title || 'Untitled Brief').trim();
  const tldr = Array.isArray(raw.tldr) ? raw.tldr.filter(Boolean) : [];
  const hasExplicitSlug = Boolean(raw.slug && raw.slug.trim());
  const slug = (raw.slug || makeFallbackSlug(headline, raw.published_at)).trim();
  const categorySlug = raw.category_slug || category.slug;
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
            heading: 'Key Developments',
            paragraphs: tldr.length > 0 ? tldr : [headline],
            bullets: null,
            table: null,
          },
          ...(raw.wallet_impact
            ? [
                {
                  id: 'retail-wallet-impact',
                  heading: 'What This Means for Your Finances',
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

  const metaTitle = trimMetaTitle(raw.meta_title || headline);
  return {
    slug,
    category_slug: categorySlug,
    canonical_path: `/${categorySlug}/${slug}/`,
    is_canonical: true,
    edition,
    headline,
    title: headline,
    meta_title: metaTitle,
    page_title: formatUniqueArticleTitle(metaTitle, headline),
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
    _hasExplicitSlug: hasExplicitSlug,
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

let cachedResolvedFeeds: Array<{ category: CategoryConfig; feed: CategoryFeed }> | null = null;

function loadRawCategoryFeed(
  category: CategoryConfig
): Omit<CategoryFeed, 'articles'> & { articles: Array<CuratedArticle & { _hasExplicitSlug: boolean }> } {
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

function isSameStoryCluster(
  a: CuratedArticle,
  b: CuratedArticle,
  aNormUrl: string,
  bNormUrl: string
): boolean {
  if (aNormUrl && bNormUrl && aNormUrl === bNormUrl) return true;
  if (`/${a.category_slug}/${a.slug}/` === `/${b.category_slug}/${b.slug}/`) return true;

  const normA = a.headline.toLowerCase().replace(/[^a-z0-9]+/g, '');
  const normB = b.headline.toLowerCase().replace(/[^a-z0-9]+/g, '');
  if (normA && normA === normB) return true;

  const tokA = tokenizeHeadline(a.headline);
  const tokB = tokenizeHeadline(b.headline);
  if (tokA.size >= 4 && tokB.size >= 4) {
    let intersection = 0;
    for (const t of tokA) {
      if (tokB.has(t)) intersection += 1;
    }
    const overlap = intersection / Math.min(tokA.size, tokB.size);
    if (overlap >= 0.65) return true;
  }
  return false;
}

export function loadAllCategoryFeeds(): Array<{ category: CategoryConfig; feed: CategoryFeed }> {
  if (cachedResolvedFeeds) return cachedResolvedFeeds;

  const { categories } = loadCategoriesConfig();
  const entries = categories.map((category) => ({
    category,
    feed: loadRawCategoryFeed(category),
  }));

  type CandidateRef = {
    category: CategoryConfig;
    article: CuratedArticle & { _hasExplicitSlug: boolean };
    normUrl: string;
    priorityRank: number;
    indexInFeed: number;
  };

  const candidates: CandidateRef[] = [];
  for (const { category, feed } of entries) {
    const specificityIdx = SPECIFIC_CATEGORY_ORDER.indexOf(category.slug);
    const priorityRank = specificityIdx >= 0 ? specificityIdx : 999;
    feed.articles.forEach((article, idx) => {
      candidates.push({
        category,
        article,
        normUrl: normalizeSourceUrl(article.source_url),
        priorityRank,
        indexInFeed: idx,
      });
    });
  }

  // Deterministic owner ordering: explicit standalone articles first, then category specificity, then order.
  candidates.sort((a, b) => {
    if (a.article._hasExplicitSlug !== b.article._hasExplicitSlug) {
      return a.article._hasExplicitSlug ? -1 : 1;
    }
    if (a.priorityRank !== b.priorityRank) {
      return a.priorityRank - b.priorityRank;
    }
    return a.indexInFeed - b.indexInFeed;
  });

  const canonicalWinners: Array<{ article: CuratedArticle; normUrl: string }> = [];
  const usedTitles = new Set<string>();

  for (const cand of candidates) {
    const match = canonicalWinners.find((w) =>
      isSameStoryCluster(cand.article, w.article, cand.normUrl, w.normUrl)
    );
    if (match) {
      cand.article.is_canonical = false;
      cand.article.canonical_path = match.article.canonical_path;
      cand.article.page_title = match.article.page_title;
    } else {
      cand.article.is_canonical = true;
      cand.article.canonical_path = `/${cand.article.category_slug}/${cand.article.slug}/`;

      let uniqueTitle = cand.article.page_title;
      if (usedTitles.has(uniqueTitle.toLowerCase())) {
        const base = cand.article.meta_title.replace(/\s*\|\s*FinPulse24$/i, '').trim();
        uniqueTitle = `${base} (${cand.category.name}) | FinPulse24`;
      }
      let counter = 2;
      while (usedTitles.has(uniqueTitle.toLowerCase())) {
        const base = cand.article.meta_title.replace(/\s*\|\s*FinPulse24$/i, '').trim();
        uniqueTitle = `${base} (${cand.category.name} #${counter}) | FinPulse24`;
        counter += 1;
      }
      usedTitles.add(uniqueTitle.toLowerCase());
      cand.article.page_title = uniqueTitle;

      canonicalWinners.push({ article: cand.article, normUrl: cand.normUrl });
    }
  }

  cachedResolvedFeeds = entries;
  return entries;
}

export function loadCategoryFeed(category: CategoryConfig): CategoryFeed {
  const found = loadAllCategoryFeeds().find((e) => e.category.slug === category.slug);
  return found ? found.feed : loadRawCategoryFeed(category);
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
