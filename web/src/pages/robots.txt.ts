import type { APIRoute } from 'astro';

export const GET: APIRoute = ({ site }) => {
  const baseUrl = (site?.toString() || 'https://finpulse24.pages.dev').replace(/\/$/, '');
  const body = `User-agent: *
Allow: /

Sitemap: ${baseUrl}/sitemap.xml
`;
  return new Response(body, {
    headers: {
      'Content-Type': 'text/plain; charset=utf-8',
    },
  });
};
