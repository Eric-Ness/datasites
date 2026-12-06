// query_table for partitions too big to read whole: answer from the dataset's Parquet download by byte range.
//
// The pipeline writes the Parquet file from the same sorted table as the partition files, so a partition's rows
// appear in the Parquet file in the same order as in its JSON, and the answer is the same either way. The reader:
//   1. reads the footer (cached per file), and keeps the row groups whose statistics can hold the partition;
//   2. reads only the partition, filter and sort columns of those groups, one group at a time, to find the matches;
//   3. reads the returned columns only for the groups holding the rows on the requested page.
// Memory stays near one row group's worth of the columns being read; CPU grows with the row groups touched.
import { parquetMetadataAsync, parquetRead, type AsyncBuffer, type FileMetaData } from "hyparquet";
import { compressors } from "hyparquet-compressors";
import { matches, sortOrder, type Filter } from "./filter";

export interface ParquetQuery {
  /** The partition column, and the partition's name ("all" for the whole table). */
  partitionColumn: string | null;
  partition: string;
  /** The table's key: the order of its "all" partition, which a partition-first file doesn't keep. */
  key: string[];
  filters: Filter[];
  sort?: { column: string; descending?: boolean };
  /** The columns to return, in order. */
  columns: string[];
  offset: number;
  limit: number;
  /** Refuse (answer tooBig) rather than scan more rows than this for matches. */
  maxScanRows: number;
}

export interface ParquetAnswer {
  /** Set, with nothing else filled in, when the rows to scan exceed maxScanRows. */
  tooBig?: { scanRows: number };
  matched: number;
  rows: Record<string, unknown>[];
  /** Row groups read for matching, of the file's total; for the answer's notes and for tests. */
  groupsScanned: number;
  groupsTotal: number;
}

// Polars writes dates as INT32 DATE and 64-bit ints as INT64; the partition JSON has "YYYY-MM-DD" strings and plain
// numbers. These parsers make the Parquet values match the JSON's.
const parsers = {
  dateFromDays: (days: number) => new Date(days * 86_400_000).toISOString().slice(0, 10),
};

/** A value as the partition JSON has it. */
export function jsonValue(v: unknown): unknown {
  if (v === undefined || v === null) return null;
  if (typeof v === "bigint") return Number(v);
  if (typeof v === "number" && Number.isNaN(v)) return null;
  if (v instanceof Date) return v.toISOString();
  return v;
}

/** A partition's name for a row's value, as the pipeline names it (Python's str()). */
export function partitionName(v: unknown): string {
  v = jsonValue(v);
  if (v === null) return "None";
  if (typeof v === "boolean") return v ? "True" : "False";
  return String(v);
}

const ascii = (s: string) => /^[\x20-\x7e]*$/.test(s);

/** Whether a row group's statistics allow it to hold rows of this partition. Unknown statistics mean yes. */
export function groupMayHold(stats: { min_value?: unknown; max_value?: unknown; null_count?: bigint | number } | undefined, partition: string, rows: number): boolean {
  if (!stats) return true;
  const nulls = stats.null_count === undefined ? undefined : Number(stats.null_count);
  if (partition === "None") return nulls === undefined || nulls > 0;
  if (nulls === rows) return false;
  const { min_value: lo, max_value: hi } = stats;
  if (lo === undefined || lo === null || hi === undefined || hi === null) return true;
  if (typeof lo === "string" && typeof hi === "string") {
    // Parquet orders strings by unsigned bytes; JavaScript by UTF-16 units. They agree on printable ASCII.
    if (!ascii(lo) || !ascii(hi) || !ascii(partition)) return true;
    return lo <= partition && partition <= hi;
  }
  if ((typeof lo === "number" || typeof lo === "bigint") && (typeof hi === "number" || typeof hi === "bigint")) {
    if (!/^-?\d+(\.\d+)?$/.test(partition)) return false;
    const p = Number(partition);
    return Number(lo) <= p && p <= Number(hi);
  }
  return true;
}

interface Group {
  start: number;
  rows: number;
}

/**
 * The column chunks of rows [start, end), fetched all at once: the reader would otherwise fetch them one by one, and
 * each fetch is a round trip to R2. Reads outside them go to the file.
 */
