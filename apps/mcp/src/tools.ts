// The five tools. All read-only; every answer is JSON text the model reads, under MAX_CHARS, and carries what it
// needs to cite the data (source, attribution, license, version) and the dataset's caveats ("read_with_care").
// Errors say what to do next, because the model reads them.
import type { Dataset, Site } from "@datasites/registry";
import { datasets } from "@datasites/registry";
import { z } from "zod";
import { apiGet, apiJson, findDataset, liveSites, pageUrl, publicUrl, type Ctx } from "./api";
import { OPS, matches, sortOrder, type Op, type Value } from "./filter";
import { metadataFor, queryParquet } from "./parquet";
import { findPlaces, placeName } from "./places";

/** The most a tool answer may hold. Anything bigger is cut to fit and points to a file instead. */
export const MAX_CHARS = 25_000;
/** The biggest table partition query_table reads whole; bigger ones are answered from the Parquet download by range. */
export const MAX_TABLE_BYTES = 10_000_000;
/**
 * The most rows a Parquet answer scans for matches (the row groups that can hold the partition). About 1.5 s of CPU
 * for a few columns; past it the answer is download links. Tables written partition-first stay far below it.
 */
export const MAX_SCAN_ROWS = 1_500_000;
export const MAX_ROWS = 200;

export interface ToolResult {
  [key: string]: unknown;
  content: { type: "text"; text: string }[];
  isError?: boolean;
}

export const ok = (body: unknown): ToolResult => ({ content: [{ type: "text", text: JSON.stringify(body) }] });
export const fail = (message: string): ToolResult => ({ content: [{ type: "text", text: message }], isError: true });

const VERSION = z
  .string()
  .regex(/^\d{4}-\d{2}-\d{2}\.[0-9a-f]{10}$/)
  .optional()
  .describe("A past version id (from describe_dataset) to read instead of the current one, for reproducible answers.");
const DATASET = z.string().min(1).max(64).describe("The dataset id, from search_datasets (for example co2-monthly).");

// ---- shared pieces -----------------------------------------------------------------------------------------

interface SourceInfo {
  name: string;
  publisher?: string | null;
  url: string;
  license: string;
  commercial_ok: boolean | null;
  attribution: string;
}

interface Meta {
  dataset: string;
  kind: "series" | "table" | "files";
  title: string;
  description: string;
  notes: string[];
  version: string;
  current_version: string;
  published_at: string | null;
  cadence: string;
  source: SourceInfo;
  coverage: { start: string | null; end: string | null };
  validation: { status: string; warnings: string[] };
  series: { id: string; name: string }[];
  key?: string[];
  partition?: string | null;
  downloads: { name: string; bytes: number; url: string }[];
  files?: { path: string; bytes: number; url: string }[];
}

interface Locations {
  kind: string;
  series: { id: string; name: string; locations: string[] }[];
  locations: { id: string; name: string }[];
}

/** How to cite an answer, from the dataset's source and the version the data came from. */
function cite(site: Site, d: Dataset, version: string | null) {
  return {
    dataset: d.id,
    site: site.domain,
    version,
    source: d.source.name,
    publisher: d.source.publisher,
    license: d.source.license,
    attribution: d.source.attribution,
    page: pageUrl(site, d.id),
  };
}

const care = (d: Dataset) => (d.notes.length ? { read_with_care: d.notes } : {});

function unknownDataset(id: string): ToolResult {
  const near = rank(words(id.replace(/-/g, " ")), null).slice(0, 5).map((r) => r.d.id);
  return fail(`There is no dataset "${id}".${near.length ? ` Similar: ${near.join(", ")}.` : ""} Use search_datasets to find dataset ids.`);
}

const ref = (d: Dataset, version?: string) => (version ? `${d.id}@${version}` : d.id);

