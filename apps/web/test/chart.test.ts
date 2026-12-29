// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountChart, renderDataTable, type ChartConfig } from "../src/client/chart";
import { toPoints, type Point } from "../src/client/chart-math";
import { $, FakeObserver, text, texts } from "./fixtures/page";

const years = (from: number, values: (number | null)[]): Point[] =>
  toPoints(values.map((value, i) => ({ date: String(from + i), value })), "date", "value", "year");
const line = (points: Point[], label = "CO2", color = "red") => ({ label, points, color });
const config = (points: Point[], more: Partial<ChartConfig> = {}): ChartConfig => ({
  title: "Carbon dioxide",
  unit: "ppm",
  timeType: "year",
  lines: [line(points)],
  ...more,
});

let box: HTMLElement;
beforeEach(() => {
  FakeObserver.all = [];
  vi.stubGlobal("ResizeObserver", FakeObserver);
  vi.stubGlobal("requestAnimationFrame", (run: () => void) => (run(), 1));
  vi.stubGlobal("cancelAnimationFrame", () => {});
  document.body.innerHTML = `<div id="box"></div><button id="other"></button>`;
  box = $("#box");
});
afterEach(() => vi.unstubAllGlobals());

const press = (key: string, shiftKey = false) => {
  const event = new KeyboardEvent("keydown", { key, shiftKey, cancelable: true });
  box.dispatchEvent(event);
  return event;
};
const said = () => text("[aria-live]", box);
const tip = () => $(".chart-tip", box);

function movePointer(clientX: number) {
  const overlay = $("rect", box);
  overlay.getBoundingClientRect = () => ({ left: 100, width: 400 }) as DOMRect;
  overlay.dispatchEvent(new MouseEvent("pointermove", { clientX }));
}

