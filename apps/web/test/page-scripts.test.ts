// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { $, BASE, FakeObserver, json, page, serve, text, texts, unpublished } from "./fixtures/page";

beforeEach(() => {
  vi.resetModules();
  FakeObserver.all = [];
  vi.stubGlobal("ResizeObserver", FakeObserver);
  vi.stubGlobal("IntersectionObserver", FakeObserver);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const down = () => Promise.reject(new TypeError("down"));

describe("dom helpers", () => {
  it("builds elements, leaving out empty properties and children", async () => {
    const { el } = await import("../src/client/dom");
    const node = el("button", { class: "a", disabled: true, hidden: false, title: undefined, tabindex: 0 }, "x", null, false, undefined, el("b", { text: "<y>" }));
    expect(node.outerHTML).toBe('<button class="a" disabled="" tabindex="0">x<b>&lt;y&gt;</b></button>');
  });

  it("announces errors as alerts, with a retry button only when there is something to retry", async () => {
    const { notice } = await import("../src/client/dom");
    const retry = vi.fn();
    const error = notice("error", "Broken", retry);
    expect([error.className, error.getAttribute("role")]).toEqual(["notice notice-error", "alert"]);
    $("button", error).click();
    expect(retry).toHaveBeenCalledOnce();
    const info = notice("info", "Fine");
    expect([info.className, info.getAttribute("role"), info.querySelector("button")]).toEqual(["notice", "status", null]);
  });

  it("reads a page's JSON config, or null when it is missing or broken", async () => {
    const { readConfig } = await import("../src/client/dom");
    page("", { good: { a: 1 }, bad: "{oops" });
    expect(readConfig("good")).toEqual({ a: 1 });
    expect(readConfig("bad")).toBeNull();
    expect(readConfig("missing")).toBeNull();
  });
});

describe("copy buttons", () => {
  const open = async (writeText: (t: string) => Promise<void>) => {
    vi.useFakeTimers();
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    page(`<pre id="code"> curl x </pre><button data-copy="code" hidden>Copy</button>
      <div><blockquote>Source: NOAA</blockquote><button data-copy="" hidden>Copy text</button></div>
      <button data-copy="nowhere" hidden>Copy</button>`);
    return (await import("../src/client/copy")).enhanceCopyButtons;
  };

  it("copies the named code, or the text beside the button, and says so", async () => {
    const write = vi.fn(async (_: string) => {});
    const enhance = await open(write);
    enhance(); // a second script on the page must not add a second listener
    const [code, quote, broken] = [...document.querySelectorAll("button")];
    expect(code!.hidden).toBe(false);
    code!.click();
    await vi.advanceTimersByTimeAsync(60);
    expect(write.mock.calls).toEqual([["curl x"]]);
    expect(code!.textContent).toBe("Copied");
    expect(text("[role=status]")).toBe("Copied to the clipboard");
    await vi.advanceTimersByTimeAsync(2000);
    expect(code!.textContent).toBe("Copy");
    quote!.click();
    await vi.advanceTimersByTimeAsync(60);
    expect(write).toHaveBeenLastCalledWith("Source: NOAA");
    broken!.click();
    await vi.advanceTimersByTimeAsync(60);
    expect(broken!.textContent).toBe("Copy failed");
    expect(write).toHaveBeenCalledTimes(2);
    expect(document.querySelectorAll("[role=status]")).toHaveLength(1);
  });

  it("admits it when the browser refuses", async () => {
    await open(() => Promise.reject(new Error("denied")));
    $("button").click();
    await vi.advanceTimersByTimeAsync(60);
    expect(text("button")).toBe("Copy failed");
    expect(text("[role=status]")).toMatch(/^Couldn't copy/);
  });

  it("leaves the buttons hidden without a clipboard", async () => {
    vi.stubGlobal("navigator", {});
    page(`<button data-copy="x" hidden>Copy</button>`);
    await import("../src/client/copy");
    expect($("button").hidden).toBe(true);
  });
});

describe("tabs", () => {
  const tabs = () => [...document.querySelectorAll<HTMLElement>("[role=tab]")];
  const shown = () => ["a", "b", "c"].filter((id) => !$(`#${id}`).hidden);
  const open = async () => {
    page(`<div data-tabs>${["a", "b", "c"].map((id) => `<button role="tab" aria-controls="${id}" aria-selected="${id === "b"}">${id}</button>`).join("")}
      <div id="a"></div><div id="b"></div><div id="c"></div></div>`);
    return (await import("../src/client/tabs")).enhanceTabs;
  };

  it("shows the selected tab's panel, then the one clicked", async () => {
    const enhance = await open();
    enhance();
    expect(shown()).toEqual(["b"]);
    tabs()[2]!.click();
    expect(shown()).toEqual(["c"]);
    expect(tabs().map((t) => [t.getAttribute("aria-selected"), t.tabIndex])).toEqual([["false", -1], ["false", -1], ["true", 0]]);
  });

  it("moves with the arrow, Home and End keys, wrapping round", async () => {
    await open();
    let from = 1;
    for (const [key, to] of [["ArrowRight", 2], ["ArrowRight", 0], ["ArrowLeft", 2], ["ArrowLeft", 1], ["Home", 0], ["End", 2]] as const) {
      const event = new KeyboardEvent("keydown", { key, cancelable: true });
      tabs()[from]!.dispatchEvent(event);
      expect(event.defaultPrevented).toBe(true);
      expect(document.activeElement, `${key} from ${from}`).toBe(tabs()[to]);
      expect(shown()).toEqual([["a", "b", "c"][to]]);
      from = to;
    }
    const other = new KeyboardEvent("keydown", { key: "x", cancelable: true });
    tabs()[from]!.dispatchEvent(other);
    expect(other.defaultPrevented).toBe(false);
    expect(shown()).toEqual(["c"]);
  });
});

describe("dataset cards", () => {
  const card = (id: string) => `<li data-dataset-card="${id}"><span data-coverage></span></li>`;
  const none = { start: null, end: null };

  it("adds coverage and dates, and counts what isn't published", async () => {
    page(`<p data-catalog-summary hidden></p>${card("co2")}${card("ch4")}${card("new")}<li data-dataset-card="bare"></li>`);
    serve({
      "/v1/catalog": {
        datasets: [
          { id: "co2", current: "v1", published_at: new Date(Date.now() - 3 * 3_600_000).toISOString(), coverage: { start: "1958", end: "2026" } },
          { id: "ch4", current: "v1", published_at: null, coverage: { start: "1983", end: null } },
          { id: "new", current: null, published_at: null, coverage: none },
        ],
      },
    });
    await import("../src/client/catalog");
    await vi.waitFor(() => expect(texts("[data-coverage]")).toEqual(["1958 to 2026 · updated 3 hours ago", "From 1983", "Not published yet"]));
    expect(text("[data-catalog-summary]")).toBe("2 published, 1 not published yet.");
    expect($("[data-catalog-summary]").hidden).toBe(false);
  });

  it("leaves the cards as they are when the API is down, and asks nothing without cards", async () => {
    page(card("co2"));
    const { fetch } = serve({});
    await import("../src/client/catalog");
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    await new Promise((r) => setTimeout(r, 5));
    expect(text("[data-coverage]")).toBe("");
    vi.resetModules();
    page("");
    await import("../src/client/catalog");
    expect(fetch).toHaveBeenCalledOnce();
  });
});

describe("the status page", () => {
  const BODY = `<div data-status-root><div data-status-overall></div><button data-status-refresh hidden></button><div data-status-table></div></div>`;
  const dataset = (id: string, status: string, more = {}) => ({
    id, status, version: "v1", checked_at: "2026-12-01T00:00:00Z", source_updated_at: null, sla: "", consecutive_failures: 0, last_error: null, ...more,
  }); // prettier-ignore
  const open = async (datasets: object[], overall = "ok", known: object[] = []) => {
    page(BODY, { "status-config": { datasets: known } });
    const api = serve({ "/v1/status": { generated_at: "2026-12-01T00:00:00Z", overall, datasets } });
    await import("../src/client/status-page");
    await vi.waitFor(() => expect($("[data-status-refresh]").hidden).toBe(false));
    return api;
  };
  const rows = () => [...document.querySelectorAll("tbody tr")].map((tr) => texts("th, td", tr));

  it("lists each dataset, with notes on what is wrong and the ones not published yet", async () => {
    await open(
      [
        dataset("co2", "failing", { consecutive_failures: 3, last_error: "HTTP 500", sla: "P2D" }),
        dataset("ch4", "ok", { consecutive_failures: 1 }),
        dataset("gone", "discontinued"),
      ],
      "degraded",
      [{ id: "co2", title: "Carbon dioxide" }, { id: "new", title: "New one" }],
    );
    expect(text("[data-status-overall] strong")).toBe("1 of 3 published datasets need attention.");
    expect($("[data-status-overall]").className).toBe("notice notice-warn");
    expect(rows().map((r) => [r[0], r[1], r[2], r[5]])).toEqual([
      ["Carbon dioxide", "Failing", "v1", "3 failed runs in a row. HTTP 500. Expected to change at least every 2 days"],
      ["ch4", "OK", "v1", "1 failed run in a row"],
      ["gone", "Discontinued", "v1", "—"],
      ["New one", "Not published yet", "—", "—"],
    ]);
    expect(rows()[0]![4]).toBe("—");
    expect($<HTMLAnchorElement>("tbody a").getAttribute("href")).toBe("/datasets/co2/");
    expect($("tbody time").getAttribute("datetime")).toBe("2026-12-01T00:00:00Z");
  });

  it.each([
    [[dataset("a", "ok")], "The published dataset is current."],
    [[dataset("a", "ok"), dataset("b", "ok")], "All 2 published datasets are current."],
    [[], "No datasets have been published on this site yet."],
  ])("sums up %#", async (datasets, expected) => {
    await open(datasets);
    expect(text("[data-status-overall] strong")).toBe(expected);
    expect($("[data-status-overall]").className).toBe("notice");
    if (!datasets.length) expect(text("tbody")).toBe("Nothing to show yet.");
  });

  it("asks the API again on Refresh, and recovers from a failure", async () => {
    const { fetch, routes } = await open([dataset("a", "ok")]);
    const refresh = $<HTMLButtonElement>("[data-status-refresh]");
    refresh.click(); // /v1/status?refresh=<now>, which has no answer here
    await vi.waitFor(() => expect(text("[data-status-overall] strong")).toBe("The status API can't be reached right now."));
    expect(text("[data-status-table]")).toMatch(/^Use Refresh to try again/);
    expect(refresh.disabled).toBe(false);
    expect(fetch.mock.calls[1]![0]).toMatch(/\/v1\/status\?refresh=\d+$/);
    vi.spyOn(Date, "now").mockReturnValue(7);
    routes["/v1/status?refresh=7"] = { generated_at: "2026-12-02T00:00:00Z", overall: "ok", datasets: [dataset("a", "ok")] };
    refresh.click();
    await vi.waitFor(() => expect(text("[data-status-overall] strong")).toBe("The published dataset is current."));
    vi.restoreAllMocks();
  });

  it("does nothing on other pages", async () => {
    page("");
    const { fetch } = serve({});
    await import("../src/client/status-page");
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("the keys page", () => {
  const BODY = `<div data-keys-root data-api-base="${BASE}/">
    <form data-email-form><input name="email" value="you@example.org"><input name="cf-turnstile-response" value="ok"><button type="submit">Go</button><div data-email-result></div></form>
    <p data-email-off hidden></p><p id="gh"><a data-github-link></a></p><p data-github-off hidden></p></div>`;
  const open = async (routes: Parameters<typeof serve>[0] = {}, body = BODY) => {
    page(body);
    const api = serve({ "/keys": {}, ...routes });
    await import("../src/client/keys-page");
    await new Promise((r) => setTimeout(r, 5));
    return api;
  };
  const submit = () => $("form").dispatchEvent(new Event("submit", { cancelable: true }));
  const result = (expected: string) => vi.waitFor(() => expect(text("[data-email-result]")).toBe(expected));
  const hidden = () => ["form", "[data-email-off]", "#gh", "[data-github-off]"].map((s) => $(s).hasAttribute("hidden"));

  it("hides the ways in that are switched off", async () => {
    await open({ "/keys": { email: false, github: false } });
    expect(hidden()).toEqual([true, false, true, false]);
    vi.resetModules();
    await open({ "/keys": { email: true, github: true } });
    expect(hidden()).toEqual([false, true, false, true]);
    vi.resetModules();
    await open({ "/keys": down });
    expect(hidden()).toEqual([false, true, false, true]);
  });

  it("sends the form and says to check the inbox", async () => {
    const reset = vi.fn();
    vi.stubGlobal("turnstile", { reset });
    const { fetch } = await open({ "/keys/email": {} });
    const event = new Event("submit", { cancelable: true });
    $("form").dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    expect($<HTMLButtonElement>("button").disabled).toBe(true);
    await result("Check your inbox for your key.");
    const [url, init] = fetch.mock.calls[1]!;
    expect(url).toBe(`${BASE}/keys/email`);
    expect(init!.method).toBe("POST");
    expect(String(init!.body)).toBe("email=you%40example.org&cf-turnstile-response=ok");
    await vi.waitFor(() => expect($<HTMLButtonElement>("button").disabled).toBe(false));
    expect(reset).toHaveBeenCalledOnce();
  });

  it("waits for the bot check", async () => {
    const { fetch } = await open({}, BODY.replace('value="ok"', 'value=""'));
    submit();
    await result("The bot check hasn't finished yet. Wait a moment and try again. What this means");
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("explains a refusal with a link to what it means", async () => {
    const api = await open({ "/keys/email": () => json({ type: "https://visualizedata.dev/keys/#too-many", detail: "Three a day." }, 429) });
    submit();
    await result("Three a day. What this means");
    expect($("[data-email-result] a").getAttribute("href")).toBe("#too-many");
    expect($("[data-email-result] div").getAttribute("role")).toBe("alert");
    api.routes["/keys/email"] = () => new Response("<html>", { status: 502 });
    submit();
    await result("The sign-up failed (HTTP 502).");
    api.routes["/keys/email"] = down;
    submit();
    await result("Couldn't reach the API. Check your connection and try again.");
  });
});

describe("the gallery", () => {
  const card = (id: string) => `<li data-gallery-item="${id}"><ul data-legend hidden></ul><div data-chart></div><details><div data-table-slot></div></details></li>`;
  const item = (id: string, more = {}) => ({
    id, title: `Chart ${id}`, site: "climatedata", siteName: "Climate Data", base: BASE, dataset: "co2", lines: [{ series: "co2", location: "mlo", label: "Mauna Loa" }],
    measure: "value", timeColumn: "date", timeType: "month", ...more,
  }); // prettier-ignore
  const doc = { meta: { units: { value: "degC" } }, data: [{ date: "2025-01", value: 1 }, { date: "2026-01", value: 4 }] };
  const open = async (items: object[], routes: Parameters<typeof serve>[0]) => {
    page((items as { id: string }[]).map((i) => card(i.id)).join(""), { "gallery-config": items });
    const api = serve(routes);
    await import("../src/client/gallery-page");
    return api;
  };
  const drawn = (id: string) => vi.waitFor(() => expect($(`[data-gallery-item="${id}"] svg`)).toBeTruthy());

  it("draws lines from the API with a legend and a table", async () => {
    const lines = [{ series: "co2", location: "mlo", label: "Mauna Loa" }, { series: "co2", location: null, label: "First listed" }];
    await open([item("a", { lines })], {
      "/v1/co2/locations": { series: [{ id: "co2", locations: ["spo"] }] },
      "/v1/co2/co2/mlo.json": doc,
      "/v1/co2/co2/spo.json": doc,
    });
    await drawn("a");
    expect(texts("[data-legend] li")).toEqual(["Mauna Loa", "First listed"]);
    expect($("[data-legend]").hidden).toBe(false);
    expect(texts(".chart-axis text")).toContain("°C");
    expect(text("[data-table-slot]")).toBe("Open to see every value in a table.");
    const details = $<HTMLDetailsElement>("details");
    details.open = true;
    details.dispatchEvent(new Event("toggle"));
    await vi.waitFor(() => expect(texts("[data-table-slot] tbody th")).toEqual(["2026-01", "2025-01"]));
  });

  it("can chart the change over a year, in the unit given", async () => {
    await open([item("a", { transform: "yoy", unit: "points" })], { "/v1/co2/co2/mlo.json": doc });
    await drawn("a");
    expect(text("desc")).toMatch(/latest 3 points \(Jan 2026\)/);
    expect($("[data-legend]").hidden).toBe(true);
  });

  it("loads the first four, and the rest as they scroll into view", async () => {
    const { fetch } = await open(["a", "b", "c", "d", "e"].map((id) => item(id)), { "/v1/co2/co2/mlo.json": doc });
    await drawn("d");
    const last = $('[data-gallery-item="e"]');
    expect(last.querySelector("svg")).toBeNull();
    FakeObserver.fire(last, false);
    expect(text("[data-chart]", last)).toBe("");
    FakeObserver.fire(last);
    await drawn("e");
    expect(FakeObserver.all[0]!.watching).not.toContain(last);
    expect(fetch).toHaveBeenCalledOnce(); // one shared answer
  });

  it("draws everything at once where the browser can't watch scrolling", async () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    delete (window as { IntersectionObserver?: unknown }).IntersectionObserver;
    await open(["a", "b", "c", "d", "e"].map((id) => item(id)), { "/v1/co2/co2/mlo.json": doc });
    await drawn("e");
  });

  it("keeps one broken chart from spoiling the others, and retries it", async () => {
    const { routes } = await open([item("a", { dataset: "ch4" }), item("b"), item("c", { lines: [{ series: "x", location: null, label: "" }] })], {
      "/v1/co2/co2/mlo.json": doc,
      "/v1/co2/locations": { series: [] },
      "/v1/ch4/co2/mlo.json": () => unpublished(),
    });
    await drawn("b");
    const a = $('[data-gallery-item="a"]');
    await vi.waitFor(() => expect(text("[data-chart]", a)).toMatch(/^Climate Data's data couldn't be loaded\. This dataset hasn't been published yet/));
    await vi.waitFor(() => expect(text('[data-gallery-item="c"] .notice')).toMatch(/Something went wrong while loading data \(api\.climatedata\.dev\)/));
    routes["/v1/ch4/co2/mlo.json"] = doc;
    $("button", a).click();
    await drawn("a");
  });
});

describe("an indicator page", () => {
  const BODY = `<div data-chart></div><details class="data-table"><div data-table-slot></div></details>`;
  const trend = { title: "Good air days", unit: "percent", label: "Median county", points: [[2023, 70], [2024, 72.5]] };

  it("draws the values built into the page and lists them on request", async () => {
    page(BODY, { "indicator-chart": trend });
    const { fetch } = serve({});
    await import("../src/client/indicator-page");
    expect(text("desc")).toMatch(/^2 values from 2023 to 2024\. .*latest 72\.5 % \(2024\)\.$/);
    const details = $<HTMLDetailsElement>("details");
    details.open = true;
    details.dispatchEvent(new Event("toggle"));
    expect(texts("tbody tr").map((r) => r.replace(/\s/g, ""))).toEqual(["202472.5", "202370"]);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("does nothing without a trend", async () => {
    page(BODY);
    await import("../src/client/indicator-page");
    expect(document.querySelector("svg")).toBeNull();
  });
});