async function prefetched(file: AsyncBuffer, metadata: FileMetaData, columns: string[], start: number, end: number): Promise<AsyncBuffer> {
  const wanted = new Set(columns);
  const spans: { from: number; to: number }[] = [];
  let first = 0;
  for (const rg of metadata.row_groups) {
    const last = first + Number(rg.num_rows);
    if (last > start && first < end) {
      for (const chunk of rg.columns) {
        const m = chunk.meta_data;
        if (!m || !wanted.has(m.path_in_schema.join("."))) continue;
        const data = Number(m.data_page_offset);
        const dict = m.dictionary_page_offset === undefined ? undefined : Number(m.dictionary_page_offset);
        const from = dict !== undefined && dict > 0 && dict < data ? dict : data;
        spans.push({ from, to: from + Number(m.total_compressed_size) });
      }
    }
    first = last;
  }
  const held = await Promise.all(spans.map(async (s) => ({ ...s, bytes: await file.slice(s.from, s.to) })));
  return {
    byteLength: file.byteLength,
    slice(from: number, to?: number) {
      const stop = to ?? file.byteLength;
      const hit = held.find((h) => from >= h.from && stop <= h.to);
      return hit ? hit.bytes.slice(from - hit.from, stop - hit.from) : file.slice(from, to);
    },
  };
}

/** Reads some columns of rows [start, end) as one array per column. */
async function readColumns(source: AsyncBuffer, metadata: FileMetaData, columns: string[], start: number, end: number): Promise<Map<string, unknown[]>> {
  const out = new Map<string, unknown[]>(columns.map((c) => [c, new Array<unknown>(end - start)]));
  const file = await prefetched(source, metadata, columns, start, end);
  await parquetRead({
    file,
    metadata,
    columns,
    rowStart: start,
    rowEnd: end,
    compressors,
    parsers,
    onChunk: ({ columnName, columnData, rowStart }) => {
      const target = out.get(columnName);
      if (!target) return;
      for (let i = 0; i < columnData.length; i++) {
        const at = rowStart + i - start;
        if (at >= 0 && at < target.length) target[at] = columnData[i];
      }
    },
  });
  return out;
}

const COLUMN_BATCH = 8;

/** The pipeline's sort (Polars): nulls first, numbers by value, text by code point. */
export function keyOrder(a: unknown[], b: unknown[]): number {
  for (let i = 0; i < a.length; i++) {
    const x = a[i];
    const y = b[i];
    if (x === y) continue;
    if (x === null) return -1;
    if (y === null) return 1;
    if (typeof x === "number" && typeof y === "number") return x - y;
    if (typeof x === "boolean" && typeof y === "boolean") return x ? 1 : -1;
    const s = String(x);
    const t = String(y);
    if (s !== t) return s < t ? -1 : 1;
  }
  return 0;
}
const cache = new Map<string, FileMetaData>();

/** The file's footer, cached by its identity (the blob hash in the ETag): a published file never changes. */
export async function metadataFor(file: AsyncBuffer, id: string): Promise<FileMetaData> {
  const hit = cache.get(id);
  if (hit) return hit;
  const metadata = await parquetMetadataAsync(file);
  if (cache.size >= 16) cache.delete(cache.keys().next().value!);
  cache.set(id, metadata);
  return metadata;
}