/** The most rows (from the start, or from the end) whose answer still fits in MAX_CHARS. */
export function fitRows<T>(rows: T[], build: (shown: T[]) => unknown, fromEnd = false): { body: unknown; shown: number } {
  const pick = (n: number) => (fromEnd ? rows.slice(rows.length - n) : rows.slice(0, n));
  const size = (n: number) => JSON.stringify(build(pick(n))).length;
  if (size(rows.length) <= MAX_CHARS) return { body: build(rows), shown: rows.length };
  let lo = 0;
  let hi = rows.length;
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (size(mid) <= MAX_CHARS) lo = mid;
    else hi = mid - 1;
  }
  return { body: build(pick(lo)), shown: lo };
}

const firstSentence = (text: string) => {
  const m = /^(.{20,220}?[.!?])(\s|$)/.exec(text);
  return m ? m[1]! : text.length > 220 ? `${text.slice(0, 217)}...` : text;
};

// ---- search_datasets ------------------------------------------------------------------------------------------

const STOP = new Set(
  "a an and are at about by data dataset datasets do does find for from how i in is it me of on or per show the there to what which with".split(" "),
);

export function words(query: string): string[] {
  return [...new Set((query.toLowerCase().match(/[a-z0-9.]+/g) ?? []).map((w) => w.replace(/^\.+|\.+$/g, "")).filter((w) => w && !STOP.has(w)))];
}

const stem = (w: string) => (w.length > 4 && w.endsWith("s") && !w.endsWith("ss") ? w.slice(0, -1) : w);

function fieldsOf(d: Dataset, site: Site): [string, number][] {
  return [
    [d.title, 3],
    [d.id.replace(/-/g, " "), 3],
    [`${Object.values(d.series).join(" ")} ${d.schema.map((c) => `${c.name.replace(/_/g, " ")} ${c.description ?? ""}`).join(" ")}`, 2],
    [d.description, 1],
    [`${site.id} ${site.name} ${site.tagline}`, 1],
    [`${d.source.name} ${d.source.publisher ?? ""}`, 1],
  ].map(([text, weight]) => [String(text).toLowerCase(), weight as number]);
}

function hit(text: string, word: string): boolean {
  const w = stem(word);
  if (w.length <= 3) return new RegExp(`(^|[^a-z0-9])${w.replace(/\./g, "\\.")}`).test(text);
  return text.includes(w);
}

function rank(query: string[], site: string | null) {
  const live = new Map(liveSites.map((s) => [s.id, s]));
  const out: { d: Dataset; site: Site; matched: number; score: number }[] = [];
  for (const d of datasets) {
    const s = live.get(d.site);
    if (!s || (site && s.id !== site)) continue;
    const fields = fieldsOf(d, s);
    let matched = 0;
    let score = 0;
    for (const w of query) {
      const best = Math.max(0, ...fields.filter(([text]) => hit(text, w)).map(([, weight]) => weight));
      if (best > 0) matched += 1;
      score += best;
    }
    if (matched > 0 || query.length === 0) out.push({ d, site: s, matched, score });
  }
  return out.sort((a, b) => b.matched - a.matched || b.score - a.score || a.d.title.localeCompare(b.d.title));
}

interface CatalogDoc {
  datasets: { id: string; current: string | null; published_at: string | null; coverage: { start: string | null; end: string | null }; discontinued: boolean }[];
}

export const searchInput = {
  query: z.string().max(200).describe("Words describing the data, for example 'county unemployment' or 'PM2.5 embassy'. May be empty when site is given."),
  site: z.string().max(40).optional().describe("Only this site, by id or domain (for example airdata or airdata.dev)."),
  limit: z.number().int().min(1).max(25).optional().describe("At most this many results (default 10)."),
};

