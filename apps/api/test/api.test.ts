import { dataset as contract } from "@datasites/registry";
import { beforeEach, describe, expect, it } from "vitest";
import { app } from "../src/index";
import { clearMemo } from "../src/store";
import { keys } from "../src/types";
import { BULK_CSV, CURRENT, MLO_CSV, MLO_JSON, OLD, BLOCKED, seededBucket } from "./fixtures";
import type { FakeR2 } from "./fake-r2";

let r2: FakeR2;

function request(path: string, init: RequestInit = {}, env: Record<string, unknown> = {}) {
  const url = path.startsWith("http") ? path : `http://localhost${path}${path.includes("?") ? "&" : "?"}site=climatedata`;
  return app.request(url, init, { DATA: r2.asBucket(), ENV: "production", ...env } as unknown as Env);
}

beforeEach(() => {
  clearMemo();
  r2 = seededBucket();
});

describe("site resolution", () => {
  it("serves a site by its api hostname", async () => {
    const res = await request("https://api.climatedata.dev/v1");
    expect(res.status).toBe(200);
    expect(await res.json()).toMatchObject({ site: "climatedata", api_version: "v1" });
  });

  it("accepts ?site= on localhost", async () => {
    const res = await request("/v1");
    expect((await res.json()) as object).toMatchObject({ site: "climatedata" });
  });

  it("rejects unknown hosts with a problem document", async () => {
    const res = await request("https://api.example.com/v1");
    expect(res.status).toBe(404);
    expect(res.headers.get("content-type")).toBe("application/problem+json");
    expect(await res.json()).toMatchObject({ title: "Unknown site", status: 404 });
  });

  it("ignores ?site= on production hostnames", async () => {
    const res = await request("https://api.example.com/v1?site=climatedata");
    expect(res.status).toBe(404);
    const other = await request("https://api.waterdata.dev/v1?site=climatedata");
    expect(await other.json()).toMatchObject({ site: "waterdata" });
  });

  it("serves any site on workers.dev staging, and its links keep ?site=", async () => {
    const host = "https://datasites-api-staging.example.workers.dev";
    const res = await request(`${host}/v1?site=climatedata`, {}, { ENV: "staging" });
    const body = (await res.json()) as { site: string; links: Record<string, string> };
    expect(body.site).toBe("climatedata");
    expect(body.links.catalog).toBe("/v1/catalog?site=climatedata");
    const meta = (await (await request(`${host}/v1/co2-monthly?site=climatedata`, {}, { ENV: "staging" })).json()) as {
      links: Record<string, string>;
      downloads: { url: string }[];
    };
    expect(meta.links.versions).toBe("/v1/co2-monthly/versions?site=climatedata");
    expect(meta.downloads.every((d) => d.url.endsWith("?site=climatedata"))).toBe(true);
    expect((await request(`${host}/v1`, {}, { ENV: "staging" })).status).toBe(404); // no ?site=: says to add one
  });

  it("keeps production links bare", async () => {
    const body = (await (await request("https://api.climatedata.dev/v1")).json()) as { links: Record<string, string> };
    expect(body.links.catalog).toBe("/v1/catalog");
  });

  it("honors ?site= on any hostname in local development (wrangler dev rewrites the host)", async () => {
    const res = await request("https://api.climatedata.dev/v1?site=waterdata", {}, { ENV: "development" });
    expect(await res.json()).toMatchObject({ site: "waterdata" });
  });
});