export async function queryParquet(file: AsyncBuffer, metadata: FileMetaData, q: ParquetQuery): Promise<ParquetAnswer> {
  const names = metadata.schema.slice(1).map((e) => e.name);
  const groups: Group[] = [];
  let start = 0;
  for (const rg of metadata.row_groups) {
    groups.push({ start, rows: Number(rg.num_rows) });
    start += Number(rg.num_rows);
  }
  const whole = q.partition === "all" || !q.partitionColumn;
  const pi = q.partitionColumn ? names.indexOf(q.partitionColumn) : -1;
  if (!whole && pi < 0) throw new Error(`the Parquet file has no column ${q.partitionColumn}`);
  const candidates = groups.filter(
    (g, i) => whole || groupMayHold(metadata.row_groups[i]!.columns[pi]?.meta_data?.statistics, q.partition, g.rows),
  );

  const scanRows = candidates.reduce((n, g) => n + g.rows, 0);

  // The whole table is in key order in its table/all files, but a partition-first file isn't: put the matches in key
  // order first, so an unsorted answer and the ties of a sorted one come out as from the JSON. (Tables have an "all"
  // partition only up to 50,000 rows, so this stays cheap.)
  const byKey = whole && q.partitionColumn !== null;
  const needed = [
    ...new Set([
      ...(whole ? [] : [q.partitionColumn!]),
      ...q.filters.map((f) => f.column),
      ...(q.sort ? [q.sort.column] : []),
      ...(byKey ? q.key : []),
    ]),
  ];
  const end = q.offset + q.limit;
  let matched = 0;
  const picked: number[] = []; // file row indexes of the rows to return, in answer order
  const sortable: { at: number; key: unknown; order?: unknown[] }[] = [];
  const keyed: { at: number; key: unknown[] }[] = [];

  if (needed.length > 0 && scanRows > q.maxScanRows) {
    return { tooBig: { scanRows }, matched: 0, rows: [], groupsScanned: 0, groupsTotal: groups.length };
  }
  if (needed.length === 0) {
    // The whole table, unfiltered and unsorted: the page is a plain row range.
    matched = start;
    for (let at = q.offset; at < Math.min(end, start); at++) picked.push(at);
  } else {
    for (const g of candidates) {
      const cols = await readColumns(file, metadata, needed, g.start, g.start + g.rows);
      const part = whole ? null : cols.get(q.partitionColumn!)!;
      const filters = q.filters.map((f) => ({ f, values: cols.get(f.column)! }));
      const sortKey = q.sort ? cols.get(q.sort.column)! : null;
      const keyCols = byKey ? q.key.map((k) => cols.get(k)!) : null;
      for (let i = 0; i < g.rows; i++) {
        if (part && partitionName(part[i]) !== q.partition) continue;
        if (!filters.every(({ f, values }) => matches(jsonValue(values[i]), f.op, f.value))) continue;
        const order = keyCols?.map((c) => jsonValue(c[i]));
        if (sortKey) sortable.push({ at: g.start + i, key: jsonValue(sortKey[i]), order });
        else if (order) keyed.push({ at: g.start + i, key: order });
        else if (matched >= q.offset && matched < end) picked.push(g.start + i);
        matched++;
      }
    }
    if (q.sort) {
      const cmp = sortOrder(q.sort!.descending);
      if (byKey) sortable.sort((a, b) => keyOrder(a.order!, b.order!));
      sortable.sort((a, b) => cmp(a.key, b.key));
      for (const s of sortable.slice(q.offset, end)) picked.push(s.at);
    } else if (byKey) {
      keyed.sort((a, b) => keyOrder(a.key, b.key));
      for (const k of keyed.slice(q.offset, end)) picked.push(k.at);
    }
  }

  // Read the returned columns only where the page's rows are, one row group at a time.
  const values = new Map<number, Record<string, unknown>>();
  for (const g of groups) {
    const here = picked.filter((at) => at >= g.start && at < g.start + g.rows);
    if (here.length === 0) continue;
    const lo = Math.min(...here);
    const hi = Math.max(...here) + 1;
    const rows = new Map(here.map((at) => [at, {} as Record<string, unknown>]));
    // A few columns at a time, so a wide table (echo-facilities has 60 columns) never has a whole row group decoded.
    for (let b = 0; b < q.columns.length; b += COLUMN_BATCH) {
      const batch = q.columns.slice(b, b + COLUMN_BATCH);
      const cols = await readColumns(file, metadata, batch, lo, hi);
      for (const at of here) for (const c of batch) rows.get(at)![c] = jsonValue(cols.get(c)![at - lo]);
    }
    for (const [at, row] of rows) values.set(at, Object.fromEntries(q.columns.map((c) => [c, row[c]])));
  }
  return {
    matched,
    rows: picked.map((at) => values.get(at)!),
    groupsScanned: needed.length === 0 ? 0 : candidates.length,
    groupsTotal: groups.length,
  };
}
