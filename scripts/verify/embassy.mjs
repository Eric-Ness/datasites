// Independent check of airdata/embassy-daily: reads AirNow's hourly files with its own reader, computes every daily value
// again and compares it with what is published. The comparison covers whole post-years, in both directions.
//   node scripts/verify/embassy.mjs                       published .data/r2, six finished post-years downloaded again
//   node scripts/verify/embassy.mjs --src <folder>        every file of a datasites_core.acquire copy (ledger.jsonl + files/)
//   node scripts/verify/embassy.mjs --api <base>          checks a deployed API instead
//   node scripts/verify/embassy.mjs --negative-control    corrupts one expected value, so it must FAIL
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { check, localDataset, parseCsv } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const NEGATIVE = process.argv.includes("--negative-control");
const headers = { "user-agent": "datasites-client" };
const ROOT = "https://files.airnowtech.org/airnow/EmbassyHistorical/";
const SAMPLE = [
  "Beijing/2012/Beijing_PM2.5_2012_YTD.csv", "Beijing/2013/Beijing_PM2.5_2013_YTD.csv",
  "NewDelhi/2018/NewDelhi_PM2.5_2018_YTD.csv", "Dubai/2021/Dubai_OZONE_2021_YTD.csv",
  "GuatemalaCity/2023/GuatemalaCity_PM10_2023_YTD.csv", "NDjamena/2023/NDjamena_PM2.5_2023_YTD.csv",
];
const SERIES = { "PM2.5 - Principal": "pm25", "PM10 - Principal": "pm10", O3: "ozone" };

async function get(url) {
  for (let attempt = 0; ; attempt++) {
    const res = await fetch(url, { headers, signal: AbortSignal.timeout(120_000) }).catch(() => null);
    if (res?.ok) return Buffer.from(await res.arrayBuffer());
    check(attempt < 4, `${url}: ${res?.status ?? "no answer"}`);
    await new Promise((r) => setTimeout(r, 5000 * (attempt + 1)));
  }
}

const files = new Map();
if (SRC) {
  for (const line of readFileSync(join(SRC, "ledger.jsonl"), "utf8").trim().split(/\r?\n/)) {
    const row = JSON.parse(line);
    if (!row.url.endsWith("_YTD.csv")) continue;
    const body = readFileSync(join(SRC, "files", row.sha256, row.name));
    check(createHash("sha256").update(body).digest("hex") === row.sha256, `${row.name}: SHA-256 differs from the ledger`);
    files.set(row.url.slice(ROOT.length), body);
  }
} else for (const key of SAMPLE) files.set(key, await get(ROOT + key));

/** Local day an hour-ending stamp belongs to, from the text alone. */
function dayOf(stamp) {
  const m = /^(\d{4}-\d\d-\d\d) (\d\d):00 (AM|PM)$/.exec(stamp);
  check(m, `unexpected stamp ${stamp}`);
  if (m[2] !== "12" || m[3] !== "AM") return m[1];
  const d = new Date(`${m[1]}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

const owner = new Map(); // series|post|stamp -> the first file that has it
const days = new Map(); // series/post -> day -> [sum, count, max]
const years = new Map(); // series/post -> years read
for (const key of [...files.keys()].sort()) {
  const lines = files.get(key).toString("utf8").trim().split(/\r?\n/);
  const head = lines.shift().split(",");
  const [site, par, stamp, value, qc] = ["Site", "Parameter", "Date (LT)", "Raw Conc.", "QC Name"].map((n) => head.indexOf(n));
  for (const line of lines) {
    const f = line.split(",");
    if (f[qc] !== "Valid" || Number(f[value]) === -999) continue;
    const where = `${SERIES[f[par]]}/post-${f[site].toLowerCase().replaceAll("'", "").replaceAll(" ", "-")}`;
    const at = `${where}|${f[stamp]}`;
    if (!owner.has(at)) owner.set(at, key);
    if (owner.get(at) !== key) continue;
    const day = dayOf(f[stamp]);
    if (!days.has(where)) days.set(where, new Map());
    if (!years.has(where)) years.set(where, new Set());
    years.get(where).add(Number(key.split("/")[1]));
    const d = days.get(where).get(day) ?? [0, 0, -Infinity];
    days.get(where).set(day, [d[0] + Number(f[value]), d[1] + 1, Math.max(d[2], Number(f[value]))]);
  }
}
if (NEGATIVE) [...days.values()][0].values().next().value[1] += 1;

const ds = API ? null : localDataset("airdata", "embassy-daily");
let compared = 0;
for (const [where, want] of days) {
  const text = ds ? ds.text(`${where}.csv`) : (await get(`${API}/v1/embassy-daily/${where}.csv?site=airdata`)).toString("utf8");
  // without every file, a year's last hour can come from the next year's file, so 31 December is not compared
  const inside = (day) => SRC || (years.get(where).has(Number(day.slice(0, 4))) && !day.endsWith("12-31"));
  const got = new Map(parseCsv(text).filter((r) => inside(r.date)).map((r) => [r.date, r]));
  for (const [day, [sum, count, max]] of want) {
    if (!inside(day)) continue;
    const g = got.get(day);
    check(g, `${where} ${day}: not published`);
    const mean = count >= 18 ? Math.abs(Number(g.mean) - sum / count) < 0.00501 && g.mean !== "" : g.mean === "";
    check(mean && Number(g.hours) === count && Number(g.max_hour) === max && g.status === "derived", `${where} ${day}: published ${JSON.stringify(g)}, computed ${sum / count} from ${count} hours, max ${max}`);
    got.delete(day);
    compared += 1;
  }
  check(got.size === 0, `${where}: ${got.size} published days the files do not have, e.g. ${[...got.keys()][0]}`);
}
if (SRC && ds) {
  const published = ds.paths().filter((p) => p.endsWith(".csv") && !p.startsWith("download/")).map((p) => p.slice(0, -4));
  check(published.length === days.size, `${published.length} published series, ${days.size} in the files`);
}
check(compared > 1500, `only ${compared} days compared`);
console.log(`EMBASSY VERIFIED (${files.size} files, ${days.size} series, ${compared} days)`);
