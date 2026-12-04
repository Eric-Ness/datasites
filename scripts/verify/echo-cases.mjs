// Independent check of pollutiondata/echo-cases: re-reads case_downloads.zip with its own reader, rebuilds each case
// from CASE_ENFORCEMENTS and the joined files, and compares every published value both ways. Also checks that no
// defendant name from CASE_DEFENDANTS is published anywhere except inside EPA's own case title.
//   node scripts/verify/echo-cases.mjs --src <folder> [--api <base>]   the newest archived copy (or --sha256 <hash>)
//   node scripts/verify/echo-cases.mjs --live --api <base>             EPA's current file (it is rewritten weekly)
//   node scripts/verify/echo-cases.mjs --src <folder> --negative-control   corrupts one expected value: must FAIL
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { check, localDataset, parseCsv, unzip } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const LIVE = process.argv.includes("--live");
const NEGATIVE = process.argv.includes("--negative-control");
const URL = "https://echo.epa.gov/files/echodownloads/case_downloads.zip";
check(SRC || LIVE, "--src <archive folder> or --live is required");

let body, label;
if (LIVE) {
  const res = await fetch(URL, { headers: { "user-agent": "datasites-client" } });
  check(res.ok, `${URL}: ${res.status}`);
  body = Buffer.from(await res.arrayBuffer());
  label = `downloaded ${new Date().toISOString().slice(0, 10)}`;
} else {
  const rows = readFileSync(join(SRC, "ledger.jsonl"), "utf8").trim().split(String.fromCharCode(10)).map((l) => JSON.parse(l)).filter((r) => r.url === URL);
  check(rows.length, `${URL} is not in ${SRC}`);
  const e = arg("--sha256") ? rows.find((r) => r.sha256 === arg("--sha256")) : rows.sort((a, b) => a.retrieved_at.localeCompare(b.retrieved_at)).at(-1);
  body = readFileSync(join(SRC, "files", e.sha256, e.name));
  label = e.sha256.slice(0, 12);
}
const files = unzip(body);
const table = (name) => parseCsv(files.get(name).toString("utf8")).map((r) => Object.fromEntries(Object.entries(r).map(([k, v]) => [k, v?.trim() ? v.trim() : null])));
const num = (v) => (v === null || v === undefined ? null : Number(v));
const iso = (v) => { if (!v) return null; const [m, d, y] = v.split("/"); return `${y}-${m}-${d}`; };
const group = (rows, col) => {
  const m = new Map();
  for (const r of rows) if (r[col] !== null) { if (!m.has(r.ACTIVITY_ID)) m.set(r.ACTIVITY_ID, new Set()); m.get(r.ACTIVITY_ID).add(r[col]); }
  return new Map([...m].map(([k, s]) => [k, [...s].sort().join("; ")]));
};
const penalties = new Map(table("CASE_PENALTIES.csv").map((r) => [r.ACTIVITY_ID, r]));
const programs = group(table("CASE_PROGRAMS.csv"), "PROGRAM_DESC");
const statutes = group(table("CASE_LAW_SECTIONS.csv"), "STATUTE_CODE");
const facRows = table("CASE_FACILITIES.csv");
const registry = group(facRows, "REGISTRY_ID");
const states = group(facRows, "STATE_CODE");
const facCount = new Map();
for (const r of facRows) facCount.set(r.ACTIVITY_ID, (facCount.get(r.ACTIVITY_ID) ?? 0) + 1);
const settled = new Map();
for (const r of table("CASE_ENFORCEMENT_CONCLUSIONS.csv")) {
  const d = iso(r.SETTLEMENT_ENTERED_DATE);
  if (d && (!settled.has(r.ACTIVITY_ID) || d < settled.get(r.ACTIVITY_ID))) settled.set(r.ACTIVITY_ID, d);
}
const want = new Map();
for (const r of table("CASE_ENFORCEMENTS.csv")) {
  const p = penalties.get(r.ACTIVITY_ID) ?? {};
  const a = r.ACTIVITY_ID;
  want.set(r.CASE_NUMBER, {
    fiscal_year: r.FISCAL_YEAR, activity_id: num(a), case_name: r.CASE_NAME, region: r.REGION_CODE, case_type: r.ACTIVITY_TYPE_DESC,
    status: r.ACTIVITY_STATUS_DESC, status_date: iso(r.ACTIVITY_STATUS_DATE), outcome: r.ENF_OUTCOME_DESC, doj_docket: r.DOJ_DOCKET_NMBR,
    penalty_assessed: num(r.TOTAL_PENALTY_ASSESSED_AMT), cost_recovery: num(r.TOTAL_COST_RECOVERY_AMT), compliance_action_cost: num(r.TOTAL_COMP_ACTION_AMT),
    federal_penalty: num(p.FED_PENALTY), state_local_penalty: num(p.ST_LCL_PENALTY), sep_cost: num(p.TOTAL_SEP), penalty_collected: num(p.PENALTY_COLLECTED_AMT),
    first_settlement_entered: settled.get(a) ?? null, programs: programs.get(a) ?? null, statutes: statutes.get(a) ?? null,
    facility_count: facCount.get(a) ?? 0, registry_ids: registry.get(a) ?? null, facility_states: states.get(a) ?? null,
    voluntary_disclosure: r.VOLUNTARY_SELF_DISCLOSURE_FLAG === "Y", multimedia: r.MULTIMEDIA_FLAG === "Y",
  });
}
check(want.size > 120000, `only ${want.size} cases`);
// defendant names that are not also part of the case title must not appear in any published field
const defendants = new Map();
for (const r of table("CASE_DEFENDANTS.csv")) if (r.DEFENDANT_NAME && r.DEFENDANT_NAME.length > 8) defendants.set(r.CASE_NUMBER, [...(defendants.get(r.CASE_NUMBER) ?? []), r.DEFENDANT_NAME]);
if (NEGATIVE) want.values().next().value.penalty_collected = 987654321;

