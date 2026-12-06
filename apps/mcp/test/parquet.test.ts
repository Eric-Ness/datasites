// The Parquet reader against files the pipeline itself wrote (test/fixtures/make_parquet.py): for every query, the
// answer must equal the one query_table computes from the partition's JSON, in both the partition-first layout and
// the key-order layout of tables published before it.
import { readFileSync } from "node:fs";
import { parquetMetadata, type AsyncBuffer } from "hyparquet";
import { describe, expect, it } from "vitest";
import { matches, sortOrder, type Filter } from "../src/filter";
import { groupMayHold, partitionName, queryParquet, type ParquetQuery } from "../src/parquet";

const fixture = (name: string) => new URL(`./fixtures/${name}`, import.meta.url);
const bytes = (name: string) => {
  const b = readFileSync(fixture(name));
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer;
};

/** An in-memory file that counts the bytes read, like the Worker's range reads of R2. */
function file(name: string): AsyncBuffer & { read: number } {
  const buf = bytes(name);
  const f = {
    byteLength: buf.byteLength,
    read: 0,
    slice(start: number, end?: number) {
      const out = buf.slice(start, end ?? buf.byteLength);
      f.read += out.byteLength;
      return out;
    },
  };
  return f;
}

const partitions = JSON.parse(readFileSync(fixture("types.json"), "utf8")) as Record<string, Record<string, unknown>[]>;
const COLUMNS = ["id", "group", "count", "score", "flag", "day", "year", "stamp", "label"];

/** What query_table answers from a partition's JSON. */
function expected(q: ParquetQuery): { matched: number; rows: Record<string, unknown>[] } {
  let rows = partitions[q.partition]!.filter((r) => q.filters.every((f) => matches(r[f.column], f.op, f.value)));
  if (q.sort) {
    const cmp = sortOrder(q.sort.descending);
    const col = q.sort.column;
    rows = [...rows].sort((a, b) => cmp(a[col], b[col]));
  }
  return { matched: rows.length, rows: rows.slice(q.offset, q.offset + q.limit).map((r) => Object.fromEntries(q.columns.map((c) => [c, r[c] ?? null]))) };
}

const base = { partitionColumn: "group", key: ["id"], filters: [] as Filter[], columns: COLUMNS, offset: 0, limit: 50, maxScanRows: 1e9 };
const QUERIES: (Partial<ParquetQuery> & { partition: string })[] = [
  { partition: "alpha" },
  { partition: "beta", offset: 120, limit: 200 },
  { partition: "gamma", limit: 200 },
  { partition: "None", limit: 200 },
  { partition: "all", offset: 1_000, limit: 200 },
  { partition: "all", filters: [{ column: "flag", op: "eq", value: true }], limit: 200 },
  { partition: "alpha", filters: [{ column: "count", op: "gt", value: 5_000_000_000 }], sort: { column: "count", descending: true }, limit: 200 },
  { partition: "alpha", sort: { column: "score" }, limit: 200 },
  { partition: "alpha", sort: { column: "score", descending: true }, offset: 40, limit: 200 },
  { partition: "beta", sort: { column: "day", descending: true }, limit: 200 },
  { partition: "beta", filters: [{ column: "day", op: "gte", value: "2010-01-01" }, { column: "day", op: "lt", value: "2015-06-30" }] },
  { partition: "gamma", filters: [{ column: "label", op: "contains", value: "EAST" }], columns: ["id", "label"] },
  { partition: "gamma", filters: [{ column: "label", op: "in", value: ["north", ""] }], sort: { column: "label" }, limit: 200 },
  { partition: "None", filters: [{ column: "score", op: "eq", value: null }], columns: ["score", "id"], limit: 200 },
  { partition: "all", filters: [{ column: "year", op: "eq", value: "2001" }, { column: "stamp", op: "ne", value: null }], sort: { column: "stamp" }, limit: 200 },
  { partition: "all", filters: [{ column: "flag", op: "eq", value: "false" }], columns: ["id", "flag", "group"], offset: 300, limit: 200 },
  { partition: "alpha", offset: 10_000 },
];

