// The API's co2-monthly fixtures plus an EJScreen table (pollutiondata) with a small partition (DE) and one over the
// 10 MB read-whole limit (CA), answered from a real Parquet file (test/fixtures/make_parquet.py), and a long co2
// series for the size cap. An older EJScreen version has no Parquet file. Dataset ids are real registry ids, because
// the tools look datasets up in the bundled registry.
import { readFileSync } from "node:fs";
import { keys, type Catalog, type Manifest, type VersionDoc } from "@datasites/api/types";
import { seededBucket as apiBucket } from "../../api/test/fixtures";

export { CURRENT, OLD } from "../../api/test/fixtures";
export const EJ_VERSION = "2026-12-04.52381738e5";
export const EJ_OLD = "2026-11-01.1111111111";
export const EJ_PARQUET = new Uint8Array(readFileSync(new URL("./fixtures/ejscreen.parquet", import.meta.url)));
/** The CA partition rows the Parquet file holds, as the pipeline wrote them to table/CA.json. */
export const CA_ROWS = JSON.parse(readFileSync(new URL("./fixtures/ejscreen-CA.json", import.meta.url), "utf8")) as Record<string, unknown>[];

export const DE_ROWS = [
  { block_group: "100010401001", edition: 2024, state: "DE", population: 1200, demographic_index: 41.5, ej_pm25: 60.1 },
  { block_group: "100010401002", edition: 2024, state: "DE", population: 800, demographic_index: 77.2, ej_pm25: 88.4 },
  { block_group: "100030101001", edition: 2024, state: "DE", population: null, demographic_index: null, ej_pm25: 12 },
];

/** A 2,000-month series: far more than fits in one answer. */
export const LONG_SERIES = Array.from({ length: 2000 }, (_, i) => {
  const y = 1850 + Math.floor(i / 12);
  const m = String((i % 12) + 1).padStart(2, "0");
  return { date: `${y}-${m}`, value: 280 + i / 20, uncertainty: 0.12 };
});

export function seededBucket() {
  const r2 = apiBucket();

  // Swap the co2 trend/world series for the long one.
  const longJson = JSON.stringify({ meta: { series: "trend", series_name: "Trend", location: "world", location_name: "Global", units: { value: "ppm" } }, data: LONG_SERIES });
  const longBlob = "5".repeat(64);
  r2.putText(keys.blob(longBlob), longJson);
  const co2Key = keys.version("climatedata", "co2-monthly", "2026-10-09.aaaaaaaaaa");
  const co2 = JSON.parse(new TextDecoder().decode(r2.objects.get(co2Key)!)) as VersionDoc;
  co2.files["trend/world.json"] = { blob: longBlob, bytes: longJson.length, rows: LONG_SERIES.length, type: "application/json" };
  r2.putJson(co2Key, co2);

  const de = JSON.stringify({ meta: { dataset: "ejscreen-block-groups", units: { demographic_index: "percentile", ej_pm25: "percentile" } }, rows: DE_ROWS });
  const blobs = { de: "6".repeat(64), deCsv: "7".repeat(64), ca: "8".repeat(64), parquet: "9".repeat(64) };
  r2.putText(keys.blob(blobs.de), de);
  r2.putText(keys.blob(blobs.deCsv), "block_group\n");
  r2.objects.set(keys.blob(blobs.ca), new Uint8Array(10_500_000).fill(32)); // 10.5 MB: over the query limit
  r2.objects.set(keys.blob(blobs.parquet), EJ_PARQUET);

  const manifest: Manifest = {
    site: "pollutiondata",
    dataset: "ejscreen-block-groups",
    current: EJ_VERSION,
    published_at: "2026-12-04T12:00:00Z",
    previous: [EJ_OLD],
    snapshots: {},
    quarantined: [],
    rev: 1,
  };
  r2.putJson(keys.manifest("pollutiondata", "ejscreen-block-groups"), manifest);
  const doc: VersionDoc = {
    version: EJ_VERSION,
    site: "pollutiondata",
    dataset: "ejscreen-block-groups",
    kind: "table",
    title: "EJScreen block groups",
    description: "test",
    cadence: "P1Y",
    contract_version: 1,
    transform_version: "test",
    source: { id: "ejscreen", name: "EPA EJScreen", url: "https://example.org/ejscreen", license: "LicenseRef-US-Government-Work", commercial_ok: true, attribution: "EPA" },
    coverage: { start: "2024", end: "2024" },
    series: {},
    key: ["block_group", "edition"],
    partition: "state",
    validation: { status: "pass", errors: [], warnings: [] },
    run: null,
    tree: "0".repeat(64),
    files: {
      "table/DE.json": { blob: blobs.de, bytes: de.length, rows: 3, type: "application/json" },
      "table/DE.csv": { blob: blobs.deCsv, bytes: 12, rows: 3, type: "text/csv; charset=utf-8" },
      "table/CA.json": { blob: blobs.ca, bytes: 10_500_000, rows: 25_000, type: "application/json" },
      "download/ejscreen-block-groups.parquet": { blob: blobs.parquet, bytes: EJ_PARQUET.byteLength, rows: 600, type: "application/vnd.apache.parquet" },
    },
  };
  r2.putJson(keys.version("pollutiondata", "ejscreen-block-groups", EJ_VERSION), doc);
  const old: VersionDoc = { ...doc, version: EJ_OLD, files: { ...doc.files } };
  delete old.files["download/ejscreen-block-groups.parquet"];
  r2.putJson(keys.version("pollutiondata", "ejscreen-block-groups", EJ_OLD), old);
  const catalog: Catalog = {
    site: "pollutiondata",
    datasets: [
      {
        id: "ejscreen-block-groups",
        kind: "table",
        title: "EJScreen block groups",
        description: "test",
        current: EJ_VERSION,
        published_at: manifest.published_at,
        cadence: "P1Y",
        check_every: "P7D",
        sla: "P400D",
        discontinued: false,
        source: { name: "EPA EJScreen", url: "https://example.org/ejscreen", license: "LicenseRef-US-Government-Work", commercial_ok: true },
        coverage: { start: "2024", end: "2024" },
      },
    ],
  };
  r2.putJson(keys.catalog("pollutiondata"), catalog);
  return r2;
}
