// Who is calling, and whether this tool call fits their limit.
//
// Keys are the API's own (dk_live_..., sent as Authorization: Bearer or X-API-Key), checked with the API's code, so a
// revoked key or suspended account stops working here within the same five minutes. Without a key a caller is
// keyless: limited per IP address, except Claude's connectors, which call from Anthropic's cloud for every user and
// so share one limit across those ranges. Only tool calls are limited and counted; initialize and tools/list are free.
import { hashKey, isCached, KEY_PATTERN, lookupKey, presentedKey, type Plan } from "@datasites/api/keys";
import { KEYS_PAGE } from "@datasites/api/signup";
import { countRequest, utcDay, writeDataPoint } from "@datasites/api/usage";

/**
 * Where Claude's connectors (claude.ai, Claude Desktop, the mobile apps) call MCP servers from, per Anthropic's
 * "IP addresses" documentation, checked 2026-12-05. Claude Code, VS Code and Cursor call from the user's own machine.
 */
export const SHARED_RANGES: Record<string, readonly string[]> = {
  anthropic: ["160.79.104.0/21", "153.61.208.0/20"],
};

function ipv4(ip: string): number | null {
  const parts = ip.split(".");
  if (parts.length !== 4) return null;
  let n = 0;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part) || Number(part) > 255) return null;
    n = n * 256 + Number(part);
  }
  return n;
}

function inRange(ip: number, cidr: string): boolean {
  const [base, bits] = cidr.split("/") as [string, string];
  const start = ipv4(base)!;
  const size = 2 ** (32 - Number(bits));
  return ip >= start && ip < start + size;
}

/** The vendor whose shared range the address is in, or null. */
export function sharedRange(ip: string): string | null {
  const n = ipv4(ip);
  if (n === null) return null;
  for (const [vendor, ranges] of Object.entries(SHARED_RANGES)) {
    if (ranges.some((cidr) => inRange(n, cidr))) return vendor;
  }
  return null;
}

export interface Caller {
  plan: Plan;
  account: string | null;
  ip: string;
  /** Set for keyless callers in a shared vendor range. */
  shared: string | null;
}

export const CORS_HEADERS: Record<string, string> = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, POST, DELETE, OPTIONS",
  "access-control-allow-headers": "Authorization, X-API-Key, Content-Type, Accept, Mcp-Protocol-Version, Mcp-Session-Id, Last-Event-ID",
  "access-control-expose-headers": "Mcp-Session-Id, Mcp-Protocol-Version, Retry-After, X-Plan",
  "access-control-max-age": "86400",
};

export function problem(status: number, title: string, detail: string, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify({ title, status, detail }), {
    status,
    headers: { "content-type": "application/problem+json", "cache-control": "no-store", ...CORS_HEADERS, ...headers },
  });
}

const KEY_HINT =
  "Send a datasites API key as the X-API-Key header (or Authorization: Bearer <key>), or send no key to use the keyless limit.";

/**
 * The caller, or the response that refuses them. Mirrors the API's authenticate middleware:
 * a malformed, unknown or revoked key is 401; a suspended account is 403; a KV failure is 503. A key lookup that
 * misses the isolate cache is first charged to the address's keyless limit, so random keys can't flood KV.
 * There is deliberately no WWW-Authenticate header: it would send MCP clients looking for an OAuth server.
 */
export async function identify(req: Request, env: Env): Promise<{ caller: Caller } | { response: Response }> {
  const ip = req.headers.get("cf-connecting-ip") ?? "unknown";
  const keyless: Caller = { plan: "anonymous", account: null, ip, shared: sharedRange(ip) };
  const key = presentedKey(req.headers);
  const kv = env.KEYS as KVNamespace | undefined;
  if (key === undefined || !kv) return { caller: keyless };

  if (key === "" || !KEY_PATTERN.test(key)) return { response: problem(401, "Invalid API key", `That is not a valid API key. ${KEY_HINT}`) };

  const hash = await hashKey(key);
  if (!isCached(hash)) {
    const limiter = env.MCP_ANON as RateLimit | undefined;
    if (limiter && !(await limiter.limit({ key: `auth:${ip}` })).success) {
      return { response: problem(429, "Too many requests", "Too many key lookups from this address.", { "retry-after": "60" }) };
    }
  }
  let principal;
  try {
    principal = await lookupKey(kv, hash);
  } catch (err) {
    console.error(`key lookup failed: ${err instanceof Error ? err.message : String(err)}`);
    return { response: problem(503, "Authentication temporarily unavailable", "Try again shortly, or send no key.", { "retry-after": "5" }) };
  }
  if (!principal) return { response: problem(401, "Invalid API key", `This API key is unknown or has been revoked. ${KEY_HINT}`) };
  if (principal.status === "suspended") return { response: problem(403, "Account suspended", "This API key is valid, but its account is suspended.") };
  return { caller: { plan: principal.plan, account: principal.account, ip, shared: null } };
}

/** Charges one tool call to the caller's limit. Returns null when it fits, or the message to give the model. */
export async function charge(env: Env, caller: Caller): Promise<string | null> {
  let limiter: RateLimit | undefined;
  let key: string;
  let message: string;
  if (caller.account) {
    limiter = (caller.plan === "pro" ? env.RL_PRO : env.RL_FREE) as RateLimit | undefined;
    key = `acct:${caller.account}`; // the API's key format, so API and MCP calls share the account's limit
    message = `This API key's ${caller.plan} plan limit was reached. Wait a minute and try again.`;
  } else if (caller.shared) {
    limiter = env.MCP_SHARED as RateLimit | undefined;
    key = `shared:${caller.shared}`;
    message =
      "The keyless limit shared by everyone using this server from Claude (300 tool calls a minute) is used up. " +
      `Wait a minute and try again, or add a free datasites API key (${KEYS_PAGE}) to this connector as its X-API-Key header.`;
  } else {
    limiter = env.MCP_ANON as RateLimit | undefined;
    key = `ip:${caller.ip}`;
    message =
      "The keyless limit for this address (120 tool calls a minute) is used up. Wait a minute and try again, " +
      `or send a free datasites API key (${KEYS_PAGE}) as the X-API-Key header.`;
  }
  if (!limiter) return null;
  return (await limiter.limit({ key })).success ? null : message;
}

/**
 * After a tool call: an Analytics Engine point for every call and, for keyed calls that succeeded, one increment of
 * the account's daily count (the same counter as its API requests). Errors here never fail the call.
 */
export async function meter(env: Env, caller: Caller, tool: string, ok: boolean, chars: number, colo: string): Promise<void> {
  try {
    writeDataPoint(env, {
      site: "mcp",
      plan: caller.plan,
      account: caller.account,
      method: "TOOL",
      path: tool,
      status: ok ? 200 : 400,
      bytes: chars,
      colo,
    });
    if (caller.account && ok) await countRequest(env, caller.account, utcDay(Date.now()));
  } catch (err) {
    console.error(`usage metering failed: ${err instanceof Error ? err.message : String(err)}`);
  }
}
