/**
 * Cloudflare Pages Function: POST /api/subscribe
 *
 * Silently proxies validated newsletter signups to a Google Form formResponse
 * endpoint configured via Cloudflare environment variables (never hardcoded).
 * Includes server-side email validation, honeypot spam protection, and basic
 * per-IP rate limiting.
 */

interface Env {
  GOOGLE_FORM_URL?: string;
  GOOGLE_FORM_ENTRY_EMAIL?: string;
  GOOGLE_FORM_ENTRY_SOURCE?: string;
  GOOGLE_FORM_ENTRY_INTEREST?: string;
  GOOGLE_FORM_ENTRY_PLACEMENT?: string;
  GOOGLE_FORM_ENTRY_CONSENT?: string;
}

interface PagesContext {
  request: Request;
  env: Env;
}

interface SubscribeBody {
  email?: unknown;
  sourcePage?: unknown;
  interest?: unknown;
  placement?: unknown;
  consent?: unknown;
  website_hp?: unknown;
}

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const RATE_LIMIT_WINDOW_MS = 15 * 60 * 1000;
const RATE_LIMIT_MAX_ATTEMPTS = 5;
const ipHits = new Map<string, number[]>();

function jsonResponse(payload: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  });
}

function checkRateLimit(ip: string): boolean {
  const now = Date.now();
  const recent = (ipHits.get(ip) || []).filter((ts) => now - ts < RATE_LIMIT_WINDOW_MS);
  if (recent.length >= RATE_LIMIT_MAX_ATTEMPTS) {
    ipHits.set(ip, recent);
    return false;
  }
  recent.push(now);
  ipHits.set(ip, recent);
  return true;
}

function sanitizeField(value: unknown, fallback: string, maxLen = 160): string {
  if (typeof value !== 'string') return fallback;
  const cleaned = value.trim().slice(0, maxLen);
  return cleaned || fallback;
}

export async function onRequestPost(context: PagesContext): Promise<Response> {
  const { request, env } = context;
  const clientIp =
    request.headers.get('cf-connecting-ip') ||
    request.headers.get('x-forwarded-for')?.split(',')[0]?.trim() ||
    'unknown';

  if (!checkRateLimit(clientIp)) {
    return jsonResponse(
      { ok: false, error: 'Too many signup attempts. Please try again in a few minutes.' },
      429
    );
  }

  let body: SubscribeBody;
  try {
    body = (await request.json()) as SubscribeBody;
  } catch {
    return jsonResponse({ ok: false, error: 'Invalid request payload.' }, 400);
  }

  // Reject non-empty honeypot submissions cleanly without forwarding to Google Forms
  if (typeof body.website_hp === 'string' && body.website_hp.trim().length > 0) {
    return jsonResponse({ ok: false, error: 'Invalid submission.' }, 400);
  }

  const email = typeof body.email === 'string' ? body.email.trim().toLowerCase() : '';
  if (!email || email.length > 254 || !EMAIL_REGEX.test(email)) {
    return jsonResponse({ ok: false, error: 'Please enter a valid email address.' }, 400);
  }

  const {
    GOOGLE_FORM_URL,
    GOOGLE_FORM_ENTRY_EMAIL,
    GOOGLE_FORM_ENTRY_SOURCE,
    GOOGLE_FORM_ENTRY_INTEREST,
    GOOGLE_FORM_ENTRY_PLACEMENT,
    GOOGLE_FORM_ENTRY_CONSENT,
  } = env;

  if (
    !GOOGLE_FORM_URL ||
    !GOOGLE_FORM_ENTRY_EMAIL ||
    !GOOGLE_FORM_ENTRY_SOURCE ||
    !GOOGLE_FORM_ENTRY_INTEREST ||
    !GOOGLE_FORM_ENTRY_PLACEMENT ||
    !GOOGLE_FORM_ENTRY_CONSENT
  ) {
    return jsonResponse(
      { ok: false, error: 'Newsletter form configuration is incomplete on the server.' },
      503
    );
  }

  const sourcePage = sanitizeField(body.sourcePage, '/', 200);
  const interest = sanitizeField(body.interest, 'General', 100);
  const rawPlacement = sanitizeField(body.placement, 'footer', 32);
  const placement =
    rawPlacement === 'article' || rawPlacement === 'category' || rawPlacement === 'footer'
      ? rawPlacement
      : 'footer';
  const consent = sanitizeField(body.consent, 'Agreed', 32);

  const params = new URLSearchParams();
  params.set(GOOGLE_FORM_ENTRY_EMAIL, email);
  params.set(GOOGLE_FORM_ENTRY_SOURCE, sourcePage);
  params.set(GOOGLE_FORM_ENTRY_INTEREST, interest);
  params.set(GOOGLE_FORM_ENTRY_PLACEMENT, placement);
  params.set(GOOGLE_FORM_ENTRY_CONSENT, consent);

  try {
    const formResp = await fetch(GOOGLE_FORM_URL, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
      },
      body: params.toString(),
      redirect: 'manual',
    });

    if (formResp.status === 200 || formResp.status === 302) {
      return jsonResponse({ ok: true });
    }

    return jsonResponse(
      { ok: false, error: `Subscription endpoint returned status ${formResp.status}.` },
      502
    );
  } catch {
    return jsonResponse(
      { ok: false, error: 'Unable to reach subscription service. Please try again shortly.' },
      502
    );
  }
}
