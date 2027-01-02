import { afterEach, describe, expect, it, vi } from "vitest";
import { durationMs } from "../src/duration";
import { datasetStatus, FRESHNESS_MEANING, PING_ATTEMPTS, RECHECK_DELAYS_MS, runFreshnessCheck } from "../src/status";
import { clearMemo, R2_RETRY_DELAYS_MS } from "../src/store";
import { keys, type CatalogEntry, type PipelineState } from "../src/types";
import { seededBucket } from "./fixtures";

const entry: CatalogEntry = {
  id: "co2-monthly",
  title: "CO2",
  description: "",
  current: "2026-10-09.aaaaaaaaaa",
  published_at: "2026-10-09T19:30:00Z",
  cadence: "P1M",
  check_every: "P1D",
  sla: "P45D",
  discontinued: false,
  source: { name: "NOAA", url: "", license: "", commercial_ok: true },
  coverage: { start: null, end: null },
};

const now = Date.parse("2026-10-23T15:00:00Z");

function state(overrides: Partial<PipelineState> = {}): PipelineState {
  return {
    checked_at: "2026-10-23T14:23:00Z",
    last_success: "2026-10-23T14:23:00Z",
    last_published: "2026-10-09T19:30:00Z",
    source_updated_at: "2026-10-09T19:23:07Z",
    consecutive_failures: 0,
    last_error: null,
    blocked_version: null,
    ...overrides,
  };
}

describe("datasetStatus", () => {
  it.each([
    ["ok", entry, state()],
    ["pending", entry, null],
    ["failing", entry, state({ consecutive_failures: 3, last_error: "HTTP 503" })],
    ["blocked", entry, state({ blocked_version: "2026-10-10.cccccccccc" })],
    ["late", entry, state({ checked_at: "2026-10-21T08:00:00Z" })],
    ["stale-upstream", entry, state({ source_updated_at: "2026-08-01T00:00:00Z" })],
    ["discontinued", { ...entry, discontinued: true }, state()],
    ["unpublished", { ...entry, current: null }, null],
    ["unpublished", { ...entry, current: null }, state({ checked_at: null, consecutive_failures: 2 })],
    ["failing", { ...entry, current: null }, state({ checked_at: null, consecutive_failures: 3 })],
  ] as const)("classifies %s", (expected, e, s) => {
    expect(datasetStatus(e, s, now).status).toBe(expected);
  });

  it("gives a check a few hours past twice check_every before calling it late", () => {
    // healthdata on 2026-11-16: checked Thursday 12:26, P2D, and Monday's run started 17 minutes late
    const checked = "2026-11-12T12:26:44Z";
    const p2d = { ...entry, check_every: "P2D" };
    const monday = (t: string) => datasetStatus(p2d, state({ checked_at: checked }), Date.parse(`2026-11-16T${t}Z`)).status;
    expect(monday("12:30:00")).toBe("ok");
    expect(monday("18:26:00")).toBe("ok");
    expect(monday("18:30:00")).toBe("late");
  });

  it("does not count one or two failures as failing", () => {
    expect(datasetStatus(entry, state({ consecutive_failures: 2 }), now).status).toBe("ok");
  });
});

