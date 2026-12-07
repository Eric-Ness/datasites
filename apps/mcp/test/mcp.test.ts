import { generateKey, hashKey, clearKeyCache } from "@datasites/api/keys";
import { clearMemo } from "@datasites/api/store";
import { utcDay } from "@datasites/api/usage";
import { dataset } from "@datasites/registry";
import { beforeEach, describe, expect, it } from "vitest";
import { FakeAnalytics, FakeContext, FakeCounterNamespace, FakeKV } from "../../api/test/fakes";
import { sharedRange } from "../src/access";
import { apiBaseFor } from "../src/api";
import { findPlaces, placeName } from "../src/places";
import worker from "../src/index";
import { matches } from "../src/filter";
import { inRange, MAX_CHARS } from "../src/tools";
import { CA_ROWS, CURRENT, DE_ROWS, EJ_OLD, EJ_PARQUET, EJ_VERSION, LONG_SERIES, seededBucket } from "./fixtures";

/** A fixed-window limiter: the first `max` calls per key succeed. */
class WindowLimiter {
  readonly counts = new Map<string, number>();
  constructor(readonly max: number) {}
  async limit({ key }: { key: string }) {
    const n = (this.counts.get(key) ?? 0) + 1;
    this.counts.set(key, n);
    return { success: n <= this.max };
  }
}

let env: Record<string, unknown>;
let kv: FakeKV;
let counter: FakeCounterNamespace;
let usage: FakeAnalytics;
const bucket = seededBucket(); // read-only, shared

beforeEach(() => {
  clearMemo();
  clearKeyCache();
  kv = new FakeKV();
  counter = new FakeCounterNamespace();
  usage = new FakeAnalytics();
  env = {
    DATA: bucket.asBucket(),
    ENV: "production",
    KEYS: kv.asKV(),
    MCP_ANON: new WindowLimiter(120),
    MCP_SHARED: new WindowLimiter(300),
    RL_FREE: new WindowLimiter(600),
    RL_PRO: new WindowLimiter(6000),
    USAGE: usage.asBinding(),
    USAGE_COUNTER: counter.asBinding(),
  };
});

interface Opts {
  ip?: string;
  key?: string;
  headers?: Record<string, string>;
}

let nextId = 1;
async function post(body: unknown, opts: Opts = {}): Promise<Response> {
  const ctx = new FakeContext();
  const res = await worker.fetch(
    new Request("https://mcp.visualizedata.dev/mcp", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        accept: "application/json, text/event-stream",
        "cf-connecting-ip": opts.ip ?? "203.0.113.7",
        ...(opts.key ? { "x-api-key": opts.key } : {}),
        ...opts.headers,
      },
      body: JSON.stringify(body),
    }),
    env as unknown as Env,
    ctx.asContext(),
  );
  await ctx.settle();
  return res;
}

async function rpc(method: string, params: unknown, opts?: Opts) {
  const res = await post({ jsonrpc: "2.0", id: nextId++, method, params }, opts);
  return { res, body: (await res.json()) as { result?: any; error?: any } };
}

/** A tool call: the parsed JSON answer (or the error text), and whether it is an error. */
async function call(name: string, args: Record<string, unknown>, opts?: Opts) {
  const { body } = await rpc("tools/call", { name, arguments: args }, opts);
  if (body.error) throw new Error(JSON.stringify(body.error));
  const text: string = body.result.content[0].text;
  let data: any = text;
  try {
    data = JSON.parse(text);
  } catch {
    /* plain-text message */
  }
  return { isError: body.result.isError === true, text, data };
}

const INIT = { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "test", version: "1" } };

