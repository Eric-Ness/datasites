// Self-serve API keys (docs/research/07-self-serve-keys.md). Two ways in, both for the free plan:
//
//   POST /keys/email            an address and a Turnstile token. The key is emailed through Resend and never put in
//                               the response, so receiving it is what proves the address.
//   GET  /keys/github           redirects to GitHub's sign-in, with no scopes (public profile only).
//   GET  /keys/github/callback  exchanges the code, reads the numeric user id, and shows the key once.
//   GET  /keys                  which of the two are switched on, for the page at visualizedata.dev/keys/.
//
// Accounts: em-<32 hex of HMAC-SHA256(EMAIL_PEPPER, address)> and gh-<GitHub user id>. No address is stored. Each
// account has one active key: getting a new one revokes the old (within five minutes, like any revocation), which is
// also how a lost key is replaced. No acct: record is written, so the nightly billing walk never sees free sign-ups.
//
// KV (binding KEYS), next to the records keys.ts describes:
//   key:<account>     -> the SHA-256 of the account's current key
//   mailed:<account>  -> {day, n}: emails sent to the address today (expires after two days)
//
// Every route is inert, answering 503, until its secrets are set (see secrets.d.ts), like billing.
import type { Context } from "hono";
import { accountKey, generateKey, hashKey, isPaidPlan, type AccountRecord, type KeyRecord } from "./keys";
import type { AppEnv } from "./middleware";
import { bumpDay, utcDay } from "./usage";

/** The host GitHub's callback is registered for; GitHub sign-ins on other API hosts are sent here. */
export const KEYS_HOST = "api.visualizedata.dev";
export const KEYS_PAGE = "https://visualizedata.dev/keys/";
export const MAIL_PER_ADDRESS_PER_DAY = 3;
/** Below Resend's free quota of 100 a day, which every sending domain of the account shares. */
export const MAIL_PER_DAY = 80;
/** The UsageCounter that counts emails sent; not a valid account name, so billing never reads it. */
export const MAIL_COUNTER = "~signup-mail";
export const STATE_COOKIE = "__Host-key_state";
const STATE_MAX_AGE_S = 600;
const MAX_BODY_BYTES = 4096;

export const TURNSTILE_VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify";
export const RESEND_EMAILS = "https://api.resend.com/emails";
export const GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize";
export const GITHUB_TOKEN = "https://github.com/login/oauth/access_token";
export const GITHUB_USER = "https://api.github.com/user";
// Resend's verified domain. DMARC on visualizedata.dev is strict (adkim=s), so the From domain must be exactly the
// domain Resend signs as; replies go to the main domain's forwarded hello@.
export const MAIL_FROM = "visualizedata.dev <keys@notify.visualizedata.dev>";
const MAIL_REPLY_TO = "hello@visualizedata.dev";
const USER_AGENT = "datasites-client";

type C = Context<AppEnv>;

const kvOf = (env: Env) => env.KEYS as KVNamespace | undefined;

export function emailEnabled(env: Env): boolean {
  return Boolean(kvOf(env) && env.RESEND_API_KEY && env.TURNSTILE_SECRET && env.EMAIL_PEPPER);
}

export function githubEnabled(env: Env): boolean {
  return Boolean(kvOf(env) && env.GITHUB_CLIENT_ID && env.GITHUB_CLIENT_SECRET);
}

// ---- accounts and keys ---------------------------------------------------------------------------------

// The WHATWG form-validation pattern for one address, which is what the page's <input type="email"> accepts.
const EMAIL = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/;

/** The address as an account is derived from it, or null when it isn't one address. */
export function normalizeEmail(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const address = raw.trim().toLowerCase();
  return address.length <= 254 && EMAIL.test(address) ? address : null;
}

const hex = (bytes: ArrayBuffer) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, "0")).join("");