describe("runFreshnessCheck (the 15-minute cron)", () => {
  const HC = "https://hc-ping.com/test-uuid";
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    clearMemo();
  });

  /** The URLs pinged, in order. */
  const urls = (ping: { mock: { calls: unknown[][] } }) => ping.mock.calls.map((c) => c[0]);

  function envWith(stateOverrides: Partial<PipelineState>) {
    const r2 = seededBucket();
    r2.putJson(keys.state("climatedata", "co2-monthly"), state(stateOverrides));
    return { DATA: r2.asBucket(), ENV: "production", HEALTHCHECK_URL: HC } as unknown as Env;
  }

  it("pings the success URL when every dataset is healthy", async () => {
    const ping = vi.fn(async () => new Response("OK"));
    vi.stubGlobal("fetch", ping);
    const problems = await runFreshnessCheck(envWith({}), now);
    expect(problems).toEqual([]);
    expect(urls(ping)).toEqual([`${HC}/start`, HC]);
    expect(ping).toHaveBeenLastCalledWith(HC, expect.objectContaining({ method: "POST", body: "all datasets ok" }));
  });

  const old = "2026-10-21T08:00:00Z"; // 55 hours before now; overdue after 54 for a daily dataset
  it.each([
    ["late", { checked_at: old, last_success: old }, `late, last good check ${old}`],
    ["failing", { last_success: old, consecutive_failures: 3, last_error: "HTTP 503" }, `failing, last good check ${old} (HTTP 503)`],
    ["blocked", { last_success: old, blocked_version: "2026-10-22.cccccccccc" }, `blocked, last good check ${old}`],
    ["blocked", { last_success: null, blocked_version: "2026-10-22.cccccccccc" }, "blocked, last good check never"],
  ] as const)("pings /fail, and says the site is up, when a %s dataset is overdue", async (_status, overrides, message) => {
    const ping = vi.fn(async () => new Response("OK"));
    vi.stubGlobal("fetch", ping);
    const problems = await runFreshnessCheck(envWith(overrides), now);
    expect(problems).toEqual([`climatedata/co2-monthly: ${message}`]);
    const [url, init] = ping.mock.calls.at(-1) as unknown as [string, RequestInit];
    expect(url).toBe(`${HC}/fail`);
    expect(init.body).toBe(`climatedata/co2-monthly: ${message}\n\n${FRESHNESS_MEANING}`);
  });

  it.each([
    ["failing", { consecutive_failures: 3, last_error: "HTTP 503" }],
    ["blocked", { blocked_version: "2026-10-23.cccccccccc" }],
  ])("leaves a %s dataset to its ingest check until its data is overdue", async (_status, overrides) => {
    const ping = vi.fn(async () => new Response("OK"));
    vi.stubGlobal("fetch", ping);
    expect(await runFreshnessCheck(envWith(overrides), now)).toEqual([]);
    expect(urls(ping)).toEqual([`${HC}/start`, HC]);
  });

  it("does not page for stale-upstream, which is the source's problem", async () => {
    const ping = vi.fn(async () => new Response("OK"));
    vi.stubGlobal("fetch", ping);
    const problems = await runFreshnessCheck(envWith({ source_updated_at: "2026-08-01T00:00:00Z" }), now);
    expect(problems).toEqual([]);
    expect(ping).toHaveBeenLastCalledWith(HC, expect.anything());
  });

  it("still pings /fail when reading a site throws", async () => {
    const ping = vi.fn(async () => new Response("OK"));
    vi.stubGlobal("fetch", ping);
    const env = envWith({});
    const get = env.DATA.get.bind(env.DATA);
    vi.spyOn(env.DATA, "get").mockImplementation(((key: string) =>
      key === keys.catalog("airdata") ? Promise.reject(new Error("R2 503")) : get(key)) as R2Bucket["get"]);
    const problems = await runFreshnessCheck(env, now, [0, 0]);
    expect(problems).toEqual(["airdata: check failed (R2 503)"]);
    expect(urls(ping)).toEqual([`${HC}/start`, `${HC}/fail`]);
    // Each check tries once, then once per retry delay; the site is checked once, then once per re-check delay.
    const tries = vi.mocked(env.DATA.get).mock.calls.filter(([key]) => key === keys.catalog("airdata")).length;
    expect(tries).toBe(3 * (1 + R2_RETRY_DELAYS_MS.length));
  });

  it("re-checks a site whose reads all failed, and doesn't page if it has recovered", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const ping = vi.fn(async () => new Response("OK"));
    vi.stubGlobal("fetch", ping);
    const env = envWith({});
    const get = env.DATA.get.bind(env.DATA);
    // R2 fails every try of the first check (as on 2026-11-22 00:15 UTC), then answers again.
    let failures = 1 + R2_RETRY_DELAYS_MS.length;
    vi.spyOn(env.DATA, "get").mockImplementation(((key: string) => {
      if (key === keys.catalog("airdata") && failures > 0) {
        failures -= 1;
        return Promise.reject(new Error("get: We encountered an internal error. Please try again. (10001)"));
      }
      return get(key);
    }) as R2Bucket["get"]);
    expect(await runFreshnessCheck(env, now, [0, 0])).toEqual([]);
    expect(urls(ping)).toEqual([`${HC}/start`, HC]);
  });

  it("waits the re-check delays only when a read failed", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("OK")));
    const started = Date.now();
    expect(await runFreshnessCheck(envWith({}), now, [60_000])).toEqual([]);
    expect(Date.now() - started).toBeLessThan(5_000);
    expect(RECHECK_DELAYS_MS.reduce((a, b) => a + b, 0)).toBeLessThan(5 * 60_000); // far inside the 15 min cron limit
  });

  it("rides out a momentary R2 internal error: a read that fails once and then works is not a problem", async () => {
    const ping = vi.fn(async () => new Response("OK"));
    vi.stubGlobal("fetch", ping);
    const env = envWith({});
    const get = env.DATA.get.bind(env.DATA);
    let failed = 0;
    vi.spyOn(env.DATA, "get").mockImplementation(((key: string) => {
      if (key === keys.catalog("airdata") && failed++ === 0) {
        return Promise.reject(new Error("get: We encountered an internal error. Please try again. (10001)"));
      }
      return get(key);
    }) as R2Bucket["get"]);
    const problems = await runFreshnessCheck(env, now);
    expect(problems).toEqual([]);
    expect(urls(ping)).toEqual([`${HC}/start`, HC]);
  });

  it("retries a final ping that fails, then stops", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const ping = vi
      .fn()
      .mockResolvedValueOnce(new Response("OK")) // /start
      .mockRejectedValueOnce(new TypeError("network"))
      .mockResolvedValueOnce(new Response("", { status: 502 }))
      .mockResolvedValueOnce(new Response("OK"));
    vi.stubGlobal("fetch", ping);
    expect(await runFreshnessCheck(envWith({}), now)).toEqual([]);
    expect(urls(ping)).toEqual([`${HC}/start`, HC, HC, HC]);
  });

  it("gives up on a ping after a few attempts without throwing or logging the URL", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const ping = vi.fn(async () => {
      throw new TypeError("network");
    });
    vi.stubGlobal("fetch", ping);
    expect(await runFreshnessCheck(envWith({}), now)).toEqual([]);
    expect(ping).toHaveBeenCalledTimes(2 * PING_ATTEMPTS);
    expect(error.mock.calls.flat().join(" ")).not.toContain("test-uuid");
  });

  it("does not retry a 4xx (a wrong ping URL will not fix itself)", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const ping = vi.fn(async () => new Response("not found", { status: 404 }));
    vi.stubGlobal("fetch", ping);
    await runFreshnessCheck(envWith({}), now);
    expect(ping).toHaveBeenCalledTimes(2);
  });

  it("works without a ping URL configured", async () => {
    const ping = vi.fn();
    vi.stubGlobal("fetch", ping);
    const env = { ...envWith({ consecutive_failures: 5, last_success: old }), HEALTHCHECK_URL: undefined } as Env;
    expect(await runFreshnessCheck(env, now)).toHaveLength(1);
    expect(ping).not.toHaveBeenCalled();
  });
});

describe("durationMs", () => {
  it.each([
    ["PT15M", 15 * 60_000],
    ["PT1H", 3_600_000],
    ["P1D", 86_400_000],
    ["P1W", 7 * 86_400_000],
    ["P1M", 30 * 86_400_000],
    ["P1Y", 365 * 86_400_000],
    ["P1DT12H", 1.5 * 86_400_000],
  ])("parses %s", (iso, ms) => {
    expect(durationMs(iso)).toBe(ms);
  });

  it.each(["", "P", "1D", "PT", "P1DT"])("rejects %j", (iso) => {
    expect(() => durationMs(iso)).toThrow();
  });
});
