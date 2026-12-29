import { readFileSync } from "node:fs";
import { byLevel, location } from "@datasites/geo";
import { datasets, sites } from "@datasites/registry";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ANONYMOUS_RATE_LIMIT, CORS, FREE_RATE_LIMIT, latestMaxAge, MCP_KEYLESS_LIMIT, PINNED_CACHE, PROBLEM_TYPES, STALE_DIRECTIVES, TABLE_ALL_MAX_ROWS } from "../src/lib/api-facts";
import { columnUnits, describeLocations } from "../src/lib/datasets";
import { formatInt } from "../src/lib/format";
import { geoSources, levelCounts } from "../src/lib/geo";
import { TEST_SITE_KEY, TURNSTILE_PAGES, TURNSTILE_SCRIPT, turnstileSiteKey } from "../src/lib/keys";
import { RELATED_SITES } from "../src/lib/related";
import { STATUS_INFO, statusLabel } from "../src/lib/status";
import { indicatorPath, placeLabel, sentence } from "../src/lib/visualizedata";
import { dataset } from "./fixtures/registry";

const source = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");

describe("what the docs promise matches the code it describes", () => {
  // The first ratelimits entry of each name is production's.
  const limit = (config: string, name: string) => Number(new RegExp(`"name": "${name}".*?"limit": (\\d+)`).exec(config)![1]);

  it("rate limits", () => {
    const [api, mcp] = [source("apps/api/wrangler.jsonc"), source("apps/mcp/wrangler.jsonc")];
    expect(ANONYMOUS_RATE_LIMIT.requests).toBe(limit(api, "RL_ANON"));
    expect(FREE_RATE_LIMIT.requests).toBe(limit(api, "RL_FREE"));
    expect(MCP_KEYLESS_LIMIT).toEqual({ perAddress: limit(mcp, "MCP_ANON"), sharedByClaude: limit(mcp, "MCP_SHARED") });
  });

  it("cache lifetimes and CORS headers", async () => {
    // The path is a variable so that typechecking this package doesn't pull in the API's Worker types.
    const path = new URL("../../api/src/http.ts", import.meta.url).href;
    const http = (await import(path)) as { cacheControl(cadence: string, pinned: boolean): string; CORS_HEADERS: Record<string, string> };
    for (const cadence of ["PT1H", "PT2H", "P1D", "P2D", "P1W", "P1M", "P1Y", "often"]) {
      expect(http.cacheControl(cadence, false), cadence).toBe(`public, max-age=${latestMaxAge(cadence)}, ${STALE_DIRECTIVES}`);
    }
    expect(http.cacheControl("P1D", true)).toBe(PINNED_CACHE);
    expect(http.CORS_HEADERS["access-control-allow-methods"]).toBe(CORS.methods);
    expect(http.CORS_HEADERS["access-control-allow-headers"]!.split(", ")).toEqual(CORS.requestHeaders);
    expect(http.CORS_HEADERS["access-control-expose-headers"]!.split(", ")).toEqual(expect.arrayContaining(CORS.exposedHeaders));
  });

  it("table size limit and error types", () => {
    const rows = /^TABLE_ALL_MAX_ROWS = ([\d_]+)/m.exec(source("pipelines/core/src/datasites_core/outputs.py"))![1]!;
    expect(TABLE_ALL_MAX_ROWS).toBe(Number(rows.replaceAll("_", "")));
    const code = ["data", "index", "middleware"].map((f) => source(`apps/api/src/${f}.ts`)).join("\n");
    for (const p of PROBLEM_TYPES) expect(code, p.slug).toContain(`problem(c, ${p.status}, "${p.slug}", "${p.title}"`);
  });
});

