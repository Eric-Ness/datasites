// Independent check of healthdata/food-insecurity and healthdata/food-insecurity-states.
// - Recomputes every state and national rate and margin of error from the Census files with its own reader (fixed-width
//   slices, its own replicate-weight variance) and compares every published value, both ways.
// - Compares the pooled 2022-2024 rows with ERS's state table (mapdata.xlsx, published to nine digits) and the national
//   single-year rates with ERS's trends.xlsx (published to 0.1), and food-insecurity with trends.xlsx value for value.
// - December 2001-2009 come from NBER's copies of the public use files, without replicate weights: their margins of
//   error must be empty, and three-year windows must not cross from 2009 into 2010.
//   node scripts/verify/food-security.mjs --src <folder> [--src <folder>]   reads datasites_core.acquire copies
//                                                       (ledger.jsonl + files/); every --src is searched
//   node scripts/verify/food-security.mjs --src <f> --api <b>  checks a deployed API instead of .data/r2
//   node scripts/verify/food-security.mjs --src <f> --negative-control   corrupts one expected value, so it must FAIL
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { check, localDataset, parseCsv, unzip } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRCS = process.argv.flatMap((a, i) => (a === "--src" ? [process.argv[i + 1]] : []));
const SRC = SRCS.join(", ");
const NEGATIVE = process.argv.includes("--negative-control");
check(SRC, "--src <archive folder> is required: the Census files are 700 MB");
const CENSUS = "https://www2.census.gov/programs-surveys/cps/datasets";
const ERS = { trends: "https://www.ers.usda.gov/media/6990/trends.xlsx", mapdata: "https://www.ers.usda.gov/media/6988/mapdata.xlsx" };
const NBER = "https://data.nber.org/cps-food-security/dat";
const YEARS = Array.from({ length: 24 }, (_, i) => 2001 + i);
const EARLY = (y) => y < 2010; // no replicate weight files
// [household weight, HRSUPINT, HRFS12M1] as 1-based inclusive spans, from cpsdecYY.pdf attachment 7 (HHFSWGT in 2007)
const layout = (y) =>
  y <= 2002 ? [[1054, 1063], [1074, 1075], [1092, 1093]]
  : y <= 2004 ? [[1074, 1083], [1094, 1095], [1112, 1113]]
  : y <= 2006 ? [[1148, 1157], [1168, 1169], [1176, 1177]]
  : y === 2007 ? [[1166, 1175], [1196, 1197], [1202, 1203]]
  : y === 2008 ? [[1164, 1173], [1184, 1185], [1190, 1191]]
  : y === 2009 ? [[1163, 1172], [1183, 1184], [1189, 1190]]
  : y === 2010 ? [[1157, 1166], [1167, 1168], [1173, 1174]]
  : y <= 2016 ? [[1147, 1156], [1167, 1168], [1173, 1174]]
  : y <= 2020 ? [[1197, 1206], [1217, 1218], [1223, 1224]]
  : [[1195, 1204], [1215, 1216], [1221, 1222]];
const FIPS = { "01": "al", "02": "ak", "04": "az", "05": "ar", "06": "ca", "08": "co", "09": "ct", "10": "de", "11": "dc", "12": "fl", "13": "ga", "15": "hi", "16": "id", "17": "il", "18": "in", "19": "ia", "20": "ks", "21": "ky", "22": "la", "23": "me", "24": "md", "25": "ma", "26": "mi", "27": "mn", "28": "ms", "29": "mo", "30": "mt", "31": "ne", "32": "nv", "33": "nh", "34": "nj", "35": "nm", "36": "ny", "37": "nc", "38": "nd", "39": "oh", "40": "ok", "41": "or", "42": "pa", "44": "ri", "45": "sc", "46": "sd", "47": "tn", "48": "tx", "49": "ut", "50": "vt", "51": "va", "53": "wa", "54": "wv", "55": "wi", "56": "wy" };

const ledger = new Map(SRCS.flatMap((dir) =>
  readFileSync(join(dir, "ledger.jsonl"), "utf8").trim().split(/\r?\n/).map((l) => JSON.parse(l)).map((r) => [r.url, { ...r, dir }])));
