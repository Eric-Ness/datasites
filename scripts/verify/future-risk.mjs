// Independent check of climatedata/future-risk-index: reads FEMA's master datasheet with its own XLSX reader (the
// sheet's XML, not the pipeline's library) and compares every published row and value with it, in both directions.
//   node scripts/verify/future-risk.mjs                      checks .data/r2 against the archived workbook online
//   node scripts/verify/future-risk.mjs --src <folder>       reads a datasites_core.acquire copy (ledger.jsonl + files/)
//   node scripts/verify/future-risk.mjs --api <base>         checks a deployed API instead of .data/r2
//   node scripts/verify/future-risk.mjs --negative-control   corrupts one expected value, so it must FAIL
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { check, localDataset, parseCsv, unzip } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const NEGATIVE = process.argv.includes("--negative-control");
const URL = "https://raw.githubusercontent.com/fulton-ring/nri-future-risk/main/public/NRI_Future_Risk_Master_Datasheet_12052024.xlsx";
const HAZARDS = { CFLD: "coastal-flooding", DRGT: "drought", EXHT: "extreme-heat", HRCN: "hurricane", WFIR: "wildfire" };
const MODELS = { L95: "loca-95th", L99: "loca-99th", N95: "nex-95th", N99: "nex-99th" };
const CURRENT = { EALT: "expected_annual_loss", RISKV: "risk_value", RISKS: "risk_score", RISKR: "risk_rating", EALR: "annual_loss_rating" };
const PROJECTED = { HM: "hazard_multiplier", PRISKS: "risk_score", PRISKR: "risk_rating", PALR: "annual_loss_rating", DELTAR: "change_rating" };
const NUMBERS = new Set(["expected_annual_loss", "risk_value", "risk_score", "hazard_multiplier"]);
const FIELDS = ["expected_annual_loss", "risk_value", "risk_score", "risk_rating", "annual_loss_rating", "hazard_multiplier", "change_rating"];

async function original() {
  if (SRC) {
    const row = readFileSync(join(SRC, "ledger.jsonl"), "utf8").trim().split(/\r?\n/).map((l) => JSON.parse(l)).find((r) => r.url === URL);
    check(row, `${URL} is not in ${SRC}`);
    const body = readFileSync(join(SRC, "files", row.sha256, row.name));
    check(createHash("sha256").update(body).digest("hex") === row.sha256, `${row.name}: SHA-256 differs from the ledger`);
    return body;
  }
  const res = await fetch(URL, { headers: { "user-agent": "datasites-client" }, signal: AbortSignal.timeout(120_000) });
  check(res.ok, `${URL}: ${res.status}`);
  return Buffer.from(await res.arrayBuffer());
}

const entities = (s) => s.replace(/&(lt|gt|quot|apos|amp|#x[0-9a-f]+|#\d+);/gi, (_, e) =>
  ({ lt: "<", gt: ">", quot: '"', apos: "'", amp: "&" })[e.toLowerCase()] ??
  String.fromCodePoint(e[1].toLowerCase() === "x" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10)));