describe("protocol", () => {
  it("answers initialize with the server's name, tools capability and instructions", async () => {
    const { res, body } = await rpc("initialize", INIT);
    expect(res.status).toBe(200);
    expect(res.headers.get("content-type")).toMatch(/application\/json/);
    expect(res.headers.get("mcp-session-id")).toBeNull(); // stateless
    expect(body.result.serverInfo.name).toBe("datasites");
    expect(body.result.protocolVersion).toBe("2025-06-18");
    expect(body.result.capabilities.tools).toBeDefined();
    expect(body.result.instructions).toMatch(/read_with_care/);
  });

  it("lists exactly the five tools, all read-only, with input schemas", async () => {
    const { body } = await rpc("tools/list", {});
    const tools = body.result.tools as { name: string; inputSchema: { properties: object }; annotations: { readOnlyHint: boolean } }[];
    expect(tools.map((t) => t.name).sort()).toEqual(["describe_dataset", "get_download_link", "get_series", "query_table", "search_datasets"]);
    for (const t of tools) {
      expect(t.annotations.readOnlyHint).toBe(true);
      expect(Object.keys(t.inputSchema.properties).length).toBeGreaterThan(0);
    }
  });

  it("accepts a notification with 202 and refuses GET with 405", async () => {
    const res = await post({ jsonrpc: "2.0", method: "notifications/initialized" });
    expect(res.status).toBe(202);
    const get = await worker.fetch(new Request("https://mcp.visualizedata.dev/mcp"), env as unknown as Env, new FakeContext().asContext());
    expect(get.status).toBe(405);
  });

  it("rejects invalid tool arguments as an error the model can read", async () => {
    const r = await call("get_series", { dataset: "co2-monthly" }); // no location
    expect(r.isError).toBe(true);
    expect(r.text).toMatch(/location/);
  });
});

describe("search_datasets", () => {
  it("finds co2-monthly by words, with coverage from the catalog", async () => {
    const r = await call("search_datasets", { query: "carbon dioxide Mauna Loa" });
    expect(r.isError).toBe(false);
    expect(r.data.results[0]).toMatchObject({ dataset: "co2-monthly", site: "climatedata.dev", coverage: { start: "1958-03", end: "2026-09" } });
  });

  it("lists only published datasets of a site, and flags caveats", async () => {
    const r = await call("search_datasets", { query: "", site: "pollutiondata.dev" });
    expect(r.data.results.map((x: { dataset: string }) => x.dataset)).toEqual(["ejscreen-block-groups"]);
    expect(r.data.results[0].has_caveats).toBe(true);
  });

  it("names the sites when a site is unknown or nothing matches", async () => {
    expect((await call("search_datasets", { query: "x", site: "nosuch" })).text).toMatch(/airdata/);
    const none = await call("search_datasets", { query: "zzzqqq" });
    expect(none.data.results).toEqual([]);
    expect(none.data.hint).toMatch(/climatedata/);
  });
});

describe("describe_dataset", () => {
  it("gives columns, series, locations, absolute download links and the citation", async () => {
    const r = await call("describe_dataset", { dataset: "co2-monthly" });
    expect(r.data.version).toBe(CURRENT);
    expect(r.data.columns.map((c: { name: string }) => c.name)).toContain("value");
    expect(r.data.series).toEqual(expect.arrayContaining([{ id: "average", name: "Monthly mean", locations: 1 }]));
    expect(r.data.locations.shown).toEqual(expect.arrayContaining([{ id: "noaa-mlo", name: "Mauna Loa" }]));
    expect(r.data.downloads[0].url).toBe("https://api.climatedata.dev/v1/co2-monthly/download/co2-monthly.csv");
    expect(r.data.cite).toMatchObject({ dataset: "co2-monthly", version: CURRENT, page: "https://climatedata.dev/datasets/co2-monthly/" });
  });

  it("carries the contract's caveats and a table's partitions", async () => {
    const r = await call("describe_dataset", { dataset: "ejscreen-block-groups" });
    expect(r.data.read_with_care).toEqual(dataset("pollutiondata", "ejscreen-block-groups")!.notes);
    expect(r.data.read_with_care.length).toBeGreaterThan(0);
    expect(r.data.partitions).toMatchObject({ total: 2, shown: ["CA", "DE"] });
    expect(r.data.partition_column).toBe("state");
  });

  it("finds locations by name and suggests ids for an unknown dataset", async () => {
    const r = await call("describe_dataset", { dataset: "co2-monthly", location_query: "mauna" });
    expect(r.data.locations).toMatchObject({ matching: 1, shown: [{ id: "noaa-mlo", name: "Mauna Loa" }] });
    const bad = await call("describe_dataset", { dataset: "co2-monthy" });
    expect(bad.isError).toBe(true);
    expect(bad.text).toMatch(/co2-monthly/);
  });

  it("names counties with their state and finds places by state name or code", () => {
    const ids = ["us-county-13075", "us-county-17031", "us-county-27031", "us-county-46087"];
    const names = new Map(ids.map((id) => [id, id === "us-county-46087" ? "McCook County" : "Cook County"]));
    expect(placeName("us-county-17031", "Cook County")).toBe("Cook County, Illinois");
    expect(findPlaces(ids, names, "Cook Illinois")).toEqual({ ids: ["us-county-17031"], exact: true });
    expect(findPlaces(ids, names, "cook county MN").ids).toEqual(["us-county-27031"]);
    expect(findPlaces(ids, names, "Cook Ilinois")).toMatchObject({ exact: false }); // misspelled: best partial matches
    expect(findPlaces(["AL", "CA", "DE"], new Map(), "California").ids).toEqual(["CA"]);
    expect(findPlaces(["AL", "CA", "DE"], new Map(), "de").ids).toEqual(["DE"]);
  });

  it("finds the staging API from the staging Worker's own hostname", () => {
    expect(apiBaseFor({} as Env, "datasites-mcp-staging.acct.workers.dev")).toBe("https://datasites-api-staging.acct.workers.dev");
    expect(apiBaseFor({} as Env, "mcp.visualizedata.dev")).toBeUndefined();
    expect(apiBaseFor({} as Env, "datasites-mcp-stagingxacct.workers.dev")).toBeUndefined();
  });

  it("links to staging data with ?site= when API_BASE is set", async () => {
    env.API_BASE = "https://datasites-api-staging.example.workers.dev";
    const r = await call("describe_dataset", { dataset: "co2-monthly" });
    expect(r.data.downloads[0].url).toBe("https://datasites-api-staging.example.workers.dev/v1/co2-monthly/download/co2-monthly.csv?site=climatedata");
  });
});

