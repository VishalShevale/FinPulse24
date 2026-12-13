import type { APIRoute } from 'astro';
import {
  CATEGORY_PAGE_SIZE,
  loadAllCategoryFeeds,
  loadMacroPulse,
} from '../lib/data';

export const GET: APIRoute = ({ site }) => {
  const baseUrl = (site?.toString() || 'https://finpulse24.pages.dev').replace(/\/$/, '');
  const categoryFeeds = loadAllCategoryFeeds();
  const pulse = loadMacroPulse();
  const lastMod = (pulse.generated_at || new Date().toISOString()).slice(0, 10);

  const entries: Array<{ loc: string; lastmod: string; changefreq: string; priority: string }> = [
    { loc: `${baseUrl}/`, lastmod: lastMod, changefreq: 'hourly', priority: '1.0' },
    { loc: `${baseUrl}/tools/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/sip-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/cagr-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/swp-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/income-tax-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/hra-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/capital-gains-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/emi-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/fd-rd-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/credit-card-payoff-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/ppf-nps-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/retirement-calculator/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/tools/emergency-fund-term-cover/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.9' },
    { loc: `${baseUrl}/calculators/`, lastmod: lastMod, changefreq: 'weekly', priority: '0.8' },
    { loc: `${baseUrl}/about/`, lastmod: lastMod, changefreq: 'monthly', priority: '0.6' },
    { loc: `${baseUrl}/disclaimer/`, lastmod: lastMod, changefreq: 'monthly', priority: '0.6' },
    { loc: `${baseUrl}/privacy/`, lastmod: lastMod, changefreq: 'monthly', priority: '0.6' },
  ];

  for (const { category, feed } of categoryFeeds) {
    entries.push({
      loc: `${baseUrl}/${category.slug}/`,
      lastmod: (feed.updated_at || feed.generated_at || lastMod).slice(0, 10),
      changefreq: 'daily',
      priority: '0.8',
    });

    const totalPages = Math.max(1, Math.ceil(feed.articles.length / CATEGORY_PAGE_SIZE));
    for (let page = 2; page <= totalPages; page += 1) {
      entries.push({
        loc: `${baseUrl}/${category.slug}/page/${page}/`,
        lastmod: (feed.updated_at || feed.generated_at || lastMod).slice(0, 10),
        changefreq: 'daily',
        priority: '0.7',
      });
    }

    for (const article of feed.articles) {
      entries.push({
        loc: `${baseUrl}/${category.slug}/${article.slug}/`,
        lastmod: (article.published_at || lastMod).slice(0, 10),
        changefreq: 'monthly',
        priority: '0.8',
      });
    }
  }

  const urlsXml = entries
    .map(
      (entry) => `  <url>
    <loc>${entry.loc}</loc>
    <lastmod>${entry.lastmod}</lastmod>
    <changefreq>${entry.changefreq}</changefreq>
    <priority>${entry.priority}</priority>
  </url>`
    )
    .join('\n');

  const body = `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${urlsXml}
</urlset>
`;

  return new Response(body, {
    headers: {
      'Content-Type': 'application/xml; charset=utf-8',
    },
  });
};
