// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DatasetClientConfig } from "../src/lib/dataset-page";
import { $, BASE, choose, FakeObserver, json, page, serve, text, texts, type, unpublished } from "./fixtures/page";

const FACTS = `
  <dl data-meta><dd data-live="coverage"></dd><dd data-live="version"></dd><dd data-live="published"></dd><dd data-live="validation"></dd></dl>
  <div data-meta-notice></div>
  <div id="snippets-code-curl"><code></code></div>
  <span data-download-size="co2.csv"></span><code data-live="pinned"></code>`;
const SERIES = `
  <div data-explorer="series">
    <select id="ex-series" disabled></select>
    <div data-filter-field hidden><input id="ex-filter"></div>
    <select id="ex-location" disabled></select>
    <select id="ex-measure" disabled><option value="value" selected>value</option><option value="trend">trend</option></select>
    <p id="ex-title"></p><div data-chart></div>
    <span data-chart-summary></span>
    <span data-chart-links hidden><a data-link="json"></a><a data-link="csv"></a></span>
    <details data-table-details><summary></summary><div data-table-slot></div></details>
  </div>`;
const TABLE = `
  <div data-explorer="table">
    <select id="ex-partition" disabled></select><input id="ex-find" disabled>
    <div data-table-preview></div>
    <div data-pager hidden><span data-pager-status></span>
      <button data-page="first"></button><button data-page="prev"></button><button data-page="next"></button><button data-page="last"></button>
    </div>
  </div>`;
const FILES = `<ul data-file-list></ul>`;

const config = (more: Partial<DatasetClientConfig> = {}): DatasetClientConfig => ({
  site: "climatedata",
  id: "co2",
  kind: "series",
  title: "Carbon dioxide",
  schema: [],
  series: { co2: "CO₂" },
  explicit: { mlo: "Mauna Loa" },
  key: [],
  partition: null,
  timeColumn: "date",
  timeType: "year",
  measures: [{ name: "value", type: "float", unit: "ppm" }],
  defaultMeasure: "value",
  selection: { series: "co2", location: "mlo", partition: null, file: null },
  sourceName: "NOAA",
  needsCredentials: false,
  ...more,
});
const META = {
  version: "2026-12-01.abc",
  current_version: "2026-12-01.abc",
  published_at: "2026-12-01T00:00:00Z",
  coverage: { start: "1958", end: "2026" },
  validation: { status: "pass", warnings: [] as string[] },
  downloads: [{ name: "co2.csv", bytes: 1500, url: "/v1/co2/download/co2.csv" }],
};
const LOCATIONS = {
  series: [
    { id: "co2", name: "Carbon dioxide", locations: ["spo", "mlo"] },
    { id: "ch4", name: "Methane", locations: ["mlo"] },
    { id: "empty", name: "Nothing yet", locations: [] },
  ],
  locations: [{ id: "spo", name: "South Pole" }],
};
const seriesDoc = (value: number) => ({ meta: { units: { value: "ppm" } }, data: [{ date: "2025", value, trend: 9 }, { date: "2026", value: value + 1, trend: 8 }] });

async function open(body: string, cfg: DatasetClientConfig, routes: Parameters<typeof serve>[0], query = "") {
  history.replaceState(null, "", `/datasets/co2/${query}`);
  page(body, { "dataset-config": cfg });
  const api = serve({ "/v1/co2": META, ...routes });
  await import("../src/client/dataset-page");
  return api;
}

