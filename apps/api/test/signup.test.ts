import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { app } from "../src/index";
import { accountKey, clearKeyCache, hashKey, KEY_PATTERN } from "../src/keys";
import {
  currentKey,
  emailAccount,
  GITHUB_TOKEN,
  GITHUB_USER,
  MAIL_COUNTER,
  MAIL_PER_ADDRESS_PER_DAY,
  MAIL_PER_DAY,
  normalizeEmail,
  RESEND_EMAILS,
  STATE_COOKIE,
  TURNSTILE_VERIFY,
} from "../src/signup";
import { clearMemo } from "../src/store";
import { utcDay } from "../src/usage";
import { FakeCounterNamespace, FakeKV, FakeLimiter } from "./fakes";
import { seededBucket } from "./fixtures";

const PEPPER = "test-pepper";
let kv: FakeKV;
let limiter: FakeLimiter;
let counters: FakeCounterNamespace;
let secrets: Record<string, string>;
let calls: { url: string; init?: RequestInit }[];
let turnstile: boolean;
let resendStatus: number;
let githubId: unknown;

function env(): Env {
  return {
    DATA: seededBucket().asBucket(),
    ENV: "production",
    KEYS: kv.asKV(),
    RL_SIGNUP: limiter.asBinding(),
    USAGE_COUNTER: counters as unknown as DurableObjectNamespace,
    ...secrets,
  } as unknown as Env;
}

function request(path: string, init: RequestInit = {}) {
  return app.request(`http://localhost${path}`, init, env());
}

function signup(email: string, token = "tok") {
  return request("/keys/email", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", "cf-connecting-ip": "203.0.113.9" },
    body: new URLSearchParams({ email, "cf-turnstile-response": token }).toString(),
  });
}

const sentMail = () => calls.filter((c) => c.url === RESEND_EMAILS).map((c) => JSON.parse(String(c.init?.body)));
const keyIn = (text: string) => /dk_live_[a-z2-7]{32}/.exec(text)?.[0];

beforeEach(() => {
  clearMemo();
  clearKeyCache();
  kv = new FakeKV();
  limiter = new FakeLimiter();
  counters = new FakeCounterNamespace();
  secrets = {
    RESEND_API_KEY: "re_test",
    TURNSTILE_SECRET: "ts_test",
    EMAIL_PEPPER: PEPPER,
    GITHUB_CLIENT_ID: "Iv1.client",
    GITHUB_CLIENT_SECRET: "gh_secret",
  };
  calls = [];
  turnstile = true;
  resendStatus = 200;
  githubId = 4242;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      if (url === TURNSTILE_VERIFY) return Response.json({ success: turnstile });
      if (url === RESEND_EMAILS) return resendStatus === 200 ? Response.json({ id: "email_1" }) : Response.json({ name: "x" }, { status: resendStatus });
      if (url === GITHUB_TOKEN) {
        const code = new URLSearchParams(String(init?.body)).get("code");
        return code === "good" ? Response.json({ access_token: "gho_token" }) : Response.json({ error: "bad_verification_code" });
      }
      if (url === GITHUB_USER) return Response.json({ id: githubId, login: "someone" });
      if (url.startsWith("https://api.github.com/applications/")) return new Response(null, { status: 204 });
      throw new Error(`unexpected fetch ${url}`);
    }),
  );
});

afterEach(() => vi.unstubAllGlobals());

describe("GET /keys", () => {
  it("says which ways in are switched on", async () => {
    expect(await (await request("/keys")).json()).toMatchObject({ email: true, github: true });
    secrets = {};
    expect(await (await request("/keys")).json()).toMatchObject({ email: false, github: false });
  });
});

describe("email addresses", () => {
  it("normalizes one address and refuses anything else", () => {
    expect(normalizeEmail("  You@Example.ORG ")).toBe("you@example.org");
    expect(normalizeEmail("a+tag@sub.example.co.uk")).toBe("a+tag@sub.example.co.uk");
    for (const bad of ["", "you", "you@", "@example.org", "a@b", "a@b.org, c@d.org", "a b@c.org", "a@b.org\nBcc: x@y.org", 7, null]) {
      expect(normalizeEmail(bad)).toBeNull();
    }
    expect(normalizeEmail(`${"a".repeat(250)}@b.org`)).toBeNull();
  });

  it("derives a stable account from the address and the pepper, not the address alone", async () => {
    const a = await emailAccount(PEPPER, "you@example.org");
    expect(a).toMatch(/^em-[0-9a-f]{32}$/);
    expect(await emailAccount(PEPPER, "you@example.org")).toBe(a);
    expect(await emailAccount("other", "you@example.org")).not.toBe(a);
  });
});