describe("data files", () => {
  it("serves the current version of a series file", async () => {
    const res = await request("/v1/co2-monthly/average/noaa-mlo.json");
    expect(res.status).toBe(200);
    expect(await res.text()).toBe(MLO_JSON);
    expect(res.headers.get("etag")).toBe(`"${"1".repeat(64)}"`);
    expect(res.headers.get("x-data-version")).toBe(CURRENT);
    expect(res.headers.get("cache-control")).toContain("max-age=3600");
    expect(res.headers.get("access-control-allow-origin")).toBe("*");
    expect(res.headers.get("last-modified")).toBe(new Date("2026-10-09T19:30:00Z").toUTCString());
  });

  it("sends the security headers on data, errors and preflights", async () => {
    for (const res of [
      await request("/v1/co2-monthly/average/noaa-mlo.json"),
      await request("/v1/no-such-dataset"),
      await request("/v1", { method: "OPTIONS" }),
    ]) {
      expect(res.headers.get("strict-transport-security")).toBe("max-age=31536000; includeSubDomains");
      expect(res.headers.get("content-security-policy")).toBe("default-src 'none'; frame-ancestors 'none'");
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
      expect(res.headers.get("cross-origin-resource-policy")).toBe("cross-origin");
    }
  });

  it("serves security.txt with a contact and an expiry under a year away", async () => {
    const res = await request("https://api.climatedata.dev/.well-known/security.txt");
    expect(res.status).toBe(200);
    expect(res.headers.get("content-type")).toBe("text/plain; charset=utf-8");
    const text = await res.text();
    expect(text).toContain("Contact: mailto:eric.ness@nulllabs.com\n");
    expect(text).toContain("Canonical: https://api.climatedata.dev/.well-known/security.txt\n");
    const expires = Date.parse(/^Expires: (.+)$/m.exec(text)?.[1] ?? "");
    expect(expires - Date.now()).toBeGreaterThan(300 * 86_400_000);
    expect(expires - Date.now()).toBeLessThanOrEqual(366 * 86_400_000);
  });

  it("serves CSV by extension", async () => {
    const res = await request("/v1/co2-monthly/average/noaa-mlo.csv");
    expect(res.headers.get("content-type")).toBe("text/csv; charset=utf-8");
    expect(await res.text()).toBe(MLO_CSV);
  });

  it("answers If-None-Match with 304 without reading the blob", async () => {
    await request("/v1/co2-monthly/average/noaa-mlo.json"); // warm the manifest/version memo
    const readsBefore = r2.reads;
    const res = await request("/v1/co2-monthly/average/noaa-mlo.json", {
      headers: { "if-none-match": `"${"1".repeat(64)}"` },
    });
    expect(res.status).toBe(304);
    expect(r2.reads).toBe(readsBefore);
  });

  it("serves pinned versions as immutable", async () => {
    const res = await request(`/v1/co2-monthly@${OLD}/average/noaa-mlo.json`);
    expect(res.status).toBe(200);
    expect(await res.text()).toBe("old");
    expect(res.headers.get("cache-control")).toBe("public, max-age=31536000, immutable");
    expect(res.headers.get("last-modified")).toBeNull();
  });

  it("hides quarantined versions in production but not on staging", async () => {
    expect((await request(`/v1/co2-monthly@${BLOCKED}/average/noaa-mlo.json`)).status).toBe(404);
    clearMemo();
    const staging = await request(`/v1/co2-monthly@${BLOCKED}/average/noaa-mlo.json`, {}, { ENV: "staging" });
    expect(staging.status).toBe(200);
  });

  it("supports byte ranges on bulk downloads", async () => {
    const res = await request("/v1/co2-monthly/download/co2-monthly.csv", { headers: { range: "bytes=0-5" } });
    expect(res.status).toBe(206);
    expect(res.headers.get("content-range")).toBe(`bytes 0-5/${BULK_CSV.length}`);
    expect(await res.text()).toBe(BULK_CSV.slice(0, 6));
  });

  it("returns problem documents for unknown datasets, files and formats", async () => {
    const ds = await request("/v1/nope/average/noaa-mlo.json");
    expect(ds.status).toBe(404);
    expect(await ds.json()).toMatchObject({ title: "Unknown dataset", hint: "GET /v1/catalog" });

    const file = await request("/v1/co2-monthly/average/nowhere.json");
    expect(file.status).toBe(404);
    expect(await file.json()).toMatchObject({ title: "Not found", hint: "GET /v1/co2-monthly/locations" });

    const fmt = await request("/v1/co2-monthly/average/noaa-mlo.xml");
    expect(fmt.status).toBe(404);

    const ver = await request("/v1/co2-monthly@not-a-version");
    expect(ver.status).toBe(404);
    expect(await ver.json()).toMatchObject({ title: "Unknown version" });
  });
});