/** em-<first 32 hex of HMAC-SHA256(pepper, address)>. scripts/keys.mjs `account-for` computes the same. */
export async function emailAccount(pepper: string, address: string): Promise<string> {
  const enc = new TextEncoder();
  // Trimmed, so a pepper piped into `wrangler secret put` with a trailing newline matches the copy keys.mjs reads.
  const key = await crypto.subtle.importKey("raw", enc.encode(pepper.trim()), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return `em-${hex(await crypto.subtle.sign("HMAC", key, enc.encode(address))).slice(0, 32)}`;
}

export const currentKey = (account: string) => `key:${account}`;
export const mailedKey = (account: string) => `mailed:${account}`;

type Issued = { suspended: true } | { suspended: false; key: string; hash: string };

/**
 * Writes a new active key for the account, keeping a paid plan if the account has one. The previous key stays
 * active until commitKey, so a failed email leaves the account as it was (discardKey removes the new one).
 */
export async function issueKey(kv: KVNamespace, account: string, now: Date): Promise<Issued> {
  const record = await kv.get<AccountRecord>(accountKey(account), "json");
  if (record?.status === "suspended") return { suspended: true };
  const key = generateKey();
  const hash = await hashKey(key);
  const keyRecord: KeyRecord = {
    account,
    plan: isPaidPlan(record?.plan) ? record.plan : "free",
    status: "active",
    created_at: now.toISOString(),
  };
  await kv.put(hash, JSON.stringify(keyRecord));
  return { suspended: false, key, hash };
}

/** Makes the new key the account's one key, revoking the one before it. */
export async function commitKey(kv: KVNamespace, account: string, hash: string, now: Date): Promise<void> {
  const previous = await kv.get(currentKey(account));
  if (previous && previous !== hash) {
    const old = await kv.get<KeyRecord>(previous, "json");
    if (old && old.status === "active") {
      await kv.put(previous, JSON.stringify({ ...old, status: "revoked", revoked_at: now.toISOString() } satisfies KeyRecord));
    }
  }
  await kv.put(currentKey(account), hash);
}

export async function discardKey(kv: KVNamespace, hash: string): Promise<void> {
  await kv.delete(hash);
}

// ---- responses -----------------------------------------------------------------------------------------

const API_CORS: Record<string, string> = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, POST, OPTIONS",
  "access-control-allow-headers": "Content-Type",
  "access-control-max-age": "86400",
};

const API_SECURITY: Record<string, string> = {
  "strict-transport-security": "max-age=31536000; includeSubDomains",
  "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer",
};

function answer(status: number, body: Record<string, unknown>, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...API_CORS, ...API_SECURITY, ...extra },
  });
}

/** RFC 9457 problem details; the type links to the keys page's section on the problem. */
function failure(status: number, slug: string, title: string, detail: string, extra: Record<string, string> = {}): Response {
  const res = answer(status, { type: `${KEYS_PAGE}#${slug}`, title, status, detail }, extra);
  res.headers.set("content-type", "application/problem+json");
  return res;
}

const escapeHtml = (s: string) => s.replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);