function original(url) {
  const row = ledger.get(url);
  check(row, `${url} is not in ${SRC}`);
  const body = readFileSync(join(row.dir, "files", row.sha256, row.name));
  check(createHash("sha256").update(body).digest("hex") === row.sha256, `${row.name}: SHA-256 differs from the ledger`);
  return body;
}
const only = (zip) => { const f = unzip(zip); check(f.size === 1, "expected one file in the ZIP"); return f.values().next().value; };
const lines = (buf) => buf.toString("latin1").split("\n").map((l) => l.replace(/\r$/, ""));
const cut = (line, [a, b]) => line.slice(a - 1, b).trim();

// one year's households: { loc, status, w: Float64Array(161) }, or Float64Array(1) (the public weight) before 2010
function households(year) {
  const reps = new Map();
  const early = EARLY(year);
  for (const l of early ? [] : lines(only(original(`${CENSUS}/${year}/supp/dec${String(year % 100).padStart(2, "0")}hhrep.zip`)))) {
    if (l.length < 100) continue;
    const width = l.length <= 1456 ? 9 : 10;
    const w = new Float64Array(161);
    for (let i = 0; i <= 160; i++) w[i] = Number(l.slice(7 + i * width, 7 + (i + 1) * width));
    reps.set(Number(l.slice(0, 5)), w);
  }
  const [wt, sup, fs] = layout(year);
  const seen = new Set();
  const out = [];
  const pub = early ? `${NBER}/${year}/cpsdec${year}.zip` : `${CENSUS}/${year}/supp/dec${String(year % 100).padStart(2, "0")}pub.zip`;
  for (const l of lines(only(original(pub)))) {
    if (l.length < fs[1]) continue;
    const id = l.slice(0, 15) + l.slice(70, early ? 78 : 75);
    if (seen.has(id)) continue;
    seen.add(id);
    if (cut(l, sup) !== "1") continue;
    const status = cut(l, fs);
    if (status === "-9" || (year === 2007 && status === "-1")) continue; // -1: not asked in 2007's split sample
    check(["1", "2", "3"].includes(status), `${year}: HRFS12M1 ${status}`);
    const w = early ? Float64Array.of(Number(cut(l, wt))) : reps.get(Number(l.slice(814, 819)));
    check(!early || w[0] > 0, `${year}: household without weight`);
    check(w, `${year}: household without replicate weights`);
    const fips = cut(l, [93, 94]).padStart(2, "0");
    check(FIPS[fips], `${year}: state code ${fips}`);
    out.push({ loc: `us-${FIPS[fips]}`, status: Number(status), w });
  }
  check(out.length > 25000, `${year}: only ${out.length} households`);
  return out;
}

function estimate(hhs, years) {
  const groups = new Map();
  for (const h of hhs) {
    for (const loc of [h.loc, "usa"]) {
      let g = groups.get(loc);
      const k = h.w.length;
      if (!g) groups.set(loc, (g = { n: 0, t: new Float64Array(k), i: new Float64Array(k), v: new Float64Array(k) }));
      check(g.t.length === k, `${loc}: replicate and public weights mixed in one estimate`);
      g.n++;
      for (let r = 0; r < k; r++) {
        g.t[r] += h.w[r];
        if (h.status >= 2) g.i[r] += h.w[r];
        if (h.status === 3) g.v[r] += h.w[r];
      }
    }
  }
  const out = new Map();
  for (const [loc, g] of groups) {
    const rate = (x, r) => (x[r] / g.t[r]) * 100;
    const moe = (x) => { if (g.t.length === 1) return null; let s = 0; for (let r = 1; r <= 160; r++) s += (rate(x, r) - rate(x, 0)) ** 2; return 1.645 * Math.sqrt((4 / 160) * s); };
    out.set(loc, { households: Math.round(g.t[0] / 10000 / years), interviewed: g.n, food_insecure: rate(g.i, 0), food_insecure_moe: moe(g.i), very_low: rate(g.v, 0), very_low_moe: moe(g.v) });
  }
  return out;
}

