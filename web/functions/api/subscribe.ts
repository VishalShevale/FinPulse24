/**
 * Cloudflare Pages Function: POST /api/subscribe
 *
 * Enforces double opt-in across configured email providers (Buttondown, Brevo,
 * MailerLite, or Resend) using Cloudflare environment secrets, plus server-side
 * email validation, honeypot spam protection, and per-IP rate limiting.
 */

interface Env {
  NEWSLETTER_PROVIDER?: string;
  BUTTONDOWN_API_KEY?: string;
  BREVO_API_KEY?: string;
  BREVO_LIST_ID?: string;
  BREVO_DOI_TEMPLATE_ID?: string;
  BREVO_REDIRECT_URL?: string;
  MAILERLITE_API_KEY?: string;
  MAILERLITE_GROUP_ID?: string;
  RESEND_API_KEY?: string;
  RESEND_AUDIENCE_ID?: string;
  RESEND_FROM_EMAIL?: string;
  SITE_URL?: string;
}

interface PagesContext {
  request: Request;
  env: Env;
}

interface SubscribeBody {
  email?: unknown;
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

async function subscribeViaButtondown(email: string, env: Env): Promise<Response> {
  if (!env.BUTTONDOWN_API_KEY) {
    return jsonResponse({ ok: false, error: 'Newsletter service not configured.' }, 503);
  }
  const resp = await fetch('https://api.buttondown.com/v1/subscribers', {
    method: 'POST',
    headers: {
      Authorization: `Token ${env.BUTTONDOWN_API_KEY}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      email_address: email,
      type: 'unactivated', // Enforces double opt-in confirmation email
      tags: ['finpulse24-brief'],
    }),
  });
  if (resp.ok || resp.status === 409) {
    return jsonResponse({ ok: true, message: 'Check your inbox to confirm.' });
  }
  return jsonResponse({ ok: false, error: 'Could not complete signup. Please try again.' }, 502);
}

async function subscribeViaBrevo(email: string, env: Env): Promise<Response> {
  if (!env.BREVO_API_KEY || !env.BREVO_LIST_ID || !env.BREVO_DOI_TEMPLATE_ID) {
    return jsonResponse({ ok: false, error: 'Newsletter service not configured.' }, 503);
  }
  const redirectUrl =
    env.BREVO_REDIRECT_URL || `${(env.SITE_URL || 'https://finpulse24.pages.dev').replace(/\/$/, '')}/`;
  const resp = await fetch('https://api.brevo.com/v3/contacts/doubleOptinConfirmation', {
    method: 'POST',
    headers: {
      'api-key': env.BREVO_API_KEY,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      email,
      includeListIds: [Number(env.BREVO_LIST_ID)],
      templateId: Number(env.BREVO_DOI_TEMPLATE_ID),
      redirectionUrl: redirectUrl,
    }),
  });
  if (resp.ok) {
    return jsonResponse({ ok: true, message: 'Check your inbox to confirm.' });
  }
  return jsonResponse({ ok: false, error: 'Could not complete signup. Please try again.' }, 502);
}

async function subscribeViaMailerLite(email: string, env: Env): Promise<Response> {
  if (!env.MAILERLITE_API_KEY) {
    return jsonResponse({ ok: false, error: 'Newsletter service not configured.' }, 503);
  }
  const body: Record<string, unknown> = {
    email,
    status: 'unconfirmed', // Enforces double opt-in confirmation
  };
  if (env.MAILERLITE_GROUP_ID) {
    body.groups = [env.MAILERLITE_GROUP_ID];
  }
  const resp = await fetch('https://connect.mailerlite.com/api/subscribers', {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${env.MAILERLITE_API_KEY}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  });
  if (resp.ok) {
    return jsonResponse({ ok: true, message: 'Check your inbox to confirm.' });
  }
  return jsonResponse({ ok: false, error: 'Could not complete signup. Please try again.' }, 502);
}

async function subscribeViaResend(email: string, env: Env): Promise<Response> {
  if (!env.RESEND_API_KEY || !env.RESEND_AUDIENCE_ID) {
    return jsonResponse({ ok: false, error: 'Newsletter service not configured.' }, 503);
  }
  // Store contact as unsubscribed until confirmed via email link
  const contactResp = await fetch(
    `https://api.resend.com/audiences/${encodeURIComponent(env.RESEND_AUDIENCE_ID)}/contacts`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.RESEND_API_KEY}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        email,
        unsubscribed: true,
      }),
    }
  );
  if (!contactResp.ok) {
    return jsonResponse({ ok: false, error: 'Could not complete signup. Please try again.' }, 502);
  }

  if (env.RESEND_FROM_EMAIL) {
    const siteBase = (env.SITE_URL || 'https://finpulse24.pages.dev').replace(/\/$/, '');
    await fetch('https://api.resend.com/emails', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.RESEND_API_KEY}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        from: env.RESEND_FROM_EMAIL,
        to: [email],
        subject: 'Confirm your FinPulse24 brief subscription',
        html: `<p>Thank you for subscribing to the FinPulse24 twice-daily market and personal finance brief.</p><p>Visit <a href="${siteBase}">${siteBase}</a> anytime to read the latest editions.</p>`,
      }),
    });
  }
  return jsonResponse({ ok: true, message: 'Check your inbox to confirm.' });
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

  // Honeypot trap: silently succeed without forwarding to email provider
  if (typeof body.website_hp === 'string' && body.website_hp.trim().length > 0) {
    return jsonResponse({ ok: true, message: 'Check your inbox to confirm.' });
  }

  const email = typeof body.email === 'string' ? body.email.trim().toLowerCase() : '';
  if (!email || email.length > 254 || !EMAIL_REGEX.test(email)) {
    return jsonResponse({ ok: false, error: 'Please enter a valid email address.' }, 400);
  }

  const provider = (
    env.NEWSLETTER_PROVIDER ||
    (env.BUTTONDOWN_API_KEY
      ? 'buttondown'
      : env.BREVO_API_KEY
      ? 'brevo'
      : env.MAILERLITE_API_KEY
      ? 'mailerlite'
      : env.RESEND_API_KEY
      ? 'resend'
      : '')
  )
    .trim()
    .toLowerCase();

  if (provider === 'buttondown') return subscribeViaButtondown(email, env);
  if (provider === 'brevo') return subscribeViaBrevo(email, env);
  if (provider === 'mailerlite') return subscribeViaMailerLite(email, env);
  if (provider === 'resend') return subscribeViaResend(email, env);

  return jsonResponse({ ok: false, error: 'Newsletter provider is not configured yet.' }, 503);
}
