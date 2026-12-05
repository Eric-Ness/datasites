// Independent check of waterdata/water-quality-sites and water-quality-measures: for the states asked, reads every
// archived result ZIP with its own ZIP and CSV readers, recomputes each site's counts and each yearly measure summary,
// and compares every published row and value, both ways. Also checks each state's sites add up to the portal's total.
//   node --max-old-space-size=8192 scripts/verify/wqp.mjs --src D:/datasites-archive --states 10 44 [--api <base>]
//   ... --negative-control    changes one expected value: must FAIL
// Without --api it reads the local bucket (.data/r2). The measure definitions are written out here again on purpose,
// from the contract's description, not imported from the pipeline.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { check, localDataset, parseCsv, unzip } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const many = (name) => {
  const at = process.argv.indexOf(name);
  if (at < 0) return [];
  const out = [];
  for (let i = at + 1; i < process.argv.length && !process.argv[i].startsWith("--"); i++) out.push(process.argv[i]);
  return out;
};
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const STATES = many("--states");
const NEGATIVE = process.argv.includes("--negative-control");
check(SRC && STATES.length, "--src <archive folder> and --states <fips...> are required");

// measure -> CharacteristicName values (see the contract's description)
const MEASURES = JSON.parse(readFileSync(new URL("./wqp-measures.json", import.meta.url), "utf8"));
const MEASURE_OF = new Map(Object.entries(MEASURES.measures).flatMap(([m, names]) => names.map((n) => [n, m])));
const NON_DETECT = new Set(MEASURES.non_detect);
const SPELLINGS = MEASURES.unit_spellings.map(([p, to]) => [new RegExp(p), to]);
const unitOf = (text) => SPELLINGS.reduce((u, [p, to]) => u.replace(p, to), (text ?? "").trim());
const NL = String.fromCharCode(10);
const lines = (path) => readFileSync(path, "utf8").split(NL).filter(Boolean).map((l) => JSON.parse(l));

const USPS = { "10": "de", "44": "ri", "50": "vt", "11": "dc", "15": "hi", "30": "mt", "56": "wy", "02": "ak", "33": "nh", "23": "me", "66": "gu", "78": "vi", "60": "as", "69": "mp", "72": "pr" };

// a number the way the pipeline reads ResultMeasureValue: trimmed, a whole decimal or exponent number, else not a number
const NUM = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
const num = (text) => (NUM.test((text ?? "").trim()) ? Number(text.trim()) : null);
const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

function expected(fips) {
  const all = lines(join(SRC, "wqp", "ledger.jsonl")).filter((r) => r.state === fips && r.sha256);
  const byWindow = new Map(all.map((r) => [`${r.from}|${r.to}`, r]));
  const spans = [...byWindow.values()];
  const files = spans.filter((s) => !spans.some((o) => o !== s && s.from <= o.from && o.to <= s.to));
  const sites = new Map();
  const groups = new Map();
  let total = 0;
  for (const f of files) {
    const zip = unzip(readFileSync(join(SRC, "wqp", "files", f.sha256, f.name)));
    check(zip.size === 1, `${f.name}: ${zip.size} members`);
    const rows = parseCsv([...zip.values()][0].toString("utf8"));
    check(rows.length === f.rows, `${f.name}: ${rows.length} rows, ledger ${f.rows}`);
    total += rows.length;
    for (const r of rows) {
      const id = r.MonitoringLocationIdentifier;
      const date = (r.ActivityStartDate ?? "").slice(0, 10);
      let s = sites.get(id);
      if (!s) sites.set(id, (s = { results: 0, water: 0, first: null, last: null, names: new Set() }));
      s.results++;
      if (r.ActivityMediaName === "Water") s.water++;
      if (date) {
        if (!s.first || date < s.first) s.first = date;
        if (!s.last || date > s.last) s.last = date;
      }
      if (r.CharacteristicName) s.names.add(r.CharacteristicName);
      const measure = MEASURE_OF.get(r.CharacteristicName);
      if (!measure || r.ActivityMediaName !== "Water" || (r.ActivityTypeCode ?? "").startsWith("Quality Control")) continue;
      if (r.ResultStatusIdentifier === "Rejected" || !/^\d{4}-/.test(r.ActivityStartDate ?? "")) continue;
      const key = [id, measure, (r.ResultSampleFractionText ?? "").trim(), (r.MethodSpeciationName ?? "").trim(), unitOf(r["ResultMeasure/MeasureUnitCode"]), Number(date.slice(0, 4))].join("|");
      let g = groups.get(key);
      if (!g) groups.set(key, (g = { results: 0, nd: 0, values: [] }));
      g.results++;
      if (NON_DETECT.has(r.ResultDetectionConditionText)) g.nd++;
      else if (num(r.ResultMeasureValue) !== null) g.values.push(num(r.ResultMeasureValue));
    }
  }
  return { sites, groups, total };
}