// the sheet of a one-sheet workbook as rows of cell strings
function sheetRows(xlsx) {
  const files = unzip(xlsx);
  const shared = [...(files.get("xl/sharedStrings.xml")?.toString("utf8") ?? "").matchAll(/<si>([\s\S]*?)<\/si>/g)]
    .map((m) => [...m[1].matchAll(/<t[^>]*>([\s\S]*?)<\/t>/g)].map((t) => t[1]).join(""));
  const xml = files.get("xl/worksheets/sheet1.xml").toString("utf8");
  return [...xml.matchAll(/<row[^>]*>([\s\S]*?)<\/row>/g)].map((r) =>
    [...r[1].matchAll(/<c r="([A-Z]+)\d+"([^>]*?)(?:\/>|>([\s\S]*?)<\/c>)/g)].map((c) => {
      const v = /<v>([\s\S]*?)<\/v>/.exec(c[3] ?? "")?.[1];
      return /t="s"/.test(c[2]) ? shared[Number(v)] : v ?? "";
    }));
}

// expected rows
const want = new Map();
const frames = [];
for (const year of YEARS) {
  const hhs = households(year);
  for (const [loc, e] of estimate(hhs, 1)) want.set(`annual|${loc}|${year}`, { ...e, first_year: year });
  if (year === 2010) frames.length = 0; // windows stay inside 2001-2009 and 2010-2024
  frames.push(hhs);
  if (frames.length > 3) frames.shift();
  if (frames.length === 3) for (const [loc, e] of estimate(frames.flat(), 3)) want.set(`three-year|${loc}|${year}`, { ...e, first_year: year - 2 });
}
check(want.size === 24 * 52 + 20 * 52, `${want.size} expected rows, not 2288`);

// against ERS: the state table to nine digits, the national series to its rounding
const map = sheetRows(original(ERS.mapdata));
let ersRows = 0;
for (const r of map) {
  const code = (r[0] ?? "").trim();
  const loc = code === "U.S." ? "usa" : /^[A-Z]{2}$/.test(code) ? `us-${code.toLowerCase()}` : null;
  if (!loc) continue;
  const e = want.get(`three-year|${loc}|2024`);
  check(e, `${code}: no 2022-2024 estimate`);
  const pairs = [[e.food_insecure, r[3]], [e.food_insecure_moe, r[5]], [e.very_low, r[6]], [e.very_low_moe, r[8]]];
  check(pairs.every(([a, b]) => Math.abs(a - Number(b)) < 5e-9), `${code}: ERS mapdata ${r.slice(3).join(" ")}, derived ${JSON.stringify(e)}`);
  check(e.interviewed === Number(r[2]) && Math.abs(e.households - Number(r[1])) <= 500, `${code}: households ${e.households} or interviewed ${e.interviewed} differ from ERS ${r[1]} ${r[2]}`);
  ersRows++;
}
check(ersRows === 52, `${ersRows} ERS state rows matched, not 52`);
const trends = new Map(sheetRows(original(ERS.trends)).filter((r) => /^\d{4}$/.test(r[0] ?? "")).map((r) => [r[0], [Number(r[1]), Number(r[2])]]));
for (const year of YEARS) {
  const e = want.get(`annual|usa|${year}`);
  const [fi, vl] = trends.get(String(year));
  check(Math.abs(e.food_insecure - fi) <= 0.05 + 1e-3 && Math.abs(e.very_low - vl) <= 0.05 + 1e-3, `${year}: national ${e.food_insecure} ${e.very_low}, ERS ${fi} ${vl}`);
}
// ERS's printed state table for 2007-09 (ERR-108, "Household Food Security in the United States, 2009", Nov 2010):
// state:interviewed:food insecure %:very low %. The 2001-2009 pooled rows must equal it after rounding to 0.1.
const ERR108 = `
  US:123300:13.5:5.2 AK:1619:12.9:4.6 AL:1415:15.0:6.8 AR:1463:17.7:6.4 AZ:1480:14.5:5.3 CA:9186:14.1:5.1
  CO:2739:12.2:5.2 CT:2647:11.4:4.6 DC:1955:12.9:4.5 DE:1832:9.5:3.7 FL:4873:14.2:6.1 GA:2652:15.6:5.9
  HI:1743:11.4:3.9 IA:2448:11.5:5.0 ID:1381:11.6:4.5 IL:3708:12.2:4.4 IN:1992:12.3:4.8 KS:1917:14.2:4.8
  KY:1874:13.4:5.0 LA:1237:10.0:3.3 MA:1869:10.0:4.3 MD:2813:11.1:4.3 ME:2616:14.8:6.7 MI:2948:13.4:5.0
  MN:3130:10.5:4.1 MO:2153:15.0:6.4 MS:1212:17.1:6.5 MT:1399:12.4:5.0 NC:2682:14.8:5.0 ND:1775:6.7:2.6
  NE:1933:12.2:4.8 NH:2711:8.9:3.9 NJ:2350:11.5:4.0 NM:1086:14.7:4.7 NV:1882:12.8:4.9 NY:4910:12.4:4.6
  OH:3508:14.8:6.1 OK:1570:15.2:6.5 OR:1772:13.9:6.6 PA:3756:11.8:4.4 RI:2127:13.7:5.4 SC:1859:13.5:5.0
  SD:2041:11.2:4.8 TN:1704:15.1:5.3 TX:5787:17.4:6.4 UT:1247:11.8:4.9 VA:2515:9.2:3.6 VT:1889:13.6:6.2
  WA:2137:14.0:5.8 WI:2514:11.4:4.4 WV:1473:13.4:5.3 WY:1771:9.8:3.6
`.trim().split(/\s+/).map((r) => r.split(":"));
for (const [code, n, fi, vl] of ERR108) {
  const e = want.get(`three-year|${code === "US" ? "usa" : `us-${code.toLowerCase()}`}|2009`);
  check(e && e.interviewed === Number(n), `${code} 2007-09: interviewed ${e?.interviewed}, ERR-108 ${n}`);
  check(e.food_insecure.toFixed(1) === fi && e.very_low.toFixed(1) === vl, `${code} 2007-09: ${e.food_insecure} ${e.very_low}, ERR-108 ${fi} ${vl}`);
}
check(ERR108.length === 52, "ERR-108 table incomplete");
if (NEGATIVE) want.get("annual|us-wy|2015").very_low += 0.001;

