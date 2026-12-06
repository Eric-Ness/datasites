// Row filters and ordering for query_table, shared by the partition-JSON reader and the Parquet reader so both
// answer a query the same way.

export const OPS = ["eq", "ne", "lt", "lte", "gt", "gte", "contains", "in"] as const;
export type Op = (typeof OPS)[number];
export type Value = string | number | boolean | null;
export interface Filter {
  column: string;
  op: Op;
  value: Value | Value[];
}

function same(v: unknown, want: Value): boolean {
  if (v === null || v === undefined || want === null) return (v ?? null) === want;
  if (typeof v === "number") return typeof want === "number" ? v === want : want !== "" && Number(want) === v;
  if (typeof v === "boolean") return v === (typeof want === "string" ? want.toLowerCase() === "true" : want);
  return String(v).toLowerCase() === String(want).toLowerCase();
}

function order(v: unknown, want: Value): number | null {
  if (v === null || v === undefined || want === null) return null;
  if (typeof v === "number") {
    const n = Number(want);
    return Number.isNaN(n) ? null : v - n;
  }
  const a = String(v);
  const b = String(want);
  return a < b ? -1 : a > b ? 1 : 0;
}

export function matches(v: unknown, op: Op, want: Value | Value[]): boolean {
  if (op === "in") return Array.isArray(want) && want.some((w) => same(v, w));
  if (Array.isArray(want)) return false;
  switch (op) {
    case "eq":
      return same(v, want);
    case "ne":
      return !same(v, want);
    case "contains":
      return v !== null && v !== undefined && String(v).toLowerCase().includes(String(want).toLowerCase());
    default: {
      const c = order(v, want);
      if (c === null) return false;
      return op === "lt" ? c < 0 : op === "lte" ? c <= 0 : op === "gt" ? c > 0 : c >= 0;
    }
  }
}

/** Ascending order with nulls last. */
export function compare(a: unknown, b: unknown): number {
  const an = a === null || a === undefined;
  const bn = b === null || b === undefined;
  if (an || bn) return an === bn ? 0 : an ? 1 : -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b));
}

/** The sort query_table applies: nulls stay last when descending too. Array.prototype.sort is stable. */
export function sortOrder(descending?: boolean): (a: unknown, b: unknown) => number {
  return (a, b) => {
    const c = compare(a, b);
    return descending && a != null && b != null ? -c : c;
  };
}
