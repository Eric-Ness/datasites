// Builds the page a browser script expects, for tests that run in happy-dom. The scripts read the page as soon as
// they are imported, so: vi.resetModules(), then page(...), then serve(...), then import the script.

import { vi } from "vitest";

export const BASE = "https://api.climatedata.dev";

/** The <head> every page has, and `body`. `configs` are the JSON <script> elements, by id. */
export function page(body: string, configs: Record<string, unknown> = {}): void {
  document.head.innerHTML = `<meta name="datasites:api-base" content="${BASE}"><meta name="datasites:site" content="climatedata">`;
  document.body.innerHTML = body;
  for (const [id, config] of Object.entries(configs)) {
    const node = document.createElement("script");
    node.type = "application/json";
    node.id = id;
    node.textContent = typeof config === "string" ? config : JSON.stringify(config);
    document.body.append(node);
  }
}

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

/** The API's answer for a dataset it has no version of. */
export function unpublished(): Response {
  return json({ type: "https://climatedata.dev/docs/errors#unknown-dataset", title: "Unknown dataset", status: 404 }, 404);
}

type Answer = Response | Promise<Response> | (() => Response | Promise<Response>) | object;

/**
 * Answers fetch from `routes`, keyed by URL without the API base. Plain objects are sent as JSON; a function is
 * called for each request. Anything else asked for is a network failure. Returns the mock and the live routes.
 */
export function serve(routes: Record<string, Answer>) {
  const fetch = vi.fn(async (input: string | URL | Request, _init?: RequestInit): Promise<Response> => {
    const answer = routes[String(input).replace(BASE, "")];
    if (answer === undefined) throw new TypeError(`Failed to fetch ${String(input)}`);
    if (typeof answer === "function") return (answer as () => Response | Promise<Response>)();
    if (answer instanceof Response) return answer.clone();
    return answer instanceof Promise ? answer : json(answer);
  });
  vi.stubGlobal("fetch", fetch);
  return { fetch, routes };
}

export function $<T extends Element = HTMLElement>(selector: string, root: ParentNode = document): T {
  const found = root.querySelector<T>(selector);
  if (!found) throw new Error(`no ${selector} on the page`);
  return found;
}

export const text = (selector: string, root: ParentNode = document): string => $(selector, root).textContent!.replace(/\s+/g, " ").trim();
export const texts = (selector: string, root: ParentNode = document): string[] => [...root.querySelectorAll(selector)].map((n) => n.textContent!.trim());

export function choose(selector: string, value: string): void {
  const control = $<HTMLSelectElement>(selector);
  control.value = value;
  control.dispatchEvent(new Event("change"));
}

export function type(selector: string, value: string): void {
  const control = $<HTMLInputElement>(selector);
  control.value = value;
  control.dispatchEvent(new Event("input"));
}

/** ResizeObserver and IntersectionObserver never fire without a layout, so tests fire them by hand. */
export class FakeObserver {
  static all: FakeObserver[] = [];
  watching: Element[] = [];
  constructor(readonly callback: (entries: { target: Element; isIntersecting: boolean }[]) => void) {
    FakeObserver.all.push(this);
  }
  observe(target: Element) {
    this.watching.push(target);
  }
  unobserve(target: Element) {
    this.watching = this.watching.filter((t) => t !== target);
  }
  disconnect() {
    this.watching = [];
  }
  static fire(target: Element, isIntersecting = true) {
    for (const o of FakeObserver.all) if (o.watching.includes(target)) o.callback([{ target, isIntersecting }]);
  }
}