describe("big and non-series datasets", () => {
  function seedBig() {
    const json = (v: unknown) => JSON.stringify(v);
    const blob = (n: number) => String(n).repeat(64).slice(0, 64);
    r2.putText(keys.blob(blob(5)), "county-data");
    r2.putText(keys.blob(blob(6)), '{"type":"FeatureCollection","features":[]}');
    r2.putText(keys.blob(blob(7)), json({ "tavg/us-county-06037.json": { blob: blob(5), bytes: 11, rows: 1, type: "application/json" } }));
    r2.putText(keys.blob(blob(8)), json({ "us-county-06037": "Los Angeles County" }));
    r2.putText(keys.blob(blob(9)), json({ "table/x.json": { blob: blob(5), bytes: 11, rows: 2, type: "application/json" } }));
    const version = "2026-10-24.dddddddddd";
    r2.putJson(keys.manifest("climatedata", "county-climate"), {
      site: "climatedata", dataset: "county-climate", current: version, published_at: "2026-10-24T12:00:00Z",
      previous: [], snapshots: {}, quarantined: [], rev: 1,
    });
    r2.putJson(keys.version("climatedata", "county-climate", version), {
      version, site: "climatedata", dataset: "county-climate", kind: "series", title: "County climate", description: "",
      cadence: "P1M", contract_version: 1, transform_version: "t", coverage: { start: null, end: null },
      source: { id: "s", name: "s", url: "", license: "x", commercial_ok: true, attribution: "" },
      series: { tavg: "Average temperature" }, validation: { status: "pass", errors: [], warnings: [] }, run: null, tree: "t",
      files: { "download/county-climate.parquet": { blob: blob(5), bytes: 11, type: "application/vnd.apache.parquet" },
               "boundaries/states.geojson": { blob: blob(6), bytes: 42, type: "application/geo+json" },
               "index.json": { blob: blob(6), bytes: 42, type: "application/json" },
               "perimeters/abc/20261019T185954Z-1.geojson": { blob: blob(6), bytes: 42, type: "application/geo+json" } },
      file_shards: { tavg: blob(7), table: blob(9) },
      locations_blob: blob(8),
    });
  }

  it("finds files through their series shard", async () => {
    seedBig();
    const res = await request("/v1/county-climate/tavg/us-county-06037.json");
    expect(res.status).toBe(200);
    expect(await res.text()).toBe("county-data");
    expect((await request("/v1/county-climate/tavg/us-county-99999.json")).status).toBe(404);
    expect((await request("/v1/county-climate/precip/us-county-06037.json")).status).toBe(404); // no such shard
  });

  it("serves table partitions and files with any extension", async () => {
    seedBig();
    expect((await request("/v1/county-climate/table/x.json")).status).toBe(200);
    const geo = await request("/v1/county-climate/boundaries/states.geojson");
    expect(geo.status).toBe(200);
    expect(geo.headers.get("content-type")).toBe("application/geo+json");
    expect((await request("/v1/county-climate/tavg/us-county-06037")).status).toBe(404); // no extension
  });

  it("serves a file at the top of the dataset, without shadowing versions or locations", async () => {
    seedBig();
    const top = await request("/v1/county-climate/index.json");
    expect(top.status).toBe(200);
    expect(top.headers.get("content-type")).toBe("application/json");
    expect((await request("/v1/county-climate/missing.json")).status).toBe(404);
    expect((await request("/v1/county-climate/locations")).status).toBe(200);
  });

  it("serves files nested more than one folder deep", async () => {
    seedBig();
    const deep = await request("/v1/county-climate/perimeters/abc/20261019T185954Z-1.geojson");
    expect(deep.status).toBe(200);
    expect(deep.headers.get("content-type")).toBe("application/geo+json");
    const missing = await request("/v1/county-climate/perimeters/abc/nope.geojson");
    expect(missing.status).toBe(404);
    expect(await missing.json()).not.toMatchObject({ detail: "No such endpoint." }); // a file 404, not a routing miss
  });

  it("lists locations from the shards and the locations blob", async () => {
    seedBig();
    const body = (await (await request("/v1/county-climate/locations")).json()) as {
      kind: string;
      series: { id: string; locations: string[] }[];
      locations: { id: string; name: string }[];
    };
    expect(body.kind).toBe("series");
    expect(body.series.find((s) => s.id === "tavg")?.locations).toEqual(["us-county-06037"]);
    expect(body.locations).toEqual([{ id: "us-county-06037", name: "Los Angeles County" }]);
  });

  it("lists a sharded files dataset's top-level files without reading its folder shards", async () => {
    const json = (v: unknown) => JSON.stringify(v);
    const blob = (n: number) => String(n).repeat(64).slice(0, 64);
    // Like electiondata/roll-calls: index.json gets a one-entry shard; house/ is a big shard of its own.
    r2.putText(keys.blob(blob(1)), json({ "index.json": { blob: blob(3), bytes: 7, type: "application/json" } }));
    r2.putText(keys.blob(blob(2)), json({ "house/119/2/0001.json": { blob: blob(3), bytes: 7, type: "application/json" } }));
    const version = "2026-11-27.eeeeeeeeee";
    r2.putJson(keys.manifest("climatedata", "roll-calls"), {
      site: "climatedata", dataset: "roll-calls", current: version, published_at: "2026-11-27T12:00:00Z",
      previous: [], snapshots: {}, quarantined: [], rev: 1,
    });
    r2.putJson(keys.version("climatedata", "roll-calls", version), {
      version, site: "climatedata", dataset: "roll-calls", kind: "files", title: "Roll calls", description: "",
      cadence: "P1D", contract_version: 1, transform_version: "t", coverage: { start: null, end: null },
      source: { id: "s", name: "s", url: "", license: "x", commercial_ok: true, attribution: "" },
      series: {}, validation: { status: "pass", errors: [], warnings: [] }, run: null, tree: "t",
      files: {}, file_shards: { "index.json": blob(1), house: blob(2) },
    });
    const reads: string[] = [];
    const bucket = r2.asBucket();
    const spy = { ...bucket, get: (key: string, ...rest: unknown[]) => (reads.push(key), (bucket.get as (...a: unknown[]) => unknown)(key, ...rest)) };
    const res = await app.request("http://localhost/v1/roll-calls?site=climatedata", {}, { DATA: spy, ENV: "production" } as unknown as Env);
    const body = (await res.json()) as { files: { path: string; bytes: number }[] };
    expect(body.files).toEqual([{ path: "index.json", bytes: 7, url: expect.stringContaining("/v1/roll-calls/index.json") }]);
    expect(reads).not.toContain(keys.blob(blob(2))); // the house/ shard isn't read just to list files
  });
});