describe("POST /keys/email", () => {
  it("emails a working key and never puts it in the response", async () => {
    const res = await signup("You@Example.org");
    expect(res.status).toBe(202);
    expect(res.headers.get("access-control-allow-origin")).toBe("*");
    expect(res.headers.get("cache-control")).toBe("no-store");
    const text = await res.text();
    expect(keyIn(text)).toBeUndefined();

    const [mail] = sentMail();
    expect(mail.to).toEqual(["you@example.org"]);
    expect(mail.from).toContain("keys@notify.visualizedata.dev");
    expect(mail.reply_to).toBe("hello@visualizedata.dev");
    const key = keyIn(mail.text)!;
    expect(key).toMatch(KEY_PATTERN);

    // Turnstile was checked with the secret and the caller's IP.
    const check = new URLSearchParams(String(calls.find((c) => c.url === TURNSTILE_VERIFY)!.init!.body));
    expect(check.get("secret")).toBe("ts_test");
    expect(check.get("remoteip")).toBe("203.0.113.9");

    // The key authenticates on the API at the free plan, and no address is stored anywhere.
    const api = await app.request("http://localhost/v1?site=climatedata", { headers: { "x-api-key": key } }, env());
    expect(api.status).toBe(200);
    expect(api.headers.get("x-plan")).toBe("free");
    expect(JSON.stringify([...kv.values.entries()])).not.toContain("example.org");
    // No acct: record, so the nightly billing walk never reads free sign-ups.
    expect([...kv.values.keys()].some((k) => k.startsWith("acct:"))).toBe(false);
  });

  it("revokes the previous key when the same address signs up again", async () => {
    await signup("you@example.org");
    await signup("YOU@example.org");
    const [first, second] = sentMail().map((m) => keyIn(m.text)!);
    expect(first).not.toBe(second);
    const account = await emailAccount(PEPPER, "you@example.org");
    expect(kv.json(await hashKey(first!))).toMatchObject({ status: "revoked" });
    expect(kv.json(await hashKey(second!))).toMatchObject({ status: "active", account });
    expect(kv.values.get(currentKey(account))!.value).toBe(await hashKey(second!));
  });

  it("keeps a pro account's plan on its new key", async () => {
    const account = await emailAccount(PEPPER, "pro@example.org");
    await kv.put(accountKey(account), JSON.stringify({ account, plan: "pro", status: "active", updated_at: "2026-12-01T00:00:00Z" }));
    await signup("pro@example.org");
    const key = keyIn(sentMail()[0].text)!;
    expect(kv.json(await hashKey(key))).toMatchObject({ plan: "pro" });
  });

  it("refuses a suspended account without sending anything", async () => {
    const account = await emailAccount(PEPPER, "bad@example.org");
    await kv.put(accountKey(account), JSON.stringify({ account, plan: "free", status: "suspended", updated_at: "2026-12-01T00:00:00Z" }));
    const res = await signup("bad@example.org");
    expect(res.status).toBe(403);
    expect(sentMail()).toHaveLength(0);
  });

  it("refuses a bad address, a missing check and a failed check before sending", async () => {
    expect((await signup("not-an-address")).status).toBe(400);
    expect((await signup("you@example.org", "")).status).toBe(400);
    turnstile = false;
    const res = await signup("you@example.org");
    expect(res.status).toBe(403);
    expect(res.headers.get("content-type")).toBe("application/problem+json");
    expect(sentMail()).toHaveLength(0);
    expect(kv.values.size).toBe(0);
  });

  it(`sends at most ${MAIL_PER_ADDRESS_PER_DAY} emails a day to one address`, async () => {
    for (let i = 0; i < MAIL_PER_ADDRESS_PER_DAY; i++) expect((await signup("you@example.org")).status).toBe(202);
    const res = await signup("you@example.org");
    expect(res.status).toBe(429);
    expect(((await res.json()) as { type: string }).type).toContain("#address-limit");
    expect(sentMail()).toHaveLength(MAIL_PER_ADDRESS_PER_DAY);
  });

  it("applies the per-IP limiter before anything else", async () => {
    limiter.allow = false;
    const res = await signup("you@example.org");
    expect(res.status).toBe(429);
    expect(res.headers.get("retry-after")).toBe("60");
    expect(limiter.calls).toEqual(["signup:203.0.113.9"]);
    expect(calls).toHaveLength(0);
  });

  it(`stops at ${MAIL_PER_DAY} emails a day overall and leaves no key behind`, async () => {
    const day = utcDay(Date.now());
    const stub = counters.get(counters.idFromName(MAIL_COUNTER));
    for (let i = 0; i < MAIL_PER_DAY; i++) {
      await stub.fetch("https://usage-counter/increment", { method: "POST", body: JSON.stringify({ day, n: 1 }) });
    }
    const res = await signup("late@example.org");
    expect(res.status).toBe(429);
    expect(((await res.json()) as { type: string }).type).toContain("#daily-limit");
    expect(sentMail()).toHaveLength(0);
    expect([...kv.values.keys()].filter((k) => /^[0-9a-f]{64}$/.test(k))).toHaveLength(0);
  });

  it("removes the new key and keeps the old one when the email can't be sent", async () => {
    await signup("you@example.org");
    const first = keyIn(sentMail()[0].text)!;
    resendStatus = 500;
    expect((await signup("you@example.org")).status).toBe(502);
    resendStatus = 429;
    const quota = await signup("you@example.org");
    expect(quota.status).toBe(429);
    expect(((await quota.json()) as { type: string }).type).toContain("#daily-limit");
    expect(kv.json(await hashKey(first))).toMatchObject({ status: "active" });
    // Only the first key is left.
    expect([...kv.values.keys()].filter((k) => /^[0-9a-f]{64}$/.test(k))).toEqual([await hashKey(first)]);
  });

  it("answers 503 without its secrets, and the API's own routes are untouched", async () => {
    delete secrets.RESEND_API_KEY;
    expect((await signup("you@example.org")).status).toBe(503);
    expect(calls).toHaveLength(0);
    expect((await app.request("http://localhost/v1?site=climatedata", {}, env())).status).toBe(200);
  });

  it("answers CORS preflights for the form", async () => {
    const res = await request("/keys/email", { method: "OPTIONS" });
    expect(res.status).toBe(204);
    expect(res.headers.get("access-control-allow-methods")).toContain("POST");
  });
});