const ds = API ? null : localDataset("pollutiondata", "echo-cases");
const years = [...new Set([...want.values()].map((r) => r.fiscal_year))].sort();
let compared = 0, leaked = 0;
for (const year of years) {
  const text = ds ? ds.text(`table/${year}.csv`) : await (await fetch(`${API}/v1/echo-cases/table/${year}.csv?site=pollutiondata`, { headers: { "user-agent": "datasites-client" } })).text();
  for (const g of parseCsv(text)) {
    const w = want.get(g.case_number);
    check(w, `${g.case_number}: published, not in EPA's file`);
    const bad = Object.entries(w).filter(([k, x]) => {
      const a = g[k];
      if (x === null) return a !== "";
      if (typeof x === "boolean") return a !== String(x);
      if (typeof x === "number") return a === "" || Math.abs(Number(a) - x) > 1e-9 * Math.max(1, Math.abs(x));
      return a !== x;
    }).map(([k]) => k);
    check(!bad.length, `${g.case_number}: ${bad.join(", ")} differ; published ${JSON.stringify(g).slice(0, 500)}`);
    const others = Object.entries(g).filter(([k]) => k !== "case_name").map(([, v]) => v).join("|");
    for (const name of defendants.get(g.case_number) ?? []) if (name !== g.case_number && others.includes(name)) leaked++; // EPA sometimes writes the case number as the name
    want.delete(g.case_number);
    compared++;
  }
}
check(want.size === 0, `${want.size} cases not published, e.g. ${[...want.keys()][0]}`);
check(leaked === 0, `${leaked} defendant names appear outside the case title`);
console.log(`ECHO CASES VERIFIED (${compared} cases in ${years.length} fiscal years, every value equal to case_downloads.zip ${label}; no defendant names outside case titles)`);