describe("get_series", () => {
  it("returns a series with its units, CSV link and version", async () => {
    const r = await call("get_series", { dataset: "co2-monthly", series: "average", location: "noaa-mlo" });
    expect(r.data.data).toEqual([{ date: "2026-09", value: 426.07 }]);
    expect(r.data.csv).toBe("https://api.climatedata.dev/v1/co2-monthly/average/noaa-mlo.csv");
    expect(r.data.cite.version).toBe(CURRENT);
  });

  it("trims to a date range, where a year or month bound includes all of it", async () => {
    const r = await call("get_series", { dataset: "co2-monthly", series: "trend", location: "world", start: "1900", end: "1901-06" });
    expect(r.data.rows_in_range).toBe(18);
    expect(r.data.data[0].date).toBe("1900-01");
    expect(r.data.data.at(-1).date).toBe("1901-06");
    expect(inRange("2020-12", undefined, "2020")).toBe(true);
    expect(inRange("2021-01", undefined, "2020")).toBe(false);
  });

  it("keeps every answer under 25,000 characters, showing the latest rows", async () => {
    const r = await call("get_series", { dataset: "co2-monthly", series: "trend", location: "world" });
    expect(r.text.length).toBeLessThanOrEqual(MAX_CHARS);
    expect(r.data.rows_in_range).toBe(LONG_SERIES.length);
    expect(r.data.shown).toBeLessThan(LONG_SERIES.length);
    expect(r.data.shown).toBeGreaterThan(100);
    expect(r.data.data.at(-1)).toEqual(LONG_SERIES.at(-1));
  });

  it("says which series and locations exist when one is wrong", async () => {
    const series = await call("get_series", { dataset: "co2-monthly", series: "nope", location: "world" });
    expect(series.isError).toBe(true);
    expect(series.text).toMatch(/average.*trend/);
    const loc = await call("get_series", { dataset: "co2-monthly", series: "average", location: "mauna" });
    expect(loc.isError).toBe(true);
    expect(loc.text).toMatch(/noaa-mlo/);
    const kind = await call("get_series", { dataset: "ejscreen-block-groups", location: "DE" });
    expect(kind.text).toMatch(/query_table/);
  });
});