// The sheet as rows of strings, by column letter
function readSheet(files) {
  const shared = [];
  const sst = files.get("xl/sharedStrings.xml")?.toString("utf8") ?? "";
  for (const si of sst.matchAll(/<si>([\s\S]*?)<\/si>/g)) shared.push(entities([...si[1].matchAll(/<t[^>]*>([\s\S]*?)<\/t>/g)].map((t) => t[1]).join("")));
  const sheets = [...files.keys()].filter((n) => /^xl\/worksheets\/sheet\d+\.xml$/.test(n));
  check(sheets.length === 1, `expected one worksheet, found ${sheets.join(", ")}`);
  const xml = files.get(sheets[0]).toString("utf8");
  const rows = [];
  for (const r of xml.matchAll(/<row[^>]*>([\s\S]*?)<\/row>/g)) {
    const row = {};
    for (const c of r[1].matchAll(/<c r="([A-Z]+)\d+"([^>]*?)(?:\/>|>([\s\S]*?)<\/c>)/g)) {
      const type = /t="(\w+)"/.exec(c[2])?.[1];
      const inner = c[3] ?? "";
      const v = /<v>([\s\S]*?)<\/v>/.exec(inner)?.[1];
      if (type === "s") row[c[1]] = shared[Number(v)];
      else if (type === "inlineStr") row[c[1]] = entities([...inner.matchAll(/<t[^>]*>([\s\S]*?)<\/t>/g)].map((t) => t[1]).join(""));
      else if (v !== undefined) row[c[1]] = entities(v);
    }
    rows.push(row);
  }
  const letters = Object.keys(rows[0]);
  return rows.slice(1).map((r) => Object.fromEntries(letters.map((l) => [rows[0][l], r[l]])));
}

const sheet = readSheet(unzip(await original()));
check(sheet.length > 3200, `only ${sheet.length} counties in the workbook`);
const want = new Map();
for (const r of sheet) {
  const county = r.STCOFIPS;
  for (const [col, raw] of Object.entries(r)) {
    const m = /^([A-Z]{4})_(?:([LN]9[59])_)?(MID|LATE)_(LOWER|HIGHER)_([A-Z]+)$/.exec(col);
    let key, field;
    if (m) {
      key = [county, HAZARDS[m[1]], m[2] ? MODELS[m[2]] : "standard", `${m[3] === "MID" ? "mid" : "late"}-century-${m[4].toLowerCase()}`];
      field = PROJECTED[m[5]];
    } else if (HAZARDS[col.slice(0, 4)]) {
      key = [county, HAZARDS[col.slice(0, 4)], "standard", "current"];
      field = CURRENT[col.slice(5)];
    } else continue;
    check(field, `unexpected column ${col}`);
    const k = key.join("|");
    if (!want.has(k)) want.set(k, { state: r.STATEABBRV, county_name: r.COUNTY });
    const text = (raw ?? "").trim();
    want.get(k)[field] = text === "" || text === "NA" ? null : NUMBERS.has(field) ? Number(text) : text;
  }
}
check(want.size === sheet.length * 37, `${want.size} rows expected from the workbook, not ${sheet.length} x 37`);
if (NEGATIVE) want.values().next().value.risk_score = 123.45;

const ds = API ? null : localDataset("climatedata", "future-risk-index");
const states = [...new Set([...want.values()].map((r) => r.state))].sort();
let compared = 0;
for (const state of states) {
  const text = ds
    ? ds.text(`table/${state}.csv`)
    : await (await fetch(`${API}/v1/future-risk-index/table/${state}.csv?site=climatedata`, { headers: { "user-agent": "datasites-client" } })).text();
  for (const g of parseCsv(text)) {
    const key = [g.county, g.hazard, g.model, g.projection].join("|");
    const w = want.get(key);
    check(w, `${key}: published, not in the workbook`);
    const same = (f) => {
      const a = g[f], b = w[f] ?? null;
      if (b === null) return a === "";
      if (NUMBERS.has(f)) return a !== "" && Math.abs(Number(a) - b) <= 1e-9 * Math.max(1, Math.abs(b));
      return a === b;
    };
    const bad = FIELDS.filter((f) => !same(f));
    check(!bad.length && g.state === w.state && g.county_name === w.county_name && g.status === "original",
      `${key}: ${bad.join(", ") || "state, name or status"} differ; published ${JSON.stringify(g)}, workbook ${JSON.stringify(w)}`);
    want.delete(key);
    compared += 1;
  }
}
check(want.size === 0, `${want.size} workbook rows not published, e.g. ${[...want.keys()][0]}`);
console.log(`FUTURE RISK VERIFIED (${compared} rows: ${compared / 37} counties x 37 hazard projections in ${states.length} states, every value equal to the workbook)`);
