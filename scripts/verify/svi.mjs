// Independent check of healthdata/svi-county and healthdata/svi-tract: reads all 15 CDC files again with its own parser
// and compares every published row and value with them, in both directions.
//   node scripts/verify/svi.mjs                       checks .data/r2 against svi.cdc.gov
//   node scripts/verify/svi.mjs --src <folder>        reads a datasites_core.acquire copy (ledger.jsonl + files/) instead
//   node scripts/verify/svi.mjs --api <base>          checks a deployed API instead of .data/r2
//   node scripts/verify/svi.mjs --negative-control    corrupts one expected value, so it must FAIL
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { check, localDataset, parseCsv } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const NEGATIVE = process.argv.includes("--negative-control");
const BASE = "https://svi.cdc.gov/Documents/Data";
const YEARS = [2000, 2010, 2014, 2016, 2018, 2020, 2022];
const RANKS = (y) =>
  y === 2000 ? ["USTP", "USG1TP", "USG2TP", "USG3TP", "USG4TP"]
  : y === 2010 ? ["R_PL_THEMES", "R_PL_THEME1", "R_PL_THEME2", "R_PL_THEME3", "R_PL_THEME4"]
  : ["RPL_THEMES", "RPL_THEME1", "RPL_THEME2", "RPL_THEME3", "RPL_THEME4"];
const THEMES = ["overall", "socioeconomic", "household", "minority", "housing_transportation"];
const ledger = SRC ? readFileSync(join(SRC, "ledger.jsonl"), "utf8").trim().split(/\r?\n/).map((l) => JSON.parse(l)) : [];
const headers = { "user-agent": "datasites-client" };

async function original(url) {
  if (SRC) {
    const row = ledger.find((r) => r.url === url);
    check(row, `${url} is not in ${SRC}`);
    const body = readFileSync(join(SRC, "files", row.sha256, row.name));
    check(createHash("sha256").update(body).digest("hex") === row.sha256, `${row.name}: SHA-256 differs from the ledger`);
    return body.toString("utf8");
  }
  for (let attempt = 0; ; attempt++) {
    const res = await fetch(url, { headers, signal: AbortSignal.timeout(300_000) }).catch(() => null);
    if (res?.ok) return await res.text();
    check(attempt < 3, `${url}: ${res?.status ?? "no answer"}`);
    await new Promise((r) => setTimeout(r, 5000 * (attempt + 1)));
  }
}
const rows = async (url) => parseCsv((await original(url)).replace(/^\uFEFF/, "")).filter((r) => r.STATE_FIPS !== "ST");
const num = (t) => (t === undefined || ["-999", "-999.0", ""].includes(t.trim()) ? null : Number(t));
const pop = (y, r) => Math.round(Number(y === 2000 ? r.Totpop2000 : r.E_TOTPOP));
const values = (y, r) => Object.fromEntries(RANKS(y).map((c, i) => [THEMES[i], num(r[c])]));
const same = (a, b) => (b === null ? a === "" : a !== "" && Math.abs(Number(a) - b) < 1e-9);

async function published(dataset) {
  if (!API) return parseCsv(localDataset("healthdata", dataset).text(`download/${dataset}.csv`));
  return parseCsv(await (await fetch(`${API}/v1/${dataset}/download/${dataset}.csv?site=healthdata`, { headers })).text());
}

const counties = new Map();
const tracts = new Map();
for (const y of YEARS) {
  for (const r of await rows(`${BASE}/${y}/csv/states_counties/SVI_${y}_US_county.csv`)) {
    counties.set(`us-county-${(y === 2000 ? r.STCOFIPS : r.FIPS).trim().padStart(5, "0")}|${y}`, { population: pop(y, r), ...values(y, r) });
  }
  for (const r of await rows(`${BASE}/${y}/csv/states/SVI_${y}_US.csv`)) {
    tracts.set(`${y}|${r.FIPS.trim().padStart(11, "0")}`, { state: (r.STATE_ABBR ?? r.ST_ABBR).trim(), within: "United States", population: pop(y, r), ...values(y, r) });
  }
}
for (const r of await rows(`${BASE}/2022/csv/states/PuertoRico.csv`)) {
  tracts.set(`2022|${r.FIPS.trim().padStart(11, "0")}`, { state: r.ST_ABBR.trim(), within: "Puerto Rico", population: pop(2022, r), ...values(2022, r) });
}
if (NEGATIVE) tracts.values().next().value.overall += 0.01;

let n = 0;
for (const g of await published("svi-county")) {
  const key = `${g.location}|${g.date}`;
  const w = counties.get(key);
  check(w && g.series === "svi", `county ${key}: published, not in CDC's files`);
  check(THEMES.every((t) => same(g[t], w[t])) && Number(g.population) === w.population, `county ${key}: published ${JSON.stringify(g)}, CDC ${JSON.stringify(w)}`);
  counties.delete(key);
  n += 1;
}
check(counties.size === 0, `${counties.size} CDC counties not published, e.g. ${[...counties.keys()][0]}`);
let m = 0;
for (const g of await published("svi-tract")) {
  const key = `${g.edition}|${g.tract}`;
  const w = tracts.get(key);
  check(w, `tract ${key}: published, not in CDC's files`);
  const ok = THEMES.every((t) => same(g[t], w[t])) && Number(g.population) === w.population && g.state === w.state && g.ranked_within === w.within && g.status === "original";
  check(ok, `tract ${key}: published ${JSON.stringify(g)}, CDC ${JSON.stringify(w)}`);
  tracts.delete(key);
  m += 1;
}
check(tracts.size === 0, `${tracts.size} CDC tracts not published, e.g. ${[...tracts.keys()][0]}`);
check(n > 21900 && m > 525000, `only ${n} county and ${m} tract rows compared`);
console.log(`SVI VERIFIED (${n} county rows and ${m} tract rows, every value equal to CDC's 15 files)`);