describe("metadata endpoints", () => {
  it("lists datasets in the catalog", async () => {
    const body = (await (await request("/v1/catalog")).json()) as { datasets: { id: string }[] };
    expect(body.datasets.map((d) => d.id)).toEqual(["co2-monthly"]);
  });

  it("describes a dataset with its downloads and provenance", async () => {
    const body = (await (await request("/v1/co2-monthly")).json()) as Record<string, unknown>;
    expect(body).toMatchObject({
      dataset: "co2-monthly",
      version: CURRENT,
      pinned: false,
      source: { license: "LicenseRef-US-Government-Work", commercial_ok: true },
      downloads: [{ name: "co2-monthly.csv", url: "/v1/co2-monthly/download/co2-monthly.csv?site=climatedata" }], // localhost keeps ?site=
    });
  });

  it("returns the contract's notes, for the current and a pinned version, and [] when there are none", async () => {
    expect(((await (await request("/v1/co2-monthly")).json()) as { notes: string[] }).notes).toEqual([]);
    // Serve co2-monthly's documents under a dataset whose contract has notes.
    const id = "billion-dollar-disasters";
    const want = contract("climatedata", id)!.notes;
    expect(want.length).toBeGreaterThan(0);
    for (const [from, to] of [
      [keys.manifest("climatedata", "co2-monthly"), keys.manifest("climatedata", id)],
      [keys.version("climatedata", "co2-monthly", CURRENT), keys.version("climatedata", id, CURRENT)],
      [keys.version("climatedata", "co2-monthly", OLD), keys.version("climatedata", id, OLD)],
    ] as const) {
      const body = await (await r2.asBucket().get(from))!.text();
      r2.putText(to, body);
    }
    for (const path of [`/v1/${id}`, `/v1/${id}@${OLD}`]) {
      const body = (await (await request(path)).json()) as { notes: string[]; pinned: boolean };
      expect(body.notes).toEqual(want);
    }
  });

  it("lists series and locations from the files in the version", async () => {
    const body = (await (await request("/v1/co2-monthly/locations")).json()) as {
      series: { id: string; locations: string[] }[];
    };
    expect(body.series).toEqual([
      { id: "average", name: "Monthly mean", locations: ["noaa-mlo"] },
      { id: "trend", name: "Trend", locations: ["world"] },
    ]);
  });

  it("lists versions", async () => {
    const body = await (await request("/v1/co2-monthly/versions")).json();
    expect(body).toMatchObject({ current: CURRENT, previous: [OLD] });
  });

  it("reports dataset freshness", async () => {
    const res = await request("/v1/status");
    expect(res.headers.get("cache-control")).toBe("public, max-age=60");
    const body = (await res.json()) as { datasets: { id: string; status: string }[] };
    expect(body.datasets[0]).toMatchObject({ id: "co2-monthly" });
  });

  it("answers CORS preflight", async () => {
    const res = await request("/v1/co2-monthly", { method: "OPTIONS" });
    expect(res.status).toBe(204);
    expect(res.headers.get("access-control-allow-methods")).toContain("GET");
  });

  it("returns a problem document for unknown endpoints", async () => {
    const res = await request("/v2/whatever/else/entirely/here");
    expect(res.status).toBe(404);
    expect(res.headers.get("content-type")).toBe("application/problem+json");
  });
});