describe("query_table", () => {
  it("picks the partition from an eq filter on the partition column, filters, sorts and projects", async () => {
    const r = await call("query_table", {
      dataset: "ejscreen-block-groups",
      filters: [
        { column: "state", op: "eq", value: "de" },
        { column: "ej_pm25", op: "gte", value: 50 },
      ],
      columns: ["block_group", "ej_pm25"],
      sort: { column: "ej_pm25", descending: true },
    });
    expect(r.isError).toBe(false);
    expect(r.data).toMatchObject({ partition: "DE", matched: 2, returned: 2 });
    expect(r.data.rows).toEqual([
      { block_group: "100010401002", ej_pm25: 88.4 },
      { block_group: "100010401001", ej_pm25: 60.1 },
    ]);
    expect(r.data.units).toEqual({ ej_pm25: "percentile" });
    expect(r.data.read_with_care.length).toBeGreaterThan(0);
    expect(r.data.cite.version).toBe(EJ_VERSION);
  });

  it("pages with offset and limit", async () => {
    const r = await call("query_table", { dataset: "ejscreen-block-groups", partition: "DE", limit: 1, offset: 1 });
    expect(r.data).toMatchObject({ matched: 3, returned: 1, offset: 1, more: "Pass offset 2 for the next rows." });
    expect(r.data.rows[0].block_group).toBe(DE_ROWS[1]!.block_group);
  });

  it("answers a partition over 10 MB from the Parquet file, as its JSON would", async () => {
    const r = await call("query_table", {
      dataset: "ejscreen-block-groups",
      partition: "ca",
      filters: [{ column: "ej_pm25", op: "gte", value: 50 }],
      sort: { column: "ej_pm25", descending: true },
      columns: ["block_group", "edition", "ej_pm25"],
      limit: 20,
    });
    expect(r.isError).toBe(false);
    const want = CA_ROWS.filter((row) => typeof row.ej_pm25 === "number" && row.ej_pm25 >= 50).sort((a, b) => (b.ej_pm25 as number) - (a.ej_pm25 as number));
    expect(r.data.matched).toBe(want.length);
    expect(r.data.rows).toEqual(want.slice(0, 20).map((row) => ({ block_group: row.block_group, edition: row.edition, ej_pm25: row.ej_pm25 })));
    expect(r.data.read_from).toMatch(/Parquet download \(the partition is 11 MB\)/);
    expect(r.data.units).toEqual({ ej_pm25: "percentile" });
    expect(r.data.cite.version).toBe(EJ_VERSION);
    expect(r.data.partition_csv).toBe("https://api.pollutiondata.dev/v1/ejscreen-block-groups/table/CA.csv");

    // Unsorted pages come in the partition's own order.
    const page = await call("query_table", { dataset: "ejscreen-block-groups", filters: [{ column: "state", op: "eq", value: "CA" }], offset: 395, limit: 50 });
    expect(page.data.matched).toBe(CA_ROWS.length);
    expect(page.data.rows).toEqual(CA_ROWS.slice(395));
  });

  it("answers a partition over 10 MB with download links when there is no Parquet file to read", async () => {
    const r = await call("query_table", { dataset: "ejscreen-block-groups", partition: "CA", version: EJ_OLD });
    expect(r.isError).toBe(true);
    expect(r.data.error).toMatch(/11 MB; too big to read whole, and this version has no Parquet file/);
    expect(r.data.partition_csv).toBe(`https://api.pollutiondata.dev/v1/ejscreen-block-groups@${EJ_OLD}/table/CA.csv`);
  });

  it("names the columns or partitions when one is wrong", async () => {
    const col = await call("query_table", { dataset: "ejscreen-block-groups", partition: "DE", columns: ["county"] });
    expect(col.text).toMatch(/no column county.*block_group/);
    const part = await call("query_table", { dataset: "ejscreen-block-groups" });
    expect(part.text).toMatch(/partitions.*CA, DE/);
  });

  it("compares numbers as numbers, text without case, and nulls apart", () => {
    expect(matches(9, "lt", "10")).toBe(true);
    expect(matches("Ab", "eq", "aB")).toBe(true);
    expect(matches(null, "gt", 0)).toBe(false);
    expect(matches(null, "eq", null)).toBe(true);
    expect(matches("TX", "in", ["ca", "tx"])).toBe(true);
    expect(matches("Cook County", "contains", "cook")).toBe(true);
  });
});

describe("get_download_link", () => {
  it("lists the full files and the per-file URL pattern", async () => {
    const r = await call("get_download_link", { dataset: "ejscreen-block-groups", format: "parquet" });
    expect(r.data.downloads).toEqual([
      { name: "ejscreen-block-groups.parquet", bytes: EJ_PARQUET.byteLength, url: "https://api.pollutiondata.dev/v1/ejscreen-block-groups/download/ejscreen-block-groups.parquet" },
    ]);
    expect(r.data.one_partition_csv).toBe("https://api.pollutiondata.dev/v1/ejscreen-block-groups/table/{partition}.csv");
  });
});