describe("GitHub sign-in", () => {
  async function start() {
    const res = await request("/keys/github");
    expect(res.status).toBe(302);
    const location = new URL(res.headers.get("location")!);
    const cookie = res.headers.get("set-cookie")!;
    return { location, cookie, state: location.searchParams.get("state")! };
  }

  function callback(query: Record<string, string>, cookie?: string) {
    return request(`/keys/github/callback?${new URLSearchParams(query)}`, {
      headers: { "cf-connecting-ip": "203.0.113.9", ...(cookie ? { cookie } : {}) },
    });
  }

  it("asks GitHub for no scopes and sets a short-lived state cookie", async () => {
    const { location, cookie, state } = await start();
    expect(location.origin + location.pathname).toBe("https://github.com/login/oauth/authorize");
    expect(location.searchParams.get("client_id")).toBe("Iv1.client");
    expect(location.searchParams.get("redirect_uri")).toBe("http://localhost/keys/github/callback");
    expect(location.searchParams.has("scope")).toBe(false);
    expect(state.length).toBeGreaterThanOrEqual(20);
    expect(cookie).toContain(`${STATE_COOKIE}=${state}`);
    expect(cookie).toMatch(/HttpOnly/);
    expect(cookie).toMatch(/Secure/);
    expect(cookie).toMatch(/Max-Age=600/);
  });

  it("sends GitHub sign-ins on other API hosts to the registered one", async () => {
    const res = await app.request("https://api.climatedata.dev/keys/github", {}, env());
    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("https://api.visualizedata.dev/keys/github");
  });

  it("shows a working key once, uncached, and revokes the GitHub token", async () => {
    const { state } = await start();
    const res = await callback({ code: "good", state }, `${STATE_COOKIE}=${state}`);
    expect(res.status).toBe(200);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("referrer-policy")).toBe("no-referrer");
    expect(res.headers.get("content-security-policy")).toContain("default-src 'none'");
    expect(res.headers.get("set-cookie")).toContain("Max-Age=0");
    const key = keyIn(await res.text())!;
    expect(kv.json(await hashKey(key))).toMatchObject({ account: "gh-4242", plan: "free", status: "active" });
    // The code exchange carried the same redirect_uri, and the token was revoked afterwards.
    expect(new URLSearchParams(String(calls.find((c) => c.url === GITHUB_TOKEN)!.init!.body)).get("redirect_uri")).toBe(
      "http://localhost/keys/github/callback",
    );
    expect(calls.some((c) => c.url === "https://api.github.com/applications/Iv1.client/token" && c.init?.method === "DELETE")).toBe(true);
    const api = await app.request("http://localhost/v1?site=climatedata", { headers: { authorization: `Bearer ${key}` } }, env());
    expect(api.headers.get("x-plan")).toBe("free");
  });

  it("signing in again replaces the key", async () => {
    const one = await start();
    const first = keyIn(await (await callback({ code: "good", state: one.state }, `${STATE_COOKIE}=${one.state}`)).text())!;
    const two = await start();
    const second = keyIn(await (await callback({ code: "good", state: two.state }, `${STATE_COOKIE}=${two.state}`)).text())!;
    expect(kv.json(await hashKey(first))).toMatchObject({ status: "revoked" });
    expect(kv.json(await hashKey(second))).toMatchObject({ status: "active" });
  });

  it("refuses a missing or mismatched state before calling GitHub", async () => {
    const { state } = await start();
    for (const [query, cookie] of [
      [{ code: "good", state }, undefined],
      [{ code: "good", state }, `${STATE_COOKIE}=other`],
      [{ code: "good" }, `${STATE_COOKIE}=${state}`],
    ] as const) {
      const res = await callback(query, cookie);
      expect(res.status).toBe(400);
      expect(keyIn(await res.text())).toBeUndefined();
    }
    expect(calls.some((c) => c.url === GITHUB_TOKEN)).toBe(false);
  });

  it("refuses a code GitHub rejects (a replayed one) and makes no key", async () => {
    const { state } = await start();
    const res = await callback({ code: "used", state }, `${STATE_COOKIE}=${state}`);
    expect(res.status).toBe(400);
    expect(keyIn(await res.text())).toBeUndefined();
    expect(kv.values.size).toBe(0);
  });

  it("handles a cancelled sign-in and a bad user id", async () => {
    const cancelled = await callback({ error: "access_denied", state: "x" });
    expect(cancelled.status).toBe(400);
    expect(await cancelled.text()).toContain("cancelled");
    githubId = "4242";
    const { state } = await start();
    expect((await callback({ code: "good", state }, `${STATE_COOKIE}=${state}`)).status).toBe(400);
    expect(kv.values.size).toBe(0);
  });

  it("refuses a suspended GitHub account", async () => {
    await kv.put(accountKey("gh-4242"), JSON.stringify({ account: "gh-4242", plan: "free", status: "suspended", updated_at: "2026-12-01T00:00:00Z" }));
    const { state } = await start();
    const res = await callback({ code: "good", state }, `${STATE_COOKIE}=${state}`);
    expect(res.status).toBe(403);
    expect(keyIn(await res.text())).toBeUndefined();
  });

  it("answers 503 without its secrets", async () => {
    delete secrets.GITHUB_CLIENT_SECRET;
    expect((await request("/keys/github")).status).toBe(503);
    expect((await callback({ code: "good", state: "x" }, `${STATE_COOKIE}=x`)).status).toBe(503);
  });
});

