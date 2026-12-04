// Independent check of pollutiondata/environmental-justice-index: downloads both CDC files again (or reads an archived
// copy), parses them with its own reader and compares every published row and value, in both directions.
//   node scripts/verify/eji.mjs                       checks .data/r2 against eji.cdc.gov
//   node scripts/verify/eji.mjs --src <folder>        reads a datasites_core.acquire copy (ledger.jsonl + files/) instead
//   node scripts/verify/eji.mjs --api <base>          checks a deployed API instead of .data/r2
//   node scripts/verify/eji.mjs --negative-control    corrupts one expected value, so it must FAIL
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { check, localDataset, parseCsv, unzip } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const NEGATIVE = process.argv.includes("--negative-control");
const URLS = {
  2022: "https://eji.cdc.gov/Documents/Data/2022/2022_CSV/EJI_2022_United_States_CSV.zip",
  2024: "https://eji.cdc.gov/Documents/Data/2024/2024_CSV/EJI_2024_United_States_CSV.zip",
};
const FIELDS = {
  eji: "RPL_EJI", social_environmental: "RPL_SER", environmental_burden: "RPL_EBM", social_vulnerability: "RPL_SVM",
  health_vulnerability: "RPL_HVM", eji_with_climate: "RPL_EJI_CBM", climate_burden: "RPL_CBM", air_pollution: "RPL_EBM_DOM1",
  hazardous_sites: "RPL_EBM_DOM2", built_environment: "RPL_EBM_DOM3", transportation: "RPL_EBM_DOM4", water_pollution: "RPL_EBM_DOM5",
  minority_status: "RPL_SVM_DOM1", socioeconomic_status: "RPL_SVM_DOM2", household_characteristics: "RPL_SVM_DOM3",
  housing_type: "RPL_SVM_DOM4", population: "E_TOTPOP", health_flags: "F_HVM",
};

async function original(url) {
  if (SRC) {
    const row = readFileSync(join(SRC, "ledger.jsonl"), "utf8").trim().split(/\r?\n/).map((l) => JSON.parse(l)).find((r) => r.url === url);
    check(row, `${url} is not in ${SRC}`);
    const body = readFileSync(join(SRC, "files", row.sha256, row.name));
    check(createHash("sha256").update(body).digest("hex") === row.sha256, `${row.name}: SHA-256 differs from the ledger`);
    return body;
  }
  for (let attempt = 0; ; attempt++) {
    const res = await fetch(url, { headers: { "user-agent": "datasites-client" }, signal: AbortSignal.timeout(300_000) }).catch(() => null);
    if (res?.ok) return Buffer.from(await res.arrayBuffer());
    check(attempt < 3, `${url}: ${res?.status ?? "no answer"}`);
    await new Promise((r) => setTimeout(r, 5000 * (attempt + 1)));
  }
}

const value = (text) => (text === undefined || text.trim() === "" || text.trim() === "-999" ? null : Number(text));
const want = new Map();
for (const [edition, url] of Object.entries(URLS)) {
  const files = unzip(await original(url));
  const name = [...files.keys()].find((n) => n.endsWith(`EJI_${edition}_United_States.csv`));
  check(name, `${url}: no national CSV`);
  const rows = parseCsv(files.get(name).toString("utf8").replace(/^\uFEFF/, ""));
  const abbr = new Map();
  for (const r of rows) if ((r.StateAbbr ?? r.STATEABBR)?.trim()) abbr.set(r.STATEFP.padStart(2, "0"), (r.StateAbbr ?? r.STATEABBR).trim());
  for (const r of rows) {
    const tract = edition === "2022" ? r.AFFGEOID.slice(-11) : r.GEOID;
    const row = { state: abbr.get(r.STATEFP.padStart(2, "0")), tract_2020: edition === "2024" ? r.GEOID_2020 : null };
    for (const [k, f] of Object.entries(FIELDS)) row[k] = value(r[f]);
    want.set(`${edition}|${tract}`, row);
  }
}
if (NEGATIVE) want.values().next().value.eji += 0.01;

const ds = API ? null : localDataset("pollutiondata", "environmental-justice-index");
const states = [...new Set([...want.values()].map((r) => r.state))].sort();
let compared = 0;
for (const state of states) {
  const text = ds ? ds.text(`table/${state}.csv`) : await (await fetch(`${API}/v1/environmental-justice-index/table/${state}.csv?site=pollutiondata`, { headers: { "user-agent": "datasites-client" } })).text();
  for (const g of parseCsv(text)) {
    const key = `${g.edition}|${g.tract}`;
    const w = want.get(key);
    check(w, `${key}: published, not in CDC's file`);
    const same = (a, b) => (b === null ? a === "" : a !== "" && Math.abs(Number(a) - b) < 1e-9);
    const bad = Object.keys(FIELDS).filter((k) => !same(g[k], w[k]));
    check(!bad.length && g.state === w.state && (g.tract_2020 || null) === w.tract_2020 && g.status === "original", `${key}: ${bad.join(", ") || "state or tract_2020"} differ; published ${JSON.stringify(g)}`);
    want.delete(key);
    compared += 1;
  }
}
check(want.size === 0, `${want.size} CDC tracts not published, e.g. ${[...want.keys()][0]}`);
check(compared > 155000, `only ${compared} tracts compared`);
console.log(`EJI VERIFIED (${compared} tracts in ${states.length} states, every value equal to CDC's files)`);