describe("limits", () => {
  it("knows Anthropic's connector ranges", () => {
    expect(sharedRange("160.79.104.1")).toBe("anthropic");
    expect(sharedRange("160.79.111.254")).toBe("anthropic");
    expect(sharedRange("153.61.223.9")).toBe("anthropic");
    expect(sharedRange("160.79.112.0")).toBeNull();
    expect(sharedRange("203.0.113.7")).toBeNull();
    expect(sharedRange("2001:db8::1")).toBeNull();
  });

  it("refuses the 301st keyless call in a minute from any Anthropic address, as a readable tool error", async () => {
    const args = { dataset: "co2-monthly", format: "csv" };
    for (let i = 0; i < 300; i++) {
      const r = await call("get_download_link", args, { ip: i % 2 ? "160.79.104.10" : "153.61.208.77" });
      expect(r.isError).toBe(false);
    }
    const refused = await call("get_download_link", args, { ip: "160.79.110.3" });
    expect(refused.isError).toBe(true);
    expect(refused.text).toMatch(/300 tool calls a minute/);
    expect(refused.text).toContain("https://visualizedata.dev/keys/");
  });

  it("limits a different address on its own, 120 a minute", async () => {
    const shared = env.MCP_SHARED as WindowLimiter;
    shared.counts.set("shared:anthropic", 1000); // Claude's budget is spent
    const args = { dataset: "co2-monthly", format: "csv" };
    for (let i = 0; i < 120; i++) expect((await call("get_download_link", args, { ip: "198.51.100.4" })).isError).toBe(false);
    const refused = await call("get_download_link", args, { ip: "198.51.100.4" });
    expect(refused.text).toMatch(/120 tool calls a minute/);
    expect(refused.text).toContain("https://visualizedata.dev/keys/");
    expect((await call("get_download_link", args, { ip: "198.51.100.5" })).isError).toBe(false);
  });

  it("does not charge initialize or tools/list", async () => {
    for (let i = 0; i < 5; i++) {
      await rpc("initialize", INIT);
      await rpc("tools/list", {});
    }
    expect((env.MCP_ANON as WindowLimiter).counts.size).toBe(0);
  });
});

describe("keys", () => {
  async function issue(account: string, plan: "free" | "pro" = "free", status = "active") {
    const key = generateKey();
    await kv.put(await hashKey(key), JSON.stringify({ account, plan, status, created_at: "2026-12-06T00:00:00Z" }));
    return key;
  }

  it("refuses an invalid key with 401 and no OAuth challenge", async () => {
    const res = await post({ jsonrpc: "2.0", id: 1, method: "initialize", params: INIT }, { key: "dk_live_" + "a".repeat(32) });
    expect(res.status).toBe(401);
    expect(res.headers.get("www-authenticate")).toBeNull();
    expect(((await res.json()) as { detail: string }).detail).toMatch(/X-API-Key/);
    const malformed = await post({ jsonrpc: "2.0", id: 1, method: "initialize", params: INIT }, { key: "nope" });
    expect(malformed.status).toBe(401);
  });

  it("a keyed tool call is counted once against the account; initialize and tools/list are not counted", async () => {
    const key = await issue("acme");
    await rpc("initialize", INIT, { key });
    await rpc("tools/list", {}, { key });
    const r = await call("get_series", { dataset: "co2-monthly", series: "average", location: "noaa-mlo" }, { key });
    expect(r.isError).toBe(false);
    const stub = counter.get(counter.idFromName("acme"));
    const day = (await (await stub.fetch(`https://usage-counter/usage?day=${utcDay(Date.now())}`)).json()) as { count: number };
    expect(day.count).toBe(1);
    expect((env.RL_FREE as WindowLimiter).counts.get("acct:acme")).toBe(1);
    expect((env.MCP_ANON as WindowLimiter).counts.size).toBe(1); // the one key lookup that missed the cache
    expect(usage.points.map((p) => p.blobs?.[4])).toEqual(["get_series"]);
  });

  it("does not count a tool call that failed", async () => {
    const key = await issue("acme");
    await call("describe_dataset", { dataset: "no-such-dataset" }, { key });
    expect(counter.objects.size).toBe(0);
  });

  it("refuses a suspended account with 403", async () => {
    const key = await issue("acme");
    await kv.put("acct:acme", JSON.stringify({ account: "acme", plan: "free", status: "suspended", updated_at: "2026-12-06T00:00:00Z" }));
    const res = await post({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }, { key });
    expect(res.status).toBe(403);
  });
});
