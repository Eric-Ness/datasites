// The API's handlers, run in-process. A tool reads data exactly as GET api.<domain>/v1/... would (version
// resolution, file shards, quarantine, the edge cache), without a network hop and without the API's own limits:
// the env handed over has no KEYS, rate-limit or usage bindings, so the API middleware treats the call as an
// unmetered keyless request. The MCP layer has already limited and will meter the tool call as a whole.
import { app } from "@datasites/api/index";
import { datasets, sites, type Dataset, type Site } from "@datasites/registry";

export interface Ctx {
  env: Env;
  /** The API base that data links use, when not api.<domain>: the staging API, or API_BASE. */
  apiBase?: string;
  /** Absent in unit tests; the API's handlers then skip their deferred cache writes' waitUntil. */
  exec?: ExecutionContext;
}

export const liveSites: readonly Site[] = sites.filter((s) => s.status === "live");
const liveSite = new Map(liveSites.map((s) => [s.id, s]));

/** A dataset of a live site, by its id (ids are unique across sites). */
export function findDataset(id: string): { dataset: Dataset; site: Site } | null {
  const dataset = datasets.find((d) => d.id === id);
  const site = dataset ? liveSite.get(dataset.site) : undefined;
  return dataset && site ? { dataset, site } : null;
}

export function apiGet(ctx: Ctx, site: Site, path: string, init: { method?: "GET" | "HEAD"; headers?: Record<string, string> } = {}): Promise<Response> {
  const env = { DATA: ctx.env.DATA, ENV: ctx.env.ENV } as unknown as Env;
  const req = new Request(`https://api.${site.domain}${path}`, {
    method: init.method ?? "GET",
    headers: { "user-agent": "datasites-mcp", ...init.headers },
  });
  return Promise.resolve(app.fetch(req, env, ctx.exec));
}

/** GET a JSON document from the API; an error response becomes its problem detail. */
export async function apiJson<T>(ctx: Ctx, site: Site, path: string): Promise<{ ok: true; body: T } | { ok: false; status: number; detail: string }> {
  const res = await apiGet(ctx, site, path);
  if (!res.ok) {
    const problem = (await res.json().catch(() => null)) as { detail?: string } | null;
    return { ok: false, status: res.status, detail: problem?.detail ?? `HTTP ${res.status}` };
  }
  return { ok: true, body: (await res.json()) as T };
}

/** A public URL for an API path: api.<domain> in production; the staging API with ?site= elsewhere. */
export function publicUrl(ctx: Ctx, site: Site, path: string): string {
  const base = ctx.apiBase;
  if (!base) return `https://api.${site.domain}${path}`;
  return `${base}${path}${path.includes("?") ? "&" : "?"}site=${encodeURIComponent(site.id)}`;
}

/**
 * Where links point for a request to this Worker. On workers.dev (staging) that is the staging API on the same account:
 * datasites-mcp-staging.<account>.workers.dev -> datasites-api-staging.<account>.workers.dev.
 */
export function apiBaseFor(env: Env, hostname: string): string | undefined {
  if (env.API_BASE) return env.API_BASE;
  const m = /^datasites-mcp(-[a-z0-9-]+)?\.([a-z0-9-]+)\.workers\.dev$/.exec(hostname);
  return m ? `https://datasites-api${m[1] ?? ""}.${m[2]}.workers.dev` : undefined;
}

export function pageUrl(site: Site, dataset: string): string {
  return `https://${site.domain}/datasets/${dataset}/`;
}