describe("when a service or a request is broken", () => {
  const json = (body: string) => request("/keys/email", { method: "POST", headers: { "content-type": "application/json" }, body });

  it("takes the form as JSON, and refuses JSON that is not an object", async () => {
    const res = await json(JSON.stringify({ email: "a@example.org", "cf-turnstile-response": "tok" }));
    expect(res.status).toBeLessThan(300);
    expect(sentMail()).toHaveLength(1);
    for (const body of ["{", "[]", "null"]) expect((await json(body)).status).toBeGreaterThanOrEqual(400);
    expect(sentMail()).toHaveLength(1);
  });

  it("answers 502 when the bot check or GitHub cannot be reached, and makes no key", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("connection reset"); }));
    expect((await signup("a@example.org")).status).toBe(502);
    const start = await request("/keys/github");
    const state = new URL(start.headers.get("location")!).searchParams.get("state")!;
    const cookie = start.headers.get("set-cookie")!.split(";")[0]!;
    const back = await request(`/keys/github/callback?code=good&state=${state}`, { headers: { cookie } });
    expect(back.status).toBe(502);
    expect(await back.text()).toContain("reach GitHub");
    expect([...kv.values.keys()].filter((k) => /^[0-9a-f]{64}$/.test(k))).toHaveLength(0);
    expect(error).toHaveBeenCalledTimes(2);
    error.mockRestore();
  });
});