async function published(dataset) {
  if (!API) return parseCsv(localDataset("healthdata", dataset).text(`download/${dataset}.csv`));
  return parseCsv(await (await fetch(`${API}/v1/${dataset}/download/${dataset}.csv?site=healthdata`, { headers: { "user-agent": "datasites-client" } })).text());
}
const FIELDS = ["households", "interviewed", "first_year", "food_insecure", "food_insecure_moe", "very_low", "very_low_moe"];
let compared = 0;
for (const g of await published("food-insecurity-states")) {
  const key = `${g.series}|${g.location}|${g.date}`;
  const w = want.get(key);
  check(w, `${key}: published, not derived here`);
  const bad = FIELDS.filter((f) =>
    w[f] === null ? g[f] !== "" : g[f] === "" || Math.abs(Number(g[f]) - w[f]) > 1e-9 * Math.max(1, Math.abs(w[f])));
  check(!bad.length, `${key}: ${bad.join(", ")} differ; published ${JSON.stringify(g)}, derived ${JSON.stringify(w)}`);
  want.delete(key);
  compared++;
}
check(want.size === 0, `${want.size} derived rows not published, e.g. ${[...want.keys()][0]}`);

const national = await published("food-insecurity");
check(national.length === trends.size, `food-insecurity has ${national.length} years, trends.xlsx ${trends.size}`);
for (const g of national) {
  const t = trends.get(g.date);
  check(t && g.location === "usa" && Number(g.food_insecure) === t[0] && Number(g.very_low) === t[1], `food-insecurity ${g.date}: ${JSON.stringify(g)} vs ERS ${t}`);
}
console.log(`FOOD SECURITY VERIFIED (${compared} state and national rows recomputed from 30 Census and 9 NBER files; 2022-2024 equals ERS's 52-row state table to 9 digits and 2007-2009 its printed ERR-108 table; ${national.length} national years equal ERS's trends.xlsx)`);