const local = API ? null : { sites: localDataset("waterdata", "water-quality-sites"), measures: localDataset("waterdata", "water-quality-measures") };
async function table(dataset, part) {
  if (local) {
    const ds = local[dataset === "water-quality-sites" ? "sites" : "measures"];
    return ds.entry(`table/${part}.json`) ? ds.json(`table/${part}.json`).rows : null;
  }
  const r = await fetch(`${API}/v1/${dataset}/table/${part}.json?site=waterdata`, { headers: { "user-agent": "datasites-client" } });
  if (r.status === 404) return null;
  check(r.ok, `${dataset}/${part}: ${r.status}`);
  return (await r.json()).rows;
}
// a state's measure rows: one file per measure (us-md-nitrate); a measure the state never had has no file
async function measureRows(region) {
  const out = [];
  for (const m of Object.keys(MEASURES.measures)) out.push(...((await table("water-quality-measures", `${region}-${m.replaceAll("_", "-")}`)) ?? []));
  return out;
}

const same = (a, b) => (a === null || b === null ? a === b : Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a)));
const totals = new Map(lines(join(SRC, "wqp", "totals.jsonl")).map((t) => [t.state, t]));
let compared = 0;
for (const fips of STATES) {
  const region = `us-${USPS[fips]}`;
  check(USPS[fips], `add ${fips} to USPS`);
  const want = expected(fips);
  check(want.total === totals.get(fips).in_windows, `${fips}: read ${want.total} results, the collector counted ${totals.get(fips).in_windows}`);
  if (NEGATIVE) want.sites.values().next().value.results += 1;

  const sites = (await table("water-quality-sites", region)) ?? [];
  check(sites.length === want.sites.size, `${region}: ${sites.length} published sites, ${want.sites.size} in the archive`);
  let sum = 0;
  for (const p of sites) {
    const s = want.sites.get(p.site_id);
    check(s, `${p.site_id} is published but has no results`);
    sum += p.results;
    const ok = p.results === s.results && p.water_results === s.water && p.characteristics === s.names.size && p.first_date === s.first && p.last_date === s.last;
    check(ok, `${p.site_id}: published ${JSON.stringify(p)}, expected ${JSON.stringify({ ...s, names: s.names.size })}`);
  }
  check(sum === totals.get(fips).in_windows, `${region}: sites add to ${sum}`);

  const measures = await measureRows(region);
  check(measures.length === want.groups.size, `${region}: ${measures.length} published measure rows, ${want.groups.size} expected`);
  for (const p of measures) {
    const g = want.groups.get([p.site_id, p.measure, p.fraction, p.speciation, p.unit, p.year].join("|"));
    check(g, `${p.site_id} ${p.measure} ${p.year} is published but not expected`);
    const vals = g.values;
    const ok = p.results === g.results && p.detected === vals.length && p.non_detects === g.nd
      && same(p.min, vals.length ? Math.min(...vals) : null) && same(p.max, vals.length ? Math.max(...vals) : null)
      && same(p.median, vals.length ? median(vals) : null);
    check(ok, `${p.site_id} ${p.measure} ${p.fraction} ${p.speciation} ${p.unit} ${p.year}: published ${JSON.stringify(p)}, expected ${g.results} ${vals.length} ${g.nd}`);
  }
  compared += sites.length + measures.length;
  console.log(`${region}: ${sites.length} sites and ${measures.length} measure rows match, from ${want.total.toLocaleString()} results`);
}
console.log(`WQP OK (${STATES.length} states, ${compared} rows compared)`);