/** A small self-contained page for the GitHub path, which the browser lands on. No scripts; inline styles only. */
export function page(status: number, title: string, body: string, extra: Record<string, string> = {}): Response {
  const html = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>${escapeHtml(title)} · visualizedata.dev</title>
<style>
body{font:16px/1.55 system-ui,sans-serif;margin:0;background:#faf9f6;color:#1d2433}
main{max-width:44rem;margin:0 auto;padding:3rem 1.25rem}
h1{font-size:1.6rem;margin:0 0 1rem}
code{font:0.95rem ui-monospace,Menlo,Consolas,monospace}
.key{display:block;padding:0.9rem 1rem;background:#fff;border:1px solid #c9ccd3;border-radius:6px;user-select:all;overflow-wrap:anywhere}
a{color:#1f4f8f}
</style>
</head>
<body><main>
<h1>${escapeHtml(title)}</h1>
${body}
<p><a href="${KEYS_PAGE}">Back to API keys</a></p>
</main></body>
</html>
`;
  return new Response(html, {
    status,
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "no-store",
      "strict-transport-security": "max-age=31536000; includeSubDomains",
      "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
      "x-content-type-options": "nosniff",
      // The callback URL carries GitHub's code; never send it on.
      "referrer-policy": "no-referrer",
      ...extra,
    },
  });
}

const clientIp = (c: C) => c.req.header("cf-connecting-ip") ?? "unknown";

async function underIpLimit(c: C): Promise<boolean> {
  const limiter = c.env.RL_SIGNUP as RateLimit | undefined;
  return !limiter || (await limiter.limit({ key: `signup:${clientIp(c)}` })).success;
}

function isDev(c: C): boolean {
  const host = new URL(c.req.url).hostname;
  return host === "localhost" || host === "127.0.0.1" || host.endsWith(".workers.dev") || c.env.ENV === "development";
}

// ---- GET /keys ------------------------------------------------------------------------------------------

export function status(c: C): Response {
  return answer(200, {
    email: emailEnabled(c.env),
    github: githubEnabled(c.env),
    limits: { emails_per_address_per_day: MAIL_PER_ADDRESS_PER_DAY },
    page: KEYS_PAGE,
  });
}

export function preflight(): Response {
  return new Response(null, { status: 204, headers: { ...API_CORS, ...API_SECURITY } });
}

// ---- POST /keys/email -----------------------------------------------------------------------------------

async function readForm(c: C): Promise<Record<string, unknown> | null> {
  const length = Number(c.req.header("content-length") ?? "0");
  if (length > MAX_BODY_BYTES) return null;
  const text = await c.req.text();
  if (text.length > MAX_BODY_BYTES) return null;
  const type = c.req.header("content-type") ?? "";
  if (type.includes("application/json")) {
    try {
      const body = JSON.parse(text);
      return body && typeof body === "object" && !Array.isArray(body) ? (body as Record<string, unknown>) : null;
    } catch {
      return null;
    }
  }
  return Object.fromEntries(new URLSearchParams(text));
}

/** Cloudflare's server-side Turnstile check. Throws when Cloudflare can't be reached. */
export async function turnstileOk(secret: string, token: string, ip: string): Promise<boolean> {
  const body = new URLSearchParams({ secret, response: token });
  if (ip !== "unknown") body.set("remoteip", ip);
  const res = await fetch(TURNSTILE_VERIFY, { method: "POST", body });
  if (!res.ok) throw new Error(`Turnstile answered ${res.status}`);
  return ((await res.json()) as { success?: unknown }).success === true;
}

export function keyEmail(key: string): { subject: string; text: string } {
  return {
    subject: "Your API key for the open data collection",
    text: [
      "Here is your API key:",
      "",
      `    ${key}`,
      "",
      "It works on the API of every site in the collection (api.<site>, for example api.climatedata.dev) and on the",
      "MCP server at https://mcp.visualizedata.dev/mcp. Send it in a header:",
      "",
      `    Authorization: Bearer ${key}`,
      "",
      "or X-API-Key. It allows 600 requests a minute; without a key the limit is 120.",
      "",
      "Keep it private. Getting a new key revokes this one, so if you lose it, sign up again with this address.",
      `More: ${KEYS_PAGE}`,
      "",
      "If you didn't ask for this, someone typed your address; you can ignore this email, and nothing else will be sent.",
      "",
    ].join("\n"),
  };
}

type Sent = "sent" | "quota" | "failed";

export async function sendKey(apiKey: string, to: string, key: string, account: string): Promise<Sent> {
  const { subject, text } = keyEmail(key);
  const res = await fetch(RESEND_EMAILS, {
    method: "POST",
    headers: {
      authorization: `Bearer ${apiKey}`,
      "content-type": "application/json",
      "user-agent": USER_AGENT,
      // A retried request within Resend's window sends once.
      "idempotency-key": `${account}-${key.slice(-12)}`,
    },
    body: JSON.stringify({ from: MAIL_FROM, to: [to], reply_to: MAIL_REPLY_TO, subject, text }),
  });
  if (res.ok) return "sent";
  const detail = await res.text().catch(() => "");
  console.error(`resend ${res.status}: ${detail.slice(0, 300)}`);
  return res.status === 429 ? "quota" : "failed";
}

const TOMORROW = "Try again tomorrow, or sign in with GitHub instead.";

export async function emailSignup(c: C): Promise<Response> {
  const env = c.env;
  const kv = kvOf(env);
  if (!kv || !emailEnabled(env)) {
    return failure(503, "unavailable", "Email sign-up is not available", "Email sign-up isn't switched on here yet.");
  }
  const form = await readForm(c);
  if (!form) return failure(400, "bad-request", "Bad request", "Send email and cf-turnstile-response as a form or JSON, under 4 KB.");
  if (!(await underIpLimit(c))) {
    return failure(429, "rate-limited", "Too many sign-ups", "Too many sign-ups from this address. Wait a minute and try again.", { "retry-after": "60" });
  }
  const address = normalizeEmail(form.email);
  if (!address) return failure(400, "bad-email", "Not an email address", "Enter one email address, such as you@example.org.");
  const token = form["cf-turnstile-response"];
  if (typeof token !== "string" || token === "" || token.length > 2048) {
    return failure(400, "bad-check", "Missing check", "The page's bot check didn't finish. Reload the page and try again.");
  }
  try {
    if (!(await turnstileOk(env.TURNSTILE_SECRET!, token, clientIp(c)))) {
      return failure(403, "bad-check", "Check failed", "The bot check failed or expired. Reload the page and try again.");
    }
  } catch (err) {
    console.error(`turnstile: ${err instanceof Error ? err.message : String(err)}`);
    return failure(502, "unavailable", "Check unavailable", "The bot check couldn't be verified. Try again shortly.");
  }

  const now = new Date();
  const day = utcDay(now.getTime());
  const account = await emailAccount(env.EMAIL_PEPPER!, address);
  const mailed = await kv.get<{ day: string; n: number }>(mailedKey(account), "json");
  const sentToday = mailed?.day === day ? mailed.n : 0;
  if (sentToday >= MAIL_PER_ADDRESS_PER_DAY) {
    return failure(429, "address-limit", "Too many emails to this address", `We send at most ${MAIL_PER_ADDRESS_PER_DAY} keys a day to one address. ${TOMORROW}`);
  }

  const issued = await issueKey(kv, account, now);
  if (issued.suspended) {
    return failure(403, "suspended", "Account suspended", `This account is suspended. Write to ${MAIL_REPLY_TO} if you think that's a mistake.`);
  }
  // Counted before sending, so the cap holds even when sends race; a failed send still uses one.
  const sentByAll = await bumpDay(env, MAIL_COUNTER, day);
  if (sentByAll !== null && sentByAll > MAIL_PER_DAY) {
    await discardKey(kv, issued.hash);
    return failure(429, "daily-limit", "Sign-ups are full for today", `Email sign-ups have reached today's limit. ${TOMORROW}`);
  }

  const sent = await sendKey(env.RESEND_API_KEY!, address, issued.key, account);
  if (sent !== "sent") {
    await discardKey(kv, issued.hash);
    return sent === "quota"
      ? failure(429, "daily-limit", "Sign-ups are full for today", `Email sign-ups have reached today's limit. ${TOMORROW}`)
      : failure(502, "send-failed", "Email not sent", "We couldn't send the email. Try again shortly.");
  }
  await commitKey(kv, account, issued.hash, now);
  await kv.put(mailedKey(account), JSON.stringify({ day, n: sentToday + 1 }), { expirationTtl: 2 * 86_400 });
  return answer(202, {
    status: "sent",
    detail: "Check your inbox for your key. It can take a minute to arrive, and a minute more to start working.",
  });
}

// ---- GitHub ---------------------------------------------------------------------------------------------

function base64url(bytes: Uint8Array): string {
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function cookie(c: C, name: string): string | undefined {
  for (const part of (c.req.header("cookie") ?? "").split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return v.join("=");
  }
  return undefined;
}

const clearState = `${STATE_COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=0`;

function callbackUrl(c: C): string {
  return `${new URL(c.req.url).origin}/keys/github/callback`;
}

export function githubStart(c: C): Response {
  if (!githubEnabled(c.env)) {
    return page(503, "GitHub sign-in is not available", "<p>Signing in with GitHub isn't switched on here yet.</p>");
  }
  const url = new URL(c.req.url);
  if (url.hostname !== KEYS_HOST && !isDev(c)) return Response.redirect(`https://${KEYS_HOST}/keys/github`, 302);
  const state = base64url(crypto.getRandomValues(new Uint8Array(16)));
  const target = new URL(GITHUB_AUTHORIZE);
  target.searchParams.set("client_id", c.env.GITHUB_CLIENT_ID!);
  target.searchParams.set("redirect_uri", callbackUrl(c));
  target.searchParams.set("state", state);
  target.searchParams.set("allow_signup", "true");
  return new Response(null, {
    status: 302,
    headers: {
      location: target.href,
      "cache-control": "no-store",
      "set-cookie": `${STATE_COOKIE}=${state}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=${STATE_MAX_AGE_S}`,
      "referrer-policy": "no-referrer",
    },
  });
}

/** The GitHub user id behind an authorization code, or a reason it couldn't be had. */
export async function githubUser(env: Env, code: string, redirectUri: string): Promise<{ id: number; token: string } | { error: string }> {
  const res = await fetch(GITHUB_TOKEN, {
    method: "POST",
    headers: { accept: "application/json", "content-type": "application/x-www-form-urlencoded", "user-agent": USER_AGENT },
    body: new URLSearchParams({ client_id: env.GITHUB_CLIENT_ID!, client_secret: env.GITHUB_CLIENT_SECRET!, code, redirect_uri: redirectUri }),
  });
  const grant = (await res.json().catch(() => ({}))) as { access_token?: unknown; error?: unknown };
  if (!res.ok || typeof grant.access_token !== "string") return { error: typeof grant.error === "string" ? grant.error : `token ${res.status}` };
  const token = grant.access_token;
  const user = await fetch(GITHUB_USER, {
    headers: { authorization: `Bearer ${token}`, accept: "application/vnd.github+json", "user-agent": USER_AGENT },
  });
  const body = (await user.json().catch(() => ({}))) as { id?: unknown };
  if (!user.ok || typeof body.id !== "number" || !Number.isSafeInteger(body.id) || body.id <= 0) {
    return { error: `user ${user.status}` };
  }
  return { id: body.id, token };
}

/** Revokes the GitHub token once the user id is read: nothing else is ever done with it. Best effort. */
export async function revokeGithubToken(env: Env, token: string): Promise<void> {
  const basic = btoa(`${env.GITHUB_CLIENT_ID}:${env.GITHUB_CLIENT_SECRET}`);
  const res = await fetch(`https://api.github.com/applications/${encodeURIComponent(env.GITHUB_CLIENT_ID!)}/token`, {
    method: "DELETE",
    headers: { authorization: `Basic ${basic}`, accept: "application/vnd.github+json", "user-agent": USER_AGENT, "content-type": "application/json" },
    body: JSON.stringify({ access_token: token }),
  });
  if (!res.ok && res.status !== 404) console.error(`github token revoke: ${res.status}`);
}

function later(c: C, work: Promise<unknown>): void {
  try {
    c.executionCtx.waitUntil(work.catch(() => {}));
  } catch {
    work.catch(() => {});
  }
}

export async function githubCallback(c: C): Promise<Response> {
  const env = c.env;
  const kv = kvOf(env);
  const fail = (status: number, title: string, text: string) =>
    page(status, title, `<p>${escapeHtml(text)}</p>`, { "set-cookie": clearState });
  if (!kv || !githubEnabled(env)) return fail(503, "GitHub sign-in is not available", "Signing in with GitHub isn't switched on here yet.");
  if (!(await underIpLimit(c))) return fail(429, "Too many sign-ins", "Too many sign-ins from this address. Wait a minute and try again.");

  const params = new URL(c.req.url).searchParams;
  if (params.get("error") === "access_denied") return fail(400, "Sign-in cancelled", "You cancelled the GitHub sign-in, so no key was made.");
  const state = params.get("state");
  const code = params.get("code");
  const expected = cookie(c, STATE_COOKIE);
  if (!state || !code || !expected || state !== expected) {
    return fail(400, "Sign-in expired", "This sign-in link has expired or was already used. Start again from the keys page.");
  }

  let user;
  try {
    user = await githubUser(env, code, callbackUrl(c));
  } catch (err) {
    console.error(`github: ${err instanceof Error ? err.message : String(err)}`);
    return fail(502, "GitHub unavailable", "We couldn't reach GitHub. Try again shortly.");
  }
  if ("error" in user) {
    console.warn(`github sign-in refused: ${user.error}`);
    return fail(400, "Sign-in failed", "GitHub didn't accept this sign-in (it may have been used already). Start again from the keys page.");
  }
  later(c, revokeGithubToken(env, user.token));

  const account = `gh-${user.id}`;
  const now = new Date();
  const issued = await issueKey(kv, account, now);
  if (issued.suspended) {
    return fail(403, "Account suspended", `This account is suspended. Write to ${MAIL_REPLY_TO} if you think that's a mistake.`);
  }
  await commitKey(kv, account, issued.hash, now);
  return page(
    200,
    "Your API key",
    `<p>This is the only time it is shown. Copy it now and keep it private; any key you had before is revoked.</p>
<code class="key">${escapeHtml(issued.key)}</code>
<p>Send it as <code>Authorization: Bearer &lt;key&gt;</code> or <code>X-API-Key</code> to the API of any site in the collection
(for example <code>api.climatedata.dev</code>) or to the MCP server at <code>https://mcp.visualizedata.dev/mcp</code>.
It allows 600 requests a minute and can take a minute to start working. If you lose it, sign in again for a new one.</p>`,
    { "set-cookie": clearState },
  );
}