describe("small page facts", () => {
  it("counts the places at each level", () => {
    expect(levelCounts["world"]).toBe(1);
    expect(levelCounts["us-county"]).toBe(byLevel("us-county").length);
    expect(levelCounts["us-county"]).toBeGreaterThan(3000);
    expect(Object.keys(geoSources).length).toBeGreaterThan(0);
  });

  it("uses Cloudflare's test key until the real one is set", () => {
    expect(turnstileSiteKey(undefined)).toBe(TEST_SITE_KEY);
    expect(turnstileSiteKey("  ")).toBe(TEST_SITE_KEY);
    expect(turnstileSiteKey(" 0xreal ")).toBe("0xreal");
    expect(TURNSTILE_SCRIPT).toBe("https://challenges.cloudflare.com/turnstile/v0/api.js");
    expect(TURNSTILE_PAGES).toEqual(["/keys/"]);
  });

  it("labels every status, passing unknown ones through", () => {
    for (const [status, info] of Object.entries(STATUS_INFO)) expect(statusLabel(status)).toBe(info.label);
    expect(statusLabel("brand-new")).toBe("brand-new");
  });

  it("never lists TalkingPoints.net among the related sites", () => {
    expect(RELATED_SITES.length).toBeGreaterThan(0);
    expect(RELATED_SITES.map((s) => s.domain.toLowerCase())).not.toContain("talkingpoints.net");
  });

  it("formats counts, units, notes and place names", () => {
    expect(formatInt(1234567.4)).toBe("1,234,567");
    const ds = dataset("climatedata", "co2-monthly")!;
    expect(columnUnits(ds)).toEqual(Object.fromEntries(ds.schema.filter((c) => c.unit).map((c) => [c.name, c.unit])));
    expect(Object.keys(columnUnits(ds)).length).toBeGreaterThan(0);
    expect(indicatorPath("us-x")).toBe("/indicators/us-x/");
    expect(sentence(" the AQI that only counties have ")).toBe("The AQI that only counties have.");
    expect(sentence("Done already!")).toBe("Done already!");
    expect(sentence("  ")).toBe("");
  });

  it("tells same-named counties apart by state", () => {
    const adams = byLevel("us-county").find((l) => l.name === "Adams County" && location(l.parent!)?.usps === "CO")!;
    expect(placeLabel(adams)).toBe("Adams County, CO");
    expect(placeLabel({ id: "us-county-99999", name: "Nowhere" })).toBe("Nowhere");
    expect(placeLabel({ id: "us-state-08", name: "Colorado" })).toBe("Colorado");
  });

  it("describes a dataset that covers the world and a level it has no label for", () => {
    const base = dataset("climatedata", "co2-monthly")!;
    const ds = { ...base, locations: { registry: ["world", "galaxy"] } } as unknown as typeof base;
    expect(JSON.stringify(describeLocations(ds))).toMatch(/the world as a whole \(id world\).*every galaxy location/);
  });
});

describe("the site being built", () => {
  beforeEach(() => vi.resetModules());
  afterEach(() => vi.unstubAllGlobals());
  const build = (id: string, override = "") => {
    vi.stubGlobal("__SITE_ID__", id);
    vi.stubGlobal("__API_OVERRIDE__", override);
  };
  const get = async (file: "sitemap.xml" | "robots.txt" | "favicon.svg") => {
    const pages = { "sitemap.xml": () => import("../src/pages/sitemap.xml"), "robots.txt": () => import("../src/pages/robots.txt"), "favicon.svg": () => import("../src/pages/favicon.svg") };
    const { GET } = await pages[file]();
    const res = await (GET as (context: unknown) => Response | Promise<Response>)({});
    return { type: res.headers.get("content-type"), body: await res.text() };
  };

  it("knows its own datasets, API and live siblings", async () => {
    build("climatedata");
    const site = await import("../src/lib/site");
    expect(site.site.domain).toBe("climatedata.dev");
    expect(site.siteDatasets).toEqual(datasets.filter((d) => d.site === "climatedata"));
    expect(site.apiBase).toBe("https://api.climatedata.dev");
    expect(site.siblings.map((s) => s.id)).toEqual(sites.filter((s) => s.id !== "climatedata" && s.status === "live").map((s) => s.id));
  });

  it("uses the API it is given, for every site", async () => {
    build("climatedata", "http://localhost:8787/");
    const site = await import("../src/lib/site");
    expect([site.apiBase, site.apiBaseForSite({ domain: "waterdata.dev" })]).toEqual(["http://localhost:8787", "http://localhost:8787"]);
  });

  it("refuses to build a site that doesn't exist", async () => {
    build("nope");
    await expect(import("../src/lib/site")).rejects.toThrow('unknown site "nope"');
  });

  it("serves its sitemap, robots.txt and icon", async () => {
    build("climatedata");
    const sitemap = await get("sitemap.xml");
    expect(sitemap.type).toBe("application/xml; charset=utf-8");
    expect(sitemap.body).toContain("<loc>https://climatedata.dev/</loc>");
    const robots = await get("robots.txt");
    expect(robots.type).toBe("text/plain; charset=utf-8");
    expect(robots.body).toContain("Sitemap: https://climatedata.dev/sitemap.xml");
    const icon = await get("favicon.svg");
    expect(icon.type).toBe("image/svg+xml");
    expect(icon.body).toMatch(/^<svg/);
  });
});