describe("queryParquet", () => {
  for (const layout of ["types.parquet", "types-keyorder.parquet"]) {
    it(`answers every query exactly as the partition JSON does (${layout})`, async () => {
      const f = file(layout);
      const metadata = parquetMetadata(bytes(layout));
      for (const q of QUERIES) {
        const query = { ...base, ...q } as ParquetQuery;
        const got = await queryParquet(f, metadata, query);
        const want = expected(query);
        expect({ q, matched: got.matched, rows: got.rows }).toEqual({ q, ...want });
        // Key order of each row, too: the answer is JSON text.
        expect(JSON.stringify(got.rows)).toBe(JSON.stringify(want.rows));
      }
    });
  }

  it("reads fewer row groups and bytes when the file is partition-first", async () => {
    const q = { ...base, partition: "gamma", filters: [{ column: "flag", op: "eq", value: true }] } as ParquetQuery;
    const first = file("types.parquet");
    const keyed = file("types-keyorder.parquet");
    const a = await queryParquet(first, parquetMetadata(bytes("types.parquet")), q);
    const b = await queryParquet(keyed, parquetMetadata(bytes("types-keyorder.parquet")), q);
    expect(a.matched).toBe(b.matched);
    expect(a.groupsTotal).toBe(12);
    expect(a.groupsScanned).toBeLessThanOrEqual(3);
    expect(b.groupsScanned).toBe(12);
    expect(first.read).toBeLessThan(keyed.read / 2);
  });

  it("refuses, before reading any rows, a scan over maxScanRows", async () => {
    const f = file("types-keyorder.parquet");
    const metadata = parquetMetadata(bytes("types-keyorder.parquet"));
    const before = f.read;
    const got = await queryParquet(f, metadata, { ...base, partition: "gamma", filters: [{ column: "flag", op: "eq", value: true }], maxScanRows: 500 } as ParquetQuery);
    expect(got.tooBig).toEqual({ scanRows: 1_200 });
    expect(f.read).toBe(before);
  });

  it("pages through a whole table without reading columns to match", async () => {
    const f = file("types.parquet");
    const got = await queryParquet(f, parquetMetadata(bytes("types.parquet")), { ...base, partitionColumn: null, partition: "all", offset: 0, limit: 3 } as ParquetQuery);
    expect(got.matched).toBe(1_200);
    expect(got.groupsScanned).toBe(0);
    expect(got.rows).toHaveLength(3);
  });
});

describe("partition names and statistics", () => {
  it("names partitions as the pipeline does (Python's str())", () => {
    expect(partitionName(null)).toBe("None");
    expect(partitionName(true)).toBe("True");
    expect(partitionName(2024n)).toBe("2024");
    expect(partitionName("CA")).toBe("CA");
  });

  it("keeps a row group only when its statistics allow the partition", () => {
    expect(groupMayHold({ min_value: "AK", max_value: "CA", null_count: 0n }, "CA", 10)).toBe(true);
    expect(groupMayHold({ min_value: "CO", max_value: "FL", null_count: 0n }, "CA", 10)).toBe(false);
    expect(groupMayHold({ min_value: 1990n, max_value: 2000n, null_count: 0n }, "2001", 10)).toBe(false);
    expect(groupMayHold({ min_value: 1990, max_value: 2000, null_count: 0n }, "1995", 10)).toBe(true);
    expect(groupMayHold({ min_value: "AK", max_value: "WY", null_count: 0n }, "None", 10)).toBe(false);
    expect(groupMayHold({ null_count: 10n }, "CA", 10)).toBe(false);
    expect(groupMayHold({ min_value: "Éa", max_value: "Éz" }, "Éb", 10)).toBe(true); // not ASCII: never pruned
    expect(groupMayHold(undefined, "CA", 10)).toBe(true);
  });
});
