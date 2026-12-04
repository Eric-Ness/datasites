// Independent check of pollutiondata/echo-facilities: streams ECHO_EXPORTER.csv out of the archived echo_exporter.zip
// with its own reader, applies the documented filter, and compares every published row and value, both ways.
//   node scripts/verify/echo-facilities.mjs --src <folder>                 against .data/r2
//   node scripts/verify/echo-facilities.mjs --src <folder> --api <base>    against a deployed API
//   node scripts/verify/echo-facilities.mjs --live --api <base>            downloads EPA's current file first (EPA
//                                                                          rewrites it weekly, so a published version
//                                                                          matches the file of its own week)
//   node scripts/verify/echo-facilities.mjs --src <folder> --negative-control   corrupts one expected value: must FAIL
// The ledger may hold several snapshots of the weekly file; --sha256 <hash> picks one (default: the newest).
import { createReadStream, createWriteStream, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { join } from "node:path";
import { createInflateRaw } from "node:zlib";
import { createInterface } from "node:readline";
import { check, localDataset, parseCsv } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const NEGATIVE = process.argv.includes("--negative-control");
const LIVE = process.argv.includes("--live");
check(SRC || LIVE, "--src <archive folder> or --live is required");
const URL = "https://echo.epa.gov/files/echodownloads/echo_exporter.zip";
let path, label;
if (LIVE) {
  path = join(tmpdir(), `echo_exporter-${process.pid}.zip`);
  const res = await fetch(URL, { headers: { "user-agent": "datasites-client" } });
  check(res.ok, `${URL}: ${res.status}`);
  await pipeline(Readable.fromWeb(res.body), createWriteStream(path));
  label = `downloaded ${new Date().toISOString().slice(0, 10)}`;
} else {
  const rows = readFileSync(join(SRC, "ledger.jsonl"), "utf8").trim().split(String.fromCharCode(10)).map((l) => JSON.parse(l)).filter((r) => r.url === URL);
  check(rows.length, `${URL} is not in ${SRC}`);
  const entry = arg("--sha256") ? rows.find((r) => r.sha256 === arg("--sha256")) : rows.sort((a, b) => a.retrieved_at.localeCompare(b.retrieved_at)).at(-1);
  path = join(SRC, "files", entry.sha256, entry.name);
  label = entry.sha256.slice(0, 12);
}

// the one member's compressed bytes: local header -> data offset (sizes from the central directory, zip64 aware)
function member(file) {
  const fd = readFileSync(file);
  let eocd = fd.length - 22;
  while (fd.readUInt32LE(eocd) !== 0x06054b50) eocd--;
  let cd = fd.readUInt32LE(eocd + 16);
  if (cd === 0xffffffff) cd = Number(fd.readBigUInt64LE(fd.readUInt32LE(eocd - 20 + 8) + 48));
  check(fd.readUInt32LE(cd) === 0x02014b50, "bad central directory");
  let size = fd.readUInt32LE(cd + 20), local = fd.readUInt32LE(cd + 42);
  const nameLen = fd.readUInt16LE(cd + 28), extraLen = fd.readUInt16LE(cd + 30);
  let e = cd + 46 + nameLen;
  const end = e + extraLen;
  while (e < end) {
    const id = fd.readUInt16LE(e), len = fd.readUInt16LE(e + 2);
    if (id === 1) {
      let q = e + 4;
      if (fd.readUInt32LE(cd + 24) === 0xffffffff) q += 8; // uncompressed size
      if (size === 0xffffffff) { size = Number(fd.readBigUInt64LE(q)); q += 8; }
      if (local === 0xffffffff) local = Number(fd.readBigUInt64LE(q));
    }
    e += 4 + len;
  }
  const start = local + 30 + fd.readUInt16LE(local + 26) + fd.readUInt16LE(local + 28);
  return { start, size };
}

function splitCsv(line) {
  const out = [];
  let field = "", quoted = false;
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (quoted) {
      if (c === '"' && line[i + 1] === '"') { field += '"'; i++; } else if (c === '"') quoted = false; else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") { out.push(field); field = ""; } else field += c;
  }
  out.push(field);
  return out;
}

const NUM = (s) => (s === undefined || s.trim() === "" ? null : Number(s));
const TXT = (s) => (s === undefined || s.trim() === "" ? null : s.trim());
const DATE = (s) => { const t = TXT(s); if (!t) return null; const [m, d, y] = t.split("/"); return `${y}-${m}-${d}`; };
const MAP = {
  name: "FAC_NAME", street: "FAC_STREET", city: "FAC_CITY", zip: "FAC_ZIP", county_name: "FAC_COUNTY", county_fips: "FAC_FIPS_CODE",
  epa_region: "FAC_EPA_REGION", compliance_status: "FAC_COMPLIANCE_STATUS", compliance_history_3yr: "FAC_3YR_COMPLIANCE_HISTORY",
  air_compliance_status: "CAA_COMPLIANCE_STATUS", water_compliance_status: "CWA_COMPLIANCE_STATUS",
  hazardous_waste_compliance_status: "RCRA_COMPLIANCE_STATUS", drinking_water_compliance_status: "SDWA_COMPLIANCE_STATUS",
  naics_codes: "FAC_NAICS_CODES", sic_codes: "FAC_SIC_CODES", air_ids: "AIR_IDS", npdes_ids: "NPDES_IDS", rcra_ids: "RCRA_IDS",
  sdwa_ids: "SDWA_IDS", tri_ids: "TRI_IDS", ghg_ids: "GHG_IDS", case_ids: "FEC_CASE_IDS",
};
const BOOL = { federal: "FAC_FEDERAL_FLG", indian_country: "FAC_INDIAN_CNTRY_FLG", major: "FAC_MAJOR_FLAG", active: "FAC_ACTIVE_FLAG",
  air: "AIR_FLAG", water: "NPDES_FLAG", drinking_water: "SDWIS_FLAG", hazardous_waste: "RCRA_FLAG", toxics_release: "TRI_FLAG", greenhouse_gas: "GHG_FLAG" };
const NUMS = { inspections: "FAC_INSPECTION_COUNT", informal_actions: "FAC_INFORMAL_COUNT", formal_actions: "FAC_FORMAL_ACTION_COUNT",
  penalties: "FAC_PENALTY_COUNT", quarters_in_noncompliance: "FAC_QTRS_WITH_NC", programs_with_significant_noncompliance: "FAC_PROGRAMS_WITH_SNC",
  federal_cases: "FEC_NUMBER_OF_CASES", latitude: "FAC_LAT", longitude: "FAC_LONG", total_penalties: "FAC_TOTAL_PENALTIES",
  last_penalty: "FAC_LAST_PENALTY_AMT", federal_case_penalties: "FEC_TOTAL_PENALTIES", tri_releases_transfers: "TRI_RELEASES_TRANSFERS", ghg_co2e: "GHG_CO2_RELEASES" };
const DATES = { last_inspection: "FAC_DATE_LAST_INSPECTION", last_informal_action: "FAC_DATE_LAST_INFORMAL_ACTION", last_formal_action: "FAC_DATE_LAST_FORMAL_ACTION",
  last_penalty_date: "FAC_DATE_LAST_PENALTY", last_federal_case: "FEC_LAST_CASE_DATE" };

const { start, size } = member(path);
const stream = createReadStream(path, { start, end: start + size - 1 }).pipe(createInflateRaw());
const lines = createInterface({ input: stream, crlfDelay: Infinity });
const want = new Map();
let header = null, pending = "", total = 0;
for await (const piece of lines) {
  const line = pending ? `${pending}\n${piece}` : piece;
  if ((line.match(/"/g)?.length ?? 0) % 2) { pending = line; continue; } // a quoted newline: keep reading
  pending = "";
  const cells = splitCsv(line);
  if (!header) { header = Object.fromEntries(cells.map((c, i) => [c, i])); continue; }
  total++;
  const v = (col) => cells[header[col]];
  const nz = (col) => (NUM(v(col)) ?? 0) !== 0;
  const kept = ["FAC_INSPECTION_COUNT", "FAC_INFORMAL_COUNT", "FAC_FORMAL_ACTION_COUNT", "FAC_PENALTY_COUNT", "FAC_TOTAL_PENALTIES", "FEC_NUMBER_OF_CASES", "FAC_QTRS_WITH_NC"].some(nz)
    || ["Violation Identified", "Significant Violation", "Violation"].includes(v("FAC_COMPLIANCE_STATUS"));
  if (!kept) continue;
  const id = TXT(v("REGISTRY_ID")) ?? ["AIR_IDS", "NPDES_IDS", "RCRA_IDS", "SDWA_IDS", "TRI_IDS", "GHG_IDS"].map((c) => TXT(v(c))).find(Boolean);
  check(id && !want.has(id), `facility id missing or repeated: ${id}`);
  const row = { registry_id: TXT(v("REGISTRY_ID")), state: TXT(v("FAC_STATE")) ?? "none" };
  for (const [k, c] of Object.entries(MAP)) row[k] = TXT(v(c));
  for (const [k, c] of Object.entries(BOOL)) row[k] = TXT(v(c)) === "Y";
  for (const [k, c] of Object.entries(NUMS)) row[k] = NUM(v(c));
  for (const [k, c] of Object.entries(DATES)) row[k] = DATE(v(c));
  want.set(id, row);
}
check(total > 3_000_000 && want.size > 250_000, `read ${total} facilities, kept ${want.size}`);
if (NEGATIVE) want.values().next().value.total_penalties = 123456789;

const ds = API ? null : localDataset("pollutiondata", "echo-facilities");
const states = [...new Set([...want.values()].map((r) => r.state))].sort();
let compared = 0;
for (const state of states) {
  const text = ds ? ds.text(`table/${state}.csv`) : await (await fetch(`${API}/v1/echo-facilities/table/${state}.csv?site=pollutiondata`, { headers: { "user-agent": "datasites-client" } })).text();
  for (const g of parseCsv(text)) {
    const w = want.get(g.facility_id);
    check(w, `${g.facility_id}: published, not kept from EPA's file`);
    const bad = [];
    for (const [k, x] of Object.entries(w)) {
      const a = g[k];
      const ok = x === null ? a === "" : typeof x === "boolean" ? a === String(x) : typeof x === "number" ? a !== "" && Math.abs(Number(a) - x) <= 1e-9 * Math.max(1, Math.abs(x)) : a === x;
      if (!ok) bad.push(k);
    }
    check(!bad.length, `${g.facility_id}: ${bad.join(", ")} differ; published ${JSON.stringify(g).slice(0, 600)}`);
    want.delete(g.facility_id);
    compared++;
  }
}
check(want.size === 0, `${want.size} kept facilities not published, e.g. ${[...want.keys()][0]}`);
console.log(`ECHO FACILITIES VERIFIED (${compared} of ${total} facilities in ${states.length} state codes, every value equal to ECHO_EXPORTER.csv ${label})`);
if (LIVE) rmSync(path);