describe("mountChart", () => {
  it("says so when there is nothing to chart, and clears up after itself", () => {
    const unmount = mountChart(box, config(years(2000, [null, null])));
    expect(text(".chart-state", box)).toBe("This series has no values to chart.");
    expect(box.querySelector("svg")).toBeNull();
    unmount();
    expect(box.childNodes).toHaveLength(0);
    mountChart(box, config([], { lines: [] }));
    expect(text(".chart-state", box)).toBe("This series has no values to chart.");
  });

  it("names and describes the chart, and labels the axes", () => {
    mountChart(box, config(years(2000, [10, 20, 25, 25, 25, 25, 25, 25, 30])));
    const svg = $("svg", box);
    const [title, desc] = svg.getAttribute("aria-labelledby")!.split(" ");
    expect(text(`#${title}`)).toBe("Carbon dioxide");
    expect(text(`#${desc}`)).toBe("9 values from 2000 to 2008. Lowest 10 ppm (2000), highest 30 ppm (2008), latest 30 ppm (2008).");
    expect(box.getAttribute("aria-label")).toBe("Carbon dioxide. Use the left and right arrow keys to read the values.");
    expect(texts(".chart-axis text", box)).toEqual(["10", "15", "20", "25", "30", "ppm", "2000", "2002", "2004", "2006", "2008"]);
  });

  it("draws higher values higher and later ones further right", () => {
    mountChart(box, config(years(2000, [10, 30])));
    const [, x0, y0, x1, y1] = /^M([\d.]+),([\d.]+)L([\d.]+),([\d.]+)$/.exec($(".chart-line", box).getAttribute("d")!)!.map(Number);
    expect(x0).toBe(0);
    expect(x1).toBeGreaterThan(x0!);
    expect(y1).toBe(0);
    expect(y0).toBeGreaterThan(y1!);
  });

  it("breaks the line at missing values and draws a lone value as a dot", () => {
    mountChart(box, config(years(2000, [1, 2, null, 5, null, 3, 4])));
    expect(box.querySelectorAll("path.chart-line")).toHaveLength(2);
    expect(box.querySelectorAll('circle[r="2"]')).toHaveLength(1);
  });

  it("centers a single date, and shortens very large numbers", () => {
    mountChart(box, config(years(2000, [40e12]), { unit: null }));
    const dot = $('circle[r="2"]', box);
    expect(Number(dot.getAttribute("cx"))).toBeCloseTo(Number($("rect", box).getAttribute("width")) / 2);
    expect(texts(".chart-axis text", box)).toContain("40T");
  });

  it("reads the values out with the arrow, page, Home and End keys", () => {
    mountChart(box, config(years(1980, Array.from({ length: 40 }, (_, i) => i))));
    expect(tip().hidden).toBe(true);
    box.focus();
    expect(said()).toBe("2019: 39 ppm");
    const steps: [string, boolean, string][] = [
      ["ArrowLeft", false, "2018: 38 ppm"],
      ["ArrowLeft", true, "2016: 36 ppm"],
      ["ArrowRight", false, "2017: 37 ppm"],
      ["ArrowRight", true, "2019: 39 ppm"],
      ["ArrowRight", false, "2019: 39 ppm"],
      ["Home", false, "1980: 0 ppm"],
      ["ArrowLeft", false, "1980: 0 ppm"],
      ["PageDown", false, "1982: 2 ppm"],
      ["PageUp", false, "1980: 0 ppm"],
      ["End", false, "2019: 39 ppm"],
    ];
    for (const [key, shift, expected] of steps) {
      expect(press(key, shift).defaultPrevented, key).toBe(true);
      expect(said(), key).toBe(expected);
    }
    expect(tip().hidden).toBe(false);
    expect(tip().textContent).toBe("201939 ppm");
  });

  it("leaves other keys alone, and hides the cursor on Escape and when focus leaves", () => {
    mountChart(box, config(years(2000, [1, 2])));
    box.focus();
    expect(press("a").defaultPrevented).toBe(false);
    expect(press("Escape").defaultPrevented).toBe(false);
    expect(tip().hidden).toBe(true);
    expect($(".chart-cursor", box).style.display).toBe("none");
    press("Home");
    expect(tip().hidden).toBe(false);
    $("#other").focus();
    expect(tip().hidden).toBe(true);
  });

  it("follows the pointer to the nearest date without announcing it", () => {
    mountChart(box, config(years(2000, [1, 2, 3, 4, 5])));
    movePointer(300);
    expect(tip().textContent).toBe("20023 ppm");
    expect(tip().style.transform).toBe("");
    expect(said()).toBe("");
    movePointer(100);
    expect(tip().textContent).toBe("20001 ppm");
    expect(tip().style.transform).toBe("translate(0, calc(-100% - 12px))");
    movePointer(500);
    expect(tip().textContent).toBe("20045 ppm");
    expect(tip().style.transform).toBe("translate(-100%, calc(-100% - 12px))");
    $("rect", box).dispatchEvent(new MouseEvent("pointerleave"));
    expect(tip().hidden).toBe(true);
  });

  it("keeps the keyboard cursor when the pointer leaves", () => {
    mountChart(box, config(years(2000, [1, 2])));
    box.focus();
    $("rect", box).dispatchEvent(new MouseEvent("pointerleave"));
    expect(tip().hidden).toBe(false);
  });

  it("reads every line at a date, and never borrows a neighbouring date's value", () => {
    const lines = [line(years(2001, [7]), "Station B", "blue"), line(years(2000, [1, 2]), "Station A", "red")];
    mountChart(box, config([], { lines }));
    box.focus();
    expect(said()).toBe("2001: Station B 7 ppm, Station A 2 ppm");
    expect(box.querySelectorAll(".chart-cursor circle")).toHaveLength(2);
    press("Home");
    expect(said()).toBe("2000: Station B no value, Station A 1 ppm");
    expect(box.querySelectorAll(".chart-cursor circle")).toHaveLength(1);
    expect(texts(".chart-tip span", box)).toEqual(["Station B: no value", "Station A: 1 ppm"]);
    expect(text("desc", box)).toMatch(/^Station B: 1 values .* Station A: 2 values /);
  });

  it("redraws at the box's new width, keeping the cursor, until it is removed", () => {
    let width = 500;
    Object.defineProperty(box, "clientWidth", { get: () => width });
    const unmount = mountChart(box, config(years(2000, [1, 2, 3])));
    box.focus();
    press("Home");
    const before = $("svg", box);
    expect(before.getAttribute("width")).toBe("500");
    FakeObserver.fire(box);
    expect($("svg", box)).toBe(before); // same width, nothing to redraw
    width = 900;
    FakeObserver.fire(box);
    expect($("svg", box).getAttribute("width")).toBe("900");
    expect($("svg", box).getAttribute("height")).toBe("380");
    expect(tip().textContent).toBe("20001 ppm");
    unmount();
    expect(box.childNodes).toHaveLength(0);
    expect(FakeObserver.all[0]!.watching).toEqual([]);
  });
});

describe("renderDataTable", () => {
  const rows = () => [...box.querySelectorAll("tbody tr")].map((tr) => texts("th, td", tr));

  it("lists every date of every line, newest first, with a dash for no value", () => {
    const lines = [line(years(2000, [1, null]), "A"), line(years(2001, [5, 6]), "B")];
    renderDataTable(box, config([], { lines }));
    expect(texts("thead th", box)).toEqual(["Date", "A (ppm)", "B (ppm)"]);
    expect(rows()).toEqual([
      ["2002", "—", "6"],
      ["2001", "—", "5"],
      ["2000", "1", "—"],
    ]);
    expect(text("caption", box)).toBe("3 values, newest first.");
  });

  it("keeps the latest rows of a long series and says so", () => {
    renderDataTable(box, config(years(1000, Array.from({ length: 1500 }, (_, i) => i % 7)), { unit: null }), 2);
    expect(rows().map((r) => r[0])).toEqual(["2499", "2498"]);
    expect(texts("thead th", box)).toEqual(["Date", "CO2"]);
    expect(text("caption", box)).toBe("The latest 2 of 1,500 values, newest first. The CSV has all of them.");
  });
});