beforeEach(() => {
  vi.resetModules();
  FakeObserver.all = [];
  vi.stubGlobal("ResizeObserver", FakeObserver);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the facts about the current version", () => {
  const facts = async (meta: unknown, more: Partial<DatasetClientConfig> = {}) => {
    const api = await open(FACTS, config(more), { "/v1/co2": meta as object });
    await vi.waitFor(() => expect(text('[data-live="version"]')).not.toBe("Loading…"));
    return api;
  };

  it("fills in the version, coverage, dates and download sizes", async () => {
    await facts(META);
    expect(text('[data-live="coverage"]')).toBe("1958 to 2026");
    expect(text('[data-live="version"]')).toBe("2026-12-01.abc");
    expect(text('[data-live="published"]')).toMatch(/^1 December 2026, 00:00 UTC \(.+\)$/);
    expect(text('[data-live="validation"]')).toBe("Passed");
    expect(text('[data-live="pinned"]')).toBe("/v1/co2@2026-12-01.abc");
    expect(text("[data-download-size]")).toBe("· 1.5 kB");
  });

  it.each([
    [{ status: "warn", warnings: ["a"] }, "Passed with 1 warning"],
    [{ status: "warn", warnings: ["a", "b"] }, "Passed with 2 warnings"],
    [{ status: "blocked", warnings: [] }, "Blocked"],
  ])("describes validation %j", async (validation, expected) => {
    await facts({ ...META, validation, published_at: null, coverage: { start: null, end: null } });
    expect(text('[data-live="validation"]')).toBe(expected);
    expect(text('[data-live="published"]')).toBe("Unknown");
    expect(text('[data-live="coverage"]')).toBe("—");
  });

  it("explains a dataset that isn't published yet, and why when it needs an account", async () => {
    await facts(unpublished());
    expect(text('[data-live="version"]')).toBe("Not published yet");
    expect(text("[data-meta-notice]")).toMatch(/as soon as its pipeline runs/);
    expect(document.querySelector("[data-meta-notice] button")).toBeNull();
    vi.resetModules();
    await facts(unpublished(), { needsCredentials: true });
    expect(text("[data-meta-notice]")).toMatch(/needs an API key or account from the publisher/);
  });

  it("offers a retry when the API is down, which fills the facts in", async () => {
    const { routes } = await facts(() => Promise.reject(new TypeError("down")));
    expect(text('[data-live="version"]')).toBe("Unavailable");
    expect(text("[data-meta-notice]")).toMatch(/Couldn't reach the API \(api\.climatedata\.dev\)/);
    routes["/v1/co2"] = META;
    $("[data-meta-notice] button").click();
    await vi.waitFor(() => expect(text('[data-live="version"]')).toBe("2026-12-01.abc"));
  });
});

describe("the series explorer", () => {
  const routes = () => ({
    "/v1/co2/locations": LOCATIONS,
    "/v1/co2/co2/mlo.json": seriesDoc(420),
    "/v1/co2/co2/spo.json": seriesDoc(410),
    "/v1/co2/ch4/mlo.json": seriesDoc(1900),
  });
  const start = async (more: Parameters<typeof serve>[0] = {}, query = "", cfg = config()) => {
    const api = await open(FACTS + SERIES, cfg, { ...routes(), ...more }, query);
    await vi.waitFor(() => expect($("[data-chart]").querySelector("svg, .notice, .chart-state:not([role])") ?? $("#ex-location").textContent).toBeTruthy());
    return api;
  };
  const charted = () => vi.waitFor(() => expect($("[data-chart] svg")).toBeTruthy());

  it("lists the places by name and charts the dataset's default one", async () => {
    await start();
    await charted();
    expect(texts("#ex-series option")).toEqual(["CO₂", "Methane"]);
    expect(texts("#ex-location option")).toEqual(["Mauna Loa (mlo)", "South Pole (spo)"]);
    expect($<HTMLSelectElement>("#ex-location").value).toBe("mlo");
    expect($<HTMLSelectElement>("#ex-location").disabled).toBe(false);
    expect($("[data-filter-field]").hidden).toBe(true);
    expect(text("#ex-title")).toBe("CO₂: Mauna Loa");
    expect(text("[data-chart-summary]")).toMatch(/^2 values from 2025 to 2026\. Lowest 420 ppm/);
    expect($<HTMLAnchorElement>('[data-link="csv"]').href).toBe(`${BASE}/v1/co2/co2/mlo.csv`);
    expect(text("#snippets-code-curl code")).toContain("/v1/co2/co2/mlo.json");
    expect(location.search).toBe("");
    expect($("[data-chart]").hasAttribute("aria-busy")).toBe(false);
  });

  it("opens the series, place and value in the address, ignoring ones it doesn't have", async () => {
    await start({}, "?series=co2&location=spo&value=trend");
    await charted();
    expect(text("#ex-title")).toBe("CO₂: South Pole");
    expect(text("[data-chart-summary]")).toMatch(/Lowest 8 \(2026\)/);
    vi.resetModules();
    await start({}, "?series=nope&location=nope&value=nope");
    await charted();
    expect(text("#ex-title")).toBe("CO₂: Mauna Loa");
    expect($<HTMLSelectElement>("#ex-measure").value).toBe("value");
  });

  it("redraws and puts the choice in the address when a picker changes", async () => {
    await start();
    await charted();
    choose("#ex-location", "spo");
    await vi.waitFor(() => expect(text("[data-chart-summary]")).toMatch(/Lowest 410 ppm/));
    expect(location.search).toBe("?series=co2&location=spo&value=value");
    choose("#ex-measure", "trend");
    await vi.waitFor(() => expect(text("[data-chart-summary]")).toMatch(/Lowest 8 /));
    choose("#ex-series", "ch4"); // has no South Pole, so it falls back to the default place
    await vi.waitFor(() => expect(text("#ex-title")).toBe("Methane: Mauna Loa"));
    expect(location.search).toBe("?series=ch4&location=mlo&value=trend");
  });

  it("shows the values as a table only when it is opened", async () => {
    await start();
    await charted();
    expect(text("[data-table-slot]")).toBe("Open to see every value in a table.");
    const details = $<HTMLDetailsElement>("details");
    details.open = true;
    details.dispatchEvent(new Event("toggle"));
    await vi.waitFor(() => expect(texts("[data-table-slot] tbody th")).toEqual(["2026", "2025"]));
  });

  it("finds a place by name or id in a long list, keeping the chosen one", async () => {
    const ids = Array.from({ length: 40 }, (_, i) => `st-${i + 1}`);
    const doc = { series: [{ id: "co2", name: "", locations: ids }], locations: [{ id: "st-7", name: "Lucky Peak" }] };
    await start({ "/v1/co2/locations": doc, "/v1/co2/co2/st-1.json": seriesDoc(1) }, "?location=st-1");
    await charted();
    expect($("[data-filter-field]").hidden).toBe(false);
    expect(texts("#ex-location option").slice(0, 3)).toEqual(["Lucky Peak (st-7)", "st-1", "st-2"]);
    type("#ex-filter", "luc");
    type("#ex-filter", " LUCKY ");
    await vi.waitFor(() => expect(texts("#ex-location option")).toEqual(["Lucky Peak (st-7)", "st-1"]));
    expect($<HTMLSelectElement>("#ex-location").value).toBe("st-1");
  });

  it("shows the newest choice even when an older answer arrives later", async () => {
    let release!: (r: Response) => void;
    const slow = new Promise<Response>((resolve) => (release = resolve));
    await start({ "/v1/co2/co2/spo.json": () => slow });
    await charted();
    choose("#ex-location", "spo");
    choose("#ex-location", "mlo");
    release(json(seriesDoc(410)));
    await vi.waitFor(() => expect($("[data-chart]").hasAttribute("aria-busy")).toBe(false));
    await new Promise((r) => setTimeout(r, 20));
    expect(text("#ex-title")).toBe("CO₂: Mauna Loa");
    expect(text("[data-chart-summary]")).toMatch(/Lowest 420 ppm/);
  });

  it("offers a retry when a chart or the list of places fails", async () => {
    const down = () => Promise.reject(new TypeError("down"));
    const api = await start({ "/v1/co2/co2/mlo.json": down });
    await vi.waitFor(() => expect(text("[data-chart] .notice")).toMatch(/Couldn't reach the API/));
    expect(text("[data-chart-summary]")).toBe("");
    api.routes["/v1/co2/co2/mlo.json"] = seriesDoc(420);
    $("[data-chart] button").click();
    await charted();

    vi.resetModules();
    const list = await start({ "/v1/co2/locations": down });
    await vi.waitFor(() => expect(texts("#ex-location option")).toEqual(["Unavailable"]));
    list.routes["/v1/co2/locations"] = LOCATIONS;
    $("[data-chart] button").click();
    await charted();
  });

  it("says when nothing is published", async () => {
    await start({ "/v1/co2/locations": { series: [{ id: "co2", name: "", locations: [] }], locations: [] } });
    await vi.waitFor(() => expect(text("[data-chart]")).toBe("No series have been published for this dataset yet."));
    expect(texts("#ex-location option")).toEqual(["None yet"]);
  });
});

describe("the table explorer", () => {
  const rowsOf = (n: number, state: string) => Array.from({ length: n }, (_, i) => ({ state, place: `${state}-${i + 1}`, pop: i === 1 ? null : 1000 + i }));
  const cfg = config({
    kind: "table",
    partition: "year",
    title: "Places",
    schema: [
      { name: "place", type: "str", unit: null },
      { name: "pop", type: "int", unit: "people" },
    ],
  });
  const routes = () => ({
    "/v1/co2/locations": { series: [{ id: "table", name: "", locations: ["2020", "all", "2010"] }], locations: [] },
    "/v1/co2/table/all.json": { meta: {}, rows: rowsOf(60, "VA") },
    "/v1/co2/table/2010.json": { meta: { units: { pop: "k" } }, rows: rowsOf(2, "MD") },
    "/v1/co2/table/2020.json": { meta: {}, rows: [] },
  });
  const start = (more: Parameters<typeof serve>[0] = {}, query = "", c = cfg) => open(FACTS + TABLE, c, { ...routes(), ...more }, query);
  const status = (expected: string) => vi.waitFor(() => expect(text("[data-pager-status]")).toBe(expected));
  const button = (name: string) => $<HTMLButtonElement>(`[data-page="${name}"]`);

  it("shows the first page of all the rows", async () => {
    await start();
    await status("Rows 1–25 of 60");
    expect(texts("#ex-partition option")).toEqual(["All rows", "2010", "2020"]);
    expect(texts("thead th")).toEqual(["place", "pop (people)"]);
    expect(text("caption")).toBe("Places: page 1 of 3");
    expect(texts("tbody tr:nth-child(2) td")).toEqual(["VA-2", "—"]);
    expect($("tbody td:nth-child(2)").className).toBe("num");
    expect($("tbody td").className).toBe("");
    expect([button("first").disabled, button("prev").disabled, button("next").disabled, button("last").disabled]).toEqual([true, true, false, false]);
  });

  it("pages forward and back, stopping at the ends", async () => {
    await start();
    await status("Rows 1–25 of 60");
    button("next").click();
    await status("Rows 26–50 of 60");
    button("last").click();
    await status("Rows 51–60 of 60");
    expect(button("next").disabled).toBe(true);
    expect(texts("tbody tr")).toHaveLength(10);
    button("prev").click();
    await status("Rows 26–50 of 60");
    button("first").click();
    await status("Rows 1–25 of 60");
  });

  it("filters the rows, starting again from the first page", async () => {
    await start();
    await status("Rows 1–25 of 60");
    button("last").click();
    type("#ex-find", "x");
    type("#ex-find", "va-5");
    await status("Rows 1–11 of 11 matching (60 in all)");
    type("#ex-find", "nothing");
    await status("No rows match (60 in all)");
    expect(text("tbody")).toBe("No rows match the filter.");
  });

  // 2010 is second in the list on purpose: happy-dom 21 picks the wrong option when a later one is preselected.
  it("opens the partition in the address and switches between them", async () => {
    await start({}, "?rows=2010");
    await status("Rows 1–2 of 2");
    expect(text("caption")).toBe("Places, year 2010: page 1 of 1");
    expect(texts("thead th")).toEqual(["place", "pop (k)"]);
    choose("#ex-partition", "2020");
    await status("No rows");
    expect(text("tbody")).toBe("This partition has no rows.");
    expect(location.search).toBe("?rows=2020");
    expect(text("#snippets-code-curl code")).toContain("/v1/co2/table/2020.json");
    choose("#ex-partition", "all");
    await status("Rows 1–25 of 60");
    expect(location.search).toBe("");
  });

  it("takes the columns from the rows when the contract lists none", async () => {
    await start({}, "?rows=2010", config({ kind: "table" }));
    await status("Rows 1–2 of 2");
    expect(texts("thead th")).toEqual(["state", "place", "pop (k)"]);
  });

  it("ignores an answer for a partition that is no longer chosen", async () => {
    let release!: (r: Response) => void;
    const slow = new Promise<Response>((resolve) => (release = resolve));
    await start({ "/v1/co2/table/2010.json": () => slow });
    await status("Rows 1–25 of 60");
    choose("#ex-partition", "2010");
    choose("#ex-partition", "all");
    release(json({ meta: {}, rows: rowsOf(2, "MD") }));
    await new Promise((r) => setTimeout(r, 20));
    expect(text("[data-pager-status]")).toBe("Rows 1–25 of 60");
  });

  it("explains a table with no preview, and offers a retry after a failure", async () => {
    await start({ "/v1/co2/locations": { series: [], locations: [] } });
    await vi.waitFor(() => expect(text("[data-table-preview]")).toMatch(/too big for a preview/));
    expect(texts("#ex-partition option")).toEqual(["No preview"]);

    const down = () => Promise.reject(new TypeError("down"));
    vi.resetModules();
    const api = await start({ "/v1/co2/locations": down, "/v1/co2/table/all.json": down });
    await vi.waitFor(() => expect(texts("#ex-partition option")).toEqual(["Unavailable"]));
    api.routes["/v1/co2/locations"] = routes()["/v1/co2/locations"];
    $("[data-table-preview] button").click();
    await vi.waitFor(() => expect(texts("#ex-partition option")).toHaveLength(3));
    await vi.waitFor(() => expect(text("[data-table-preview]")).toMatch(/Couldn't reach the API/));
    expect($("[data-pager]").hidden).toBe(true);
    api.routes["/v1/co2/table/all.json"] = routes()["/v1/co2/table/all.json"];
    $("[data-table-preview] button").click();
    await status("Rows 1–25 of 60");
  });
});

describe("the file list", () => {
  const cfg = config({ kind: "files" });
  const listed = () => [...document.querySelectorAll("[data-file-list] li")].map((li) => [text("a", li), text("span", li), $<HTMLAnchorElement>("a", li).href]);
  const ready = () => vi.waitFor(() => expect(document.querySelector("[data-file-list] a")).toBeTruthy());

  it("lists the downloads and JSON files with their sizes", async () => {
    await open(FACTS + FILES, cfg, { "/v1/co2/locations": { series: [{ id: "tiles", locations: ["a b"] }], locations: [] } });
    await ready();
    expect(listed()).toEqual([
      ["download/co2.csv", "1.5 kB", `${BASE}/v1/co2/download/co2.csv`],
      ["tiles/a b.json", "", `${BASE}/v1/co2/tiles/a%20b.json`],
    ]);
    expect(text("#snippets-code-curl code")).toContain("download/co2.csv");
  });

  it.each([
    ["a list", [{ path: "b.geojson", bytes: 20, url: "https://files.example/b.geojson" }, { path: "a.geojson" }], "https://files.example/b.geojson"],
    ["an object", { "b.geojson": { bytes: 20 }, "a.geojson": {} }, `${BASE}/v1/co2/b.geojson`],
  ])("reads the version's files from %s, without the list of places", async (_name, files, url) => {
    await open(FACTS + FILES, cfg, { "/v1/co2": { ...META, downloads: [], files } });
    await ready();
    expect(listed()).toEqual([
      ["a.geojson", "", `${BASE}/v1/co2/a.geojson`],
      ["b.geojson", "20 B", url],
    ]);
  });

  it("says when there are no files, and offers a retry after a failure", async () => {
    await open(FACTS + FILES, cfg, { "/v1/co2": { ...META, downloads: [] } });
    await vi.waitFor(() => expect(text("[data-file-list]")).toBe("The current version lists no downloadable files."));
    vi.resetModules();
    const api = await open(FACTS + FILES, cfg, { "/v1/co2": () => Promise.reject(new TypeError("down")) });
    await vi.waitFor(() => expect(text("[data-file-list]")).toMatch(/Couldn't reach the API/));
    api.routes["/v1/co2"] = META;
    $("[data-file-list] button").click();
    await ready();
  });
});

it("does nothing on a page without the dataset's config or an explorer", async () => {
  page("<p>Hello</p>");
  const { fetch } = serve({});
  await import("../src/client/dataset-page");
  expect(fetch).not.toHaveBeenCalled();
  for (const kind of ["series", "table", "files"] as const) {
    vi.resetModules();
    page("<p>Hello</p>", { "dataset-config": config({ kind }) });
    await import("../src/client/dataset-page");
  }
  expect(fetch).not.toHaveBeenCalled();
  expect(text("p")).toBe("Hello");
});
