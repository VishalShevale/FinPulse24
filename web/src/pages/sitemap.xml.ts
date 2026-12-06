import type { APIRoute } from 'astro';
import { loadCategoriesConfig, loadMacroPulse } from '../lib/data';

export const GET: APIRoute = ({ site }) => {
  const baseUrl = (site?.toString() || 'https://finpulse24.pages.dev').replace(/\/$/, '');
  const { categories } = loadCategoriesConfig();
  const pulse = loadMacroPulse();
  const lastMod = (pulse.generated_at || new Date().toISOString()).slice(0, 10);

  const staticPaths = [
    '/',
    '/calculators/',
    '/about/',
    '/disclaimer/',
    ...categories.map((c) => `/${c.slug}/`),
  ];

  const urlsXml = staticPaths
    .map(
      (route, idx) => `  <url>
    <loc>${baseUrl}${route}</loc>
    <lastmod>${lastMod}</lastmod>
    <changefreq>${idx === 0 ? 'hourly' : 'daily'}</changefreq>
    <priority>${idx === 0 ? '1.0' : idx === 1 ? '0.9' : idx <= 3 ? '0.6' : '0.8'}</priority>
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