export async function searchDatasets(ctx: Ctx, args: { query: string; site?: string; limit?: number }): Promise<ToolResult> {
  const siteArg = args.site?.toLowerCase().replace(/^https?:\/\//, "").replace(/\/.*$/, "");
  const site = siteArg ? liveSites.find((s) => s.id === siteArg || s.domain === siteArg) : null;
  if (siteArg && !site) return fail(`No site "${args.site}". Sites: ${liveSites.map((s) => `${s.id} (${s.tagline})`).join("; ")}.`);
  const query = words(args.query);
  if (query.length === 0 && !site) return fail("Give some words to search for, or a site to list its datasets.");

  const ranked = rank(query, site?.id ?? null);
  // Only published datasets: the catalogs say which have a current version.
  const sitesNeeded = [...new Set(ranked.map((r) => r.site))];
  const catalogs = new Map<string, CatalogDoc>();
  await Promise.all(
    sitesNeeded.map(async (s) => {
      const res = await apiJson<CatalogDoc>(ctx, s, "/v1/catalog");
      if (res.ok) catalogs.set(s.id, res.body);
    }),
  );
  const limit = args.limit ?? 10;
  const results = ranked
    .map((r) => ({ ...r, entry: catalogs.get(r.site.id)?.datasets.find((e) => e.id === r.d.id) }))
    .filter((r) => r.entry?.current)
    .slice(0, limit)
    .map(({ d, site: s, entry, matched }) => ({
      dataset: d.id,
      site: s.domain,
      title: d.title,
      kind: d.kind,
      summary: firstSentence(d.description),
      coverage: entry!.coverage,
      cadence: d.cadence,
      published_at: entry!.published_at,
      ...(entry!.discontinued ? { discontinued: true } : {}),
      ...(d.notes.length ? { has_caveats: true } : {}),
      ...(query.length ? { matched_words: `${matched} of ${query.length}` } : {}),
    }));
  if (results.length === 0) {
    return ok({
      results: [],
      hint: `Nothing matched. Try other words, or list a site's datasets with site=<id>. Sites: ${liveSites.map((s) => `${s.id} (${s.tagline})`).join("; ")}.`,
    });
  }
  return ok({ results, next: "Call describe_dataset with a dataset id for its columns, locations or partitions, caveats and source." });
}

// ---- describe_dataset -----------------------------------------------------------------------------------------

export const describeInput = {
  dataset: DATASET,
  location_query: z
    .string()
    .max(100)
    .optional()
    .describe("Words or an id to find locations (series datasets) or partitions (tables) by, for example 'Cook County' or 'TX'."),
  version: VERSION,
};

export async function describeDataset(ctx: Ctx, args: { dataset: string; location_query?: string; version?: string }): Promise<ToolResult> {
  const found = findDataset(args.dataset);
  if (!found) return unknownDataset(args.dataset);
  const { dataset: d, site } = found;
  const meta = await apiJson<Meta>(ctx, site, `/v1/${ref(d, args.version)}`);
  if (!meta.ok) return fail(`${d.id}: ${meta.detail}`);
  const m = meta.body;
  const locs = d.kind === "files" ? null : await apiJson<Locations>(ctx, site, `/v1/${ref(d, args.version)}/locations`);
  const L = locs?.ok ? locs.body : null;

  const q = args.location_query?.trim() || undefined;
  const found2 = (ids: string[], names: ReadonlyMap<string, string>) => (q ? findPlaces(ids, names, q) : { ids, exact: true });
  const queried = (n: number, exact: boolean) =>
    q ? { query: q, matching: n, ...(exact ? {} : { note: "No place matched every word; these match the most words." }) } : {};

  const body: Record<string, unknown> = {
    dataset: d.id,
    site: site.domain,
    kind: d.kind,
    title: m.title,
    description: m.description,
    ...care(d),
    version: m.version,
    current_version: m.current_version,
    published_at: m.published_at,
    update_cadence: m.cadence,
    coverage: m.coverage,
    columns: d.schema.map((c) => ({ name: c.name, type: c.type, unit: c.unit, ...(c.description ? { description: c.description } : {}), ...(c.nullable ? { nullable: true } : {}) })),
    ...(m.validation.warnings.length ? { validation_warnings: m.validation.warnings } : {}),
  };

  if (d.kind === "series" && L) {
    const names = new Map(L.locations.map((l) => [l.id, l.name]));
    const all = new Set(L.series.flatMap((s) => s.locations));
    const { ids: matching, exact } = found2([...all].sort(), names);
    body.series = L.series.map((s) => ({ id: s.id, name: s.name, locations: s.locations.length }));
    body.locations = {
      total: all.size,
      ...queried(matching.length, exact),
      shown: matching.slice(0, 50).map((id) => ({ id, name: placeName(id, names.get(id)) })),
      ...(matching.length > 50 ? { more: "Pass location_query to find a particular place." } : {}),
    };
    body.next = "Call get_series with a series id and a location id from this list.";
  } else if (d.kind === "table") {
    const parts = (L?.series.find((s) => s.id === "table")?.locations ?? []).sort();
    const { ids: matching, exact } = found2(parts, new Map());
    body.key = m.key ?? d.key;
    body.partition_column = m.partition ?? d.partition;
    body.partitions = {
      total: parts.length,
      ...queried(matching.length, exact),
      shown: matching.slice(0, 100),
      ...(matching.length > 100 ? { more: "Pass location_query to find a partition." } : {}),
      ...(parts.includes("all") ? { note: "'all' holds every row." } : {}),
    };
    body.next = "Call query_table with a partition (or a filter on the partition column) and optional filters.";
  } else if (d.kind === "files") {
    body.files = (m.files ?? []).slice(0, 50).map((f) => ({ path: f.path, bytes: f.bytes, url: publicUrl(ctx, site, f.url) }));
    body.next = "These are files (GeoJSON and the like) to fetch by URL rather than query.";
  }
  body.downloads = m.downloads.map((x) => ({ name: x.name, bytes: x.bytes, url: publicUrl(ctx, site, x.url) }));
  body.source = { name: m.source.name, publisher: m.source.publisher ?? null, url: m.source.url, license: m.source.license, commercial_use_ok: m.source.commercial_ok };
  body.cite = cite(site, d, m.version);
  return ok(body);
}

// ---- get_series ---------------------------------------------------------------------------------------------

export const seriesInput = {
  dataset: DATASET,
  series: z.string().max(64).optional().describe("The series id (from describe_dataset). May be left out when the dataset has one series."),
  location: z.string().min(1).max(100).describe("The location id (from describe_dataset), for example us-ca, usa or us-county-06037."),
  start: z.string().max(10).optional().describe("First date to include: YYYY, YYYY-MM or YYYY-MM-DD."),
  end: z.string().max(10).optional().describe("Last date to include: YYYY, YYYY-MM or YYYY-MM-DD (a year or month includes all of it)."),
  version: VERSION,
};

/** Is a date inside [start, end]? A shorter bound compares on its own length, so end 2020 includes 2020-12. */
export function inRange(date: unknown, start?: string, end?: string): boolean {
  if (typeof date !== "string") return true;
  if (start && date.slice(0, start.length) < start) return false;
  if (end && date.slice(0, end.length) > end) return false;
  return true;
}

export async function getSeries(
  ctx: Ctx,
  args: { dataset: string; series?: string; location: string; start?: string; end?: string; version?: string },
): Promise<ToolResult> {
  const found = findDataset(args.dataset);
  if (!found) return unknownDataset(args.dataset);
  const { dataset: d, site } = found;
  if (d.kind !== "series") return fail(`${d.id} is a ${d.kind} dataset, not a series. ${d.kind === "table" ? "Use query_table." : "Use describe_dataset for its files."}`);
  const seriesIds = Object.keys(d.series);
  const series = args.series ?? (seriesIds.length === 1 ? seriesIds[0]! : undefined);
  if (!series) return fail(`${d.id} has several series; pass one of: ${seriesIds.map((s) => `${s} (${d.series[s]})`).join(", ")}.`);
  if (!d.series[series]) return fail(`${d.id} has no series "${series}". Series: ${seriesIds.map((s) => `${s} (${d.series[s]})`).join(", ")}.`);

  const path = `/v1/${ref(d, args.version)}/${encodeURIComponent(series)}/${encodeURIComponent(args.location)}`;
  const res = await apiGet(ctx, site, `${path}.json`);
  if (res.status === 404) {
    await res.body?.cancel();
    const locs = await apiJson<Locations>(ctx, site, `/v1/${ref(d, args.version)}/locations`);
    if (!locs.ok) return fail(`${d.id}: ${locs.detail}`);
    const names = new Map(locs.body.locations.map((l) => [l.id, l.name]));
    const here = locs.body.series.find((s) => s.id === series)?.locations ?? [];
    const near = findPlaces(here, names, args.location.replace(/[-_]/g, " ")).ids.slice(0, 10);
    return fail(
      `${d.id} has no location "${args.location}" in series ${series} (${here.length} locations). ` +
        (near.length ? `Did you mean: ${near.map((id) => `${id} (${placeName(id, names.get(id))})`).join(", ")}? ` : "") +
        "Call describe_dataset with location_query to find location ids.",
    );
  }
  if (!res.ok) {
    const p = (await res.json().catch(() => null)) as { detail?: string } | null;
    return fail(`${d.id}: ${p?.detail ?? `HTTP ${res.status}`}`);
  }
  const version = res.headers.get("x-data-version");
  const file = (await res.json()) as { meta: Record<string, unknown>; data: Record<string, unknown>[] };
  const rows = file.data.filter((r) => inRange(r.date, args.start, args.end));
  const build = (shown: Record<string, unknown>[]) => ({
    dataset: d.id,
    series,
    series_name: file.meta.series_name ?? d.series[series],
    location: args.location,
    location_name: placeName(args.location, file.meta.location_name as string | undefined),
    units: file.meta.units ?? {},
    ...care(d),
    rows_in_range: rows.length,
    ...(shown.length < rows.length
      ? { shown: shown.length, truncated: `Only the latest ${shown.length} rows fit; narrow start and end, or fetch the CSV.` }
      : {}),
    data: shown,
    csv: publicUrl(ctx, site, `${path}.csv`),
    cite: cite(site, d, version),
  });
  return ok(fitRows(rows, build, true).body);
}

// ---- query_table ----------------------------------------------------------------------------------------------

const VALUE = z.union([z.string(), z.number(), z.boolean(), z.null()]);

export const queryInput = {
  dataset: DATASET,
  partition: z.string().max(100).optional().describe("Which partition to read (from describe_dataset). Optional when a filter fixes the partition column, or the table has an 'all' partition."),
  filters: z
    .array(
      z.object({
        column: z.string().max(64),
        op: z.enum(OPS).describe("eq and ne ignore case for text; contains is a case-insensitive substring; in takes a list."),
        value: z.union([VALUE, z.array(VALUE).max(100)]),
      }),
    )
    .max(10)
    .optional()
    .describe("Rows must match every filter."),
  columns: z.array(z.string().max(64)).max(40).optional().describe("Only these columns (default: all)."),
  sort: z.object({ column: z.string().max(64), descending: z.boolean().optional() }).optional(),
  limit: z.number().int().min(1).max(MAX_ROWS).optional().describe(`Rows to return, at most ${MAX_ROWS} (default 50).`),
  offset: z.number().int().min(0).optional().describe("Skip this many matching rows first, to page through results."),
  version: VERSION,
};

export async function queryTable(
  ctx: Ctx,
  args: {
    dataset: string;
    partition?: string;
    filters?: { column: string; op: Op; value: Value | Value[] }[];
    columns?: string[];
    sort?: { column: string; descending?: boolean };
    limit?: number;
    offset?: number;
    version?: string;
  },
): Promise<ToolResult> {
  const found = findDataset(args.dataset);
  if (!found) return unknownDataset(args.dataset);
  const { dataset: d, site } = found;
  if (d.kind !== "table") return fail(`${d.id} is a ${d.kind} dataset, not a table. ${d.kind === "series" ? "Use get_series." : "Use describe_dataset for its files."}`);

  const names = d.schema.map((c) => c.name);
  const filters = args.filters ?? [];
  const asked = [...filters.map((f) => f.column), ...(args.columns ?? []), ...(args.sort ? [args.sort.column] : [])];
  const bad = asked.filter((c) => !names.includes(c));
  if (bad.length) return fail(`${d.id} has no column ${[...new Set(bad)].join(", ")}. Columns: ${names.join(", ")}.`);

  const locs = await apiJson<Locations>(ctx, site, `/v1/${ref(d, args.version)}/locations`);
  if (!locs.ok) return fail(`${d.id}: ${locs.detail}`);
  const parts = locs.body.series.find((s) => s.id === "table")?.locations ?? [];
  const byPartition = d.partition ? filters.find((f) => f.column === d.partition && f.op === "eq" && typeof f.value === "string") : undefined;
  const wanted = args.partition ?? (byPartition?.value as string | undefined) ?? (parts.includes("all") ? "all" : parts.length === 1 ? parts[0] : undefined);
  const partList = () => `Partitions${d.partition ? ` (by ${d.partition})` : ""}: ${parts.slice(0, 100).join(", ")}${parts.length > 100 ? ", ..." : ""}.`;
  if (!wanted) return fail(`${d.id} is split into ${parts.length} partitions; pass partition, or an eq filter on ${d.partition}. ${partList()}`);
  const partition = parts.find((p) => p === wanted) ?? parts.find((p) => p.toLowerCase() === wanted.toLowerCase());
  if (!partition) return fail(`${d.id} has no partition "${wanted}". ${partList()}`);

  const path = `/v1/${ref(d, args.version)}/table/${encodeURIComponent(partition)}`;
  const res = await apiGet(ctx, site, `${path}.json`, { method: "HEAD" });
  if (!res.ok) {
    const p = (await apiGet(ctx, site, `${path}.json`).then((r) => r.json()).catch(() => null)) as { detail?: string } | null;
    return fail(`${d.id}: ${p?.detail ?? `HTTP ${res.status}`}`);
  }
  const version = res.headers.get("x-data-version");
  const bytes = Number(res.headers.get("content-length") ?? 0);
  const offset = args.offset ?? 0;
  const limit = args.limit ?? 50;
  const columns = args.columns ?? names;
  const units = Object.fromEntries(d.schema.filter((c) => c.unit && columns.includes(c.name)).map((c) => [c.name, c.unit!]));

  let rows: Record<string, unknown>[];
  let matched: number;
  let readFrom: Record<string, unknown> = {};
  if (bytes <= MAX_TABLE_BYTES) {
    const got = await apiGet(ctx, site, `${path}.json`);
    if (!got.ok) return fail(`${d.id}: HTTP ${got.status}`);
    const file = (await got.json()) as { rows: Record<string, unknown>[] };
    let all = file.rows.filter((r) => filters.every((f) => matches(r[f.column], f.op, f.value)));
    if (args.sort) {
      const { column, descending } = args.sort;
      const cmp = sortOrder(descending);
      all = [...all].sort((a, b) => cmp(a[column], b[column]));
    }
    matched = all.length;
    rows = all.slice(offset, offset + limit).map((r) => Object.fromEntries(columns.map((c) => [c, r[c] ?? null])));
  } else {
    const big = await fromParquet(ctx, site, d, version, partition, { filters, sort: args.sort, columns, offset, limit });
    if ("error" in big) {
      const meta = await apiJson<Meta>(ctx, site, `/v1/${ref(d, args.version)}`);
      const downloads = meta.ok ? meta.body.downloads.map((x) => ({ name: x.name, bytes: x.bytes, url: publicUrl(ctx, site, x.url) })) : [];
      return fail(
        JSON.stringify({
          error: `Partition ${partition} of ${d.id} is ${(bytes / 1e6).toFixed(0)} MB; ${big.error}`,
          what_to_do: "Download the partition CSV or the full Parquet file and filter it locally.",
          partition_csv: publicUrl(ctx, site, `${path}.csv`),
          downloads,
          cite: cite(site, d, version),
        }),
      );
    }
    ({ rows, matched } = big);
    readFrom = { read_from: `the Parquet download (the partition is ${(bytes / 1e6).toFixed(0)} MB)` };
  }

  const build = (shown: Record<string, unknown>[]) => ({
    dataset: d.id,
    partition,
    matched,
    offset,
    returned: shown.length,
    ...(offset + shown.length < matched ? { more: `Pass offset ${offset + shown.length} for the next rows.` } : {}),
    ...(shown.length < rows.length ? { truncated: `Only ${shown.length} of the ${rows.length} requested rows fit; ask for fewer columns or rows.` } : {}),
    units,
    ...care(d),
    rows: shown,
    ...readFrom,
    partition_csv: publicUrl(ctx, site, `${path}.csv`),
    cite: cite(site, d, version),
  });
  return ok(fitRows(rows, build).body);
}

/** A partition too big to read whole, answered from the same version's Parquet download by range requests. */
async function fromParquet(
  ctx: Ctx,
  site: Site,
  d: Dataset,
  version: string | null,
  partition: string,
  q: { filters: { column: string; op: Op; value: Value | Value[] }[]; sort?: { column: string; descending?: boolean }; columns: string[]; offset: number; limit: number },
): Promise<{ rows: Record<string, unknown>[]; matched: number } | { error: string }> {
  const path = `/v1/${version ? `${d.id}@${version}` : d.id}/download/${d.id}.parquet`;
  const head = await apiGet(ctx, site, path, { method: "HEAD" });
  const byteLength = Number(head.headers.get("content-length") ?? 0);
  if (!head.ok || !byteLength) return { error: "too big to read whole, and this version has no Parquet file to read it from." };
  const file = {
    byteLength,
    async slice(start: number, end?: number): Promise<ArrayBuffer> {
      const last = (end ?? byteLength) - 1;
      const res = await apiGet(ctx, site, path, { headers: { range: `bytes=${start}-${last}` } });
      if (res.status !== 206) throw new Error(`range read of ${d.id}.parquet answered ${res.status}`);
      return res.arrayBuffer();
    },
  };
  try {
    const metadata = await metadataFor(file, head.headers.get("etag") ?? `${site.id}${path}`);
    const answer = await queryParquet(file, metadata, {
      partitionColumn: d.partition ?? null,
      partition,
      key: d.key ?? [],
      ...q,
      maxScanRows: MAX_SCAN_ROWS,
    });
    if (answer.tooBig) {
      return { error: `answering it means scanning ${answer.tooBig.scanRows.toLocaleString("en-US")} rows of the Parquet file, more than the ${MAX_SCAN_ROWS.toLocaleString("en-US")} allowed here.` };
    }
    return answer;
  } catch (e) {
    console.error("parquet", d.id, partition, e);
    return { error: "too big to read whole, and reading it from the Parquet file failed." };
  }
}

// ---- get_download_link ----------------------------------------------------------------------------------------

export const downloadInput = {
  dataset: DATASET,
  format: z.enum(["csv", "parquet"]).optional().describe("Only this format (default: both)."),
  version: VERSION,
};

export async function getDownloadLink(ctx: Ctx, args: { dataset: string; format?: "csv" | "parquet"; version?: string }): Promise<ToolResult> {
  const found = findDataset(args.dataset);
  if (!found) return unknownDataset(args.dataset);
  const { dataset: d, site } = found;
  const meta = await apiJson<Meta>(ctx, site, `/v1/${ref(d, args.version)}`);
  if (!meta.ok) return fail(`${d.id}: ${meta.detail}`);
  const downloads = meta.body.downloads
    .filter((x) => !args.format || x.name.endsWith(`.${args.format}`))
    .map((x) => ({ name: x.name, bytes: x.bytes, url: publicUrl(ctx, site, x.url) }));
  const v = args.version ? `@${args.version}` : "";
  return ok({
    dataset: d.id,
    version: meta.body.version,
    downloads,
    ...(d.kind === "table" ? { one_partition_csv: publicUrl(ctx, site, `/v1/${d.id}${v}/table/{partition}.csv`) } : {}),
    ...(d.kind === "series" ? { one_series_csv: publicUrl(ctx, site, `/v1/${d.id}${v}/{series}/{location}.csv`) } : {}),
    ...(downloads.length === 0 ? { note: d.kind === "files" ? "A files dataset has no bulk download; describe_dataset lists its files." : "No download in that format." } : {}),
    ...care(d),
    cite: cite(site, d, meta.body.version),
  });
}
