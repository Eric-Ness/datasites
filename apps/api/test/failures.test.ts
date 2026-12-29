// What callers get when a part of the service is missing or broken: always an answer, never a leaked error.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import worker, { app } from "../src/index";
import { edgeCache, matchBlob, putBlob } from "../src/cache";
import { clearKeyCache, isCached, lookupKey, LOOKUP_TTL_MS } from "../src/keys";
import { clearMemo } from "../src/store";
import { countRequest, dayUsage, UsageCounter } from "../src/usage";
import { FakeContext, FakeCounterNamespace, FakeKV } from "./fakes";

let error: ReturnType<typeof vi.spyOn>;
beforeEach(() => {
  clearMemo();
  clearKeyCache();
  error = vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the API's own errors", () => {
  const broken = { get: async () => { throw new Error("secret bucket detail"); } };

  it("answers 500 without saying what broke", async () => {
    const res = await app.request("https://api.climatedata.dev/v1/co2-monthly", {}, { DATA: broken, ENV: "production" } as unknown as Env);
    expect(res.status).toBe(500);
    const text = await res.text();
    expect(text).toContain("Something went wrong on our side.");
    expect(text).not.toContain("secret bucket detail");
    expect(error).toHaveBeenCalled();
  });

  it("the freshness cron reports every site it could not read, without throwing", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.useFakeTimers({ toFake: ["setTimeout"] }); // it waits and looks again before reporting
    const ctx = new FakeContext();
    await worker.scheduled({ cron: "*/15 * * * *" } as ScheduledController, { DATA: broken, ENV: "production" } as unknown as Env, ctx.asContext());
    const settled = ctx.settle();
    await vi.runAllTimersAsync();
    await settled;
    vi.useRealTimers();
    expect(warn.mock.lastCall![0]).toContain("freshness problems:");
    expect(warn.mock.lastCall![0]).toContain("climatedata: check failed (secret bucket detail)");
  });
});

describe("edge cache", () => {
  it("does without a cache that throws or is missing, and cancels the unused body", async () => {
    vi.stubGlobal("caches", { get default() { throw new Error("no cache here"); } });
    expect(edgeCache()).toBeNull();
    const cancel = vi.fn();
    await putBlob(new Request("https://x.test/a"), new ReadableStream({ cancel }), 1, "text/plain");
    expect(cancel).toHaveBeenCalled();
  });

  it("treats an entry with no length as a miss", async () => {
    const cancel = vi.fn();
    vi.stubGlobal("caches", { default: { match: async () => new Response(new ReadableStream({ cancel })) } });
    expect(await matchBlob(new Request("https://x.test/a"))).toBeNull();
    expect(cancel).toHaveBeenCalled();
  });
});

describe("usage counts", () => {
  it("reads one account's day, and says so when it cannot", async () => {
    const counters = new FakeCounterNamespace().asBinding();
    await countRequest({ USAGE_COUNTER: counters } as unknown as Env, "acme", "2026-12-01");
    expect(await dayUsage({ USAGE_COUNTER: counters } as unknown as Env, "acme", "2026-12-01")).toMatchObject({ day: "2026-12-01", count: 1 });
    expect(await dayUsage({} as Env, "acme", "2026-12-01")).toBeNull();
    const down = { idFromName: (n: string) => n, get: () => ({ fetch: async () => new Response("", { status: 500 }) }) };
    await expect(dayUsage({ USAGE_COUNTER: down } as unknown as Env, "acme", "2026-12-01")).rejects.toThrow("read failed: 500");
  });

  it("answers 404 for a path it does not have", async () => {
    const counter = new UsageCounter({ storage: {} } as unknown as DurableObjectState, {} as Env);
    expect((await counter.fetch(new Request("https://usage-counter/nothing"))).status).toBe(404);
  });
});

describe("key lookups", () => {
  it("are forgotten after their time, and the oldest goes first when memory is full", async () => {
    const kv = new FakeKV().asKV();
    await lookupKey(kv, "first", 0);
    expect(isCached("first", LOOKUP_TTL_MS - 1)).toBe(true);
    expect(isCached("first", LOOKUP_TTL_MS)).toBe(false);
    await lookupKey(kv, "first", 0);
    let n = 0;
    while (isCached("first", 0) && n < 50_000) await lookupKey(kv, `k${n++}`, 0);
    expect(isCached("first", 0)).toBe(false);
    expect(isCached(`k${n - 1}`, 0)).toBe(true);
  });
});
