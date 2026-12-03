// Independent check of what pollutiondata published. The pipeline reads EPA's Basic Plus files; this reads EPA's other
// TRI product, the Basic Data Files (efservice), with its own code, and re-derives every national and state row and
// the report count of every row group. No pipeline code is used.
//   node scripts/verify/pollution.mjs                          checks .data/r2, years 1987, 2000, 2011 and the newest
//   node scripts/verify/pollution.mjs --years 1990,2005        other years
//   node scripts/verify/pollution.mjs --basic <dir>            reads tri_basic_<year>_US.csv found under dir instead of downloading
//   node scripts/verify/pollution.mjs --api <base>             checks a deployed API instead
//   node scripts/verify/pollution.mjs --negative-control       corrupts one expected value, so it must FAIL
import { createReadStream, existsSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { Readable } from "node:stream";
import { check, localDataset, parseCsv } from "./lib.mjs";

const opt = (name) => {
  const i = process.argv.indexOf(name);
  return i > 0 ? process.argv[i + 1] : null;
};
const NEGATIVE = process.argv.includes("--negative-control");
const API = opt("--api")?.replace(/\/$/, "") ?? null;
const BASIC = opt("--basic");
const UA = "datasites-client";
const GRAMS_PER_POUND = 453.59237;

const ds = API ? null : localDataset("pollutiondata", "toxic-releases");
async function publishedYear(year) {
  if (ds) return ds.entry(`table/${year}.csv`) ? parseCsv(ds.text(`table/${year}.csv`)) : null;
  const res = await fetch(`${API}/v1/toxic-releases/table/${year}.csv?site=pollutiondata`, { headers: { "user-agent": UA } });
  if (res.status === 404) return null;
  check(res.ok, `API answered HTTP ${res.status} for ${year}`);
  return parseCsv(await res.text());
}

async function basicStream(year) {
  if (BASIC) {
    const name = `tri_basic_${year}_US.csv`;
    const hit = readdirSync(BASIC).map((d) => join(BASIC, d, name)).find(existsSync) ?? join(BASIC, name);
    check(existsSync(hit), `${name} not found under ${BASIC}`);
    return createReadStream(hit);
  }
  const res = await fetch(`https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download/${year}_US/csv`, { headers: { "user-agent": UA } });
  check(res.ok, `Basic file ${year} answered HTTP ${res.status}`);
  return Readable.fromWeb(res.body);
}

/** Streams CSV records with quoted fields (which may hold commas, doubled quotes and line breaks). */
async function* records(stream) {
  let row = [], field = "", quoted = false, wasQuote = false;
  stream.setEncoding("utf8");
  for await (const chunk of stream) {
    for (const ch of chunk) {
      if (quoted) {
        if (wasQuote) {
          wasQuote = false;
          if (ch === '"') { field += '"'; continue; }
          quoted = false; // the quote closed the field; fall through to handle ch
        } else if (ch === '"') { wasQuote = true; continue; }
        else { field += ch; continue; }
      }
      if (ch === '"' && field === "") quoted = true;
      else if (ch === ",") { row.push(field); field = ""; }
      else if (ch === "\n") { row.push(field.replace(/\r$/, "")); yield row; row = []; field = ""; }
      else field += ch;
    }
  }
  if (field !== "" || row.length) { row.push(field); yield row; }
}

const years = (opt("--years") ?? `1987,2000,2011,${ds ? Math.max(...ds.paths().map((p) => Number(/^table\/(\d{4})\.csv$/.exec(p)?.[1] ?? 0))) : 2024}`).split(",");
// Known differences between EPA's two products, in pounds nationally, measured over all reports on 2026-12-02: the
// Basic Plus file has fewer pounds in reports with ten or more receiving streams and in 36 reports of 1987-1995. A
// published amount may be this much below the Basic file's, never above it. Other years must match.
const SHORT = {
  1987: 1700, 1988: 2698, 1989: 360, 1990: 360, 1991: 360, 1992: 38056, 1993: 38056, 1994: 99121, 1995: 1427840,
  1998: 43, 1999: 64, 2000: 2, 2001: 86, 2002: 95, 2003: 10, 2004: 5, 2005: 4, 2006: 88, 2007: 337, 2008: 3, 2011: 5, 2012: 10,
};
const MAY_BE_SHORT = new Set(["water", "underground", "on_site", "total"]);
const near = (a, b) => Math.abs(a - b) <= Math.max(1, Math.abs(b) * 1e-9);
let compared = 0;
for (const year of years) {
  const rows = await publishedYear(year);
  check(rows, `no published rows for ${year}`);
  const want = new Map(); // location|group -> totals
  let col = null;
  for await (const r of records(await basicStream(year))) {
    if (!col) {
      col = Object.fromEntries(r.map((name, i) => [name.replace(/^﻿/, "").replace(/^\d+\.\s*/, ""), i]));
      for (const name of ["ST", "TRIFD", "UNIT OF MEASURE", "PBT", "PFAS", "CARCINOGEN", "CLEAN AIR ACT CHEMICAL", "ON-SITE RELEASE TOTAL", "OFF-SITE RELEASE TOTAL", "5.4 - UNDERGROUND", "5.3 - WATER"])
        check(name in col, `Basic file ${year} has no column ${name}`);
      continue;
    }
    if (r.length < 100) continue;
    const factor = /^grams$/i.test(r[col["UNIT OF MEASURE"]]) ? 1 / GRAMS_PER_POUND : 1;
    const n = (name) => (Number(r[col[name]]) || 0) * factor;
    const groups = ["all"];
    if (r[col.CARCINOGEN] === "YES") groups.push("carcinogen");
    if (r[col["CLEAN AIR ACT CHEMICAL"]] === "YES") groups.push("hazardous-air-pollutant");
    if (r[col.PBT] === "YES") groups.push("pbt");
    if (r[col.PFAS] === "YES") groups.push("pfas");
    const inj = n("5.4 - UNDERGROUND") || n("5.4.1 - UNDERGROUND CL I") + n("5.4.2 - UNDERGROUND C II-V");
    const add = {
      reports: 1, form_a_reports: r[col["FORM TYPE"]] === "A" ? 1 : 0,
      air: n("5.1 - FUGITIVE AIR") + n("5.2 - STACK AIR"), water: n("5.3 - WATER"), underground: inj,
      on_site: n("ON-SITE RELEASE TOTAL"), off_site: n("OFF-SITE RELEASE TOTAL"),
    };
    for (const location of ["usa", `us-${r[col.ST].toLowerCase()}`]) {
      for (const group of groups) {
        const key = `${location}|${group}`;
        let t = want.get(key);
        if (!t) want.set(key, (t = { facilities: new Set(), reports: 0, form_a_reports: 0, air: 0, water: 0, underground: 0, on_site: 0, off_site: 0 }));
        t.facilities.add(r[col.TRIFD]);
        for (const [k, v] of Object.entries(add)) t[k] += v;
      }
    }
  }
  if (NEGATIVE) want.get("usa|all").air *= 1.01;
  const got = new Map(rows.filter((r) => !r.location.startsWith("us-county-")).map((r) => [`${r.location}|${r.chemicals}`, r]));
  const extra = [...got.keys()].filter((k) => !want.has(k));
  const missing = [...want.keys()].filter((k) => !got.has(k));
  check(!extra.length && !missing.length, `${year}: rows differ; only published: ${extra.slice(0, 5)}; only in EPA's Basic file: ${missing.slice(0, 5)}`);
  for (const [key, t] of want) {
    const g = got.get(key);
    const expected = { ...t, facilities: t.facilities.size, total: t.on_site + t.off_site };
    for (const [k, v] of Object.entries(expected)) {
      const short = MAY_BE_SHORT.has(k) ? (SHORT[year] ?? 0) : 0;
      const diff = v - Number(g[k]);
      check(near(Number(g[k]), v) || (diff > 0 && diff <= short + 1), `${year} ${key} ${k}: published ${g[k]}, EPA's Basic file gives ${v}`);
      compared += 1;
    }
    check(near(Number(g.air) + Number(g.water) + Number(g.underground) + Number(g.land), Number(g.on_site)), `${year} ${key}: the media don't add up to on_site`);
  }
  // Counties add up to their nation, except facilities in no known county.
  const county = rows.filter((r) => r.location.startsWith("us-county-") && r.chemicals === "all").reduce((s, r) => s + Number(r.reports), 0);
  const nation = Number(got.get("usa|all").reports);
  check(county <= nation && county >= nation * 0.998, `${year}: county reports ${county} of ${nation}`);
}
console.log(`POLLUTION OK (${years.length} years against EPA's Basic Data Files: ${compared} values in national and state rows match; county reports add up)`);
