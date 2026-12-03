// Independent check of climatedata/billion-dollar-disasters: downloads every NOAA file again, checks the archived ones
// against the MD5 in NOAA's own accession manifests, parses them with its own reader and compares every published row.
//   node scripts/verify/disasters.mjs                     checks .data/r2
//   node scripts/verify/disasters.mjs --api <base>        checks a deployed API instead
//   node scripts/verify/disasters.mjs --negative-control  corrupts one expected value, so it must FAIL
import { createHash } from "node:crypto";
import { check, localDataset, parseCsv } from "./lib.mjs";

const at = process.argv.indexOf("--api");
const API = at > 0 ? process.argv[at + 1].replace(/\/$/, "") : null;
const NEGATIVE = process.argv.includes("--negative-control");
const headers = { "user-agent": "datasites-client" };
const ROOT = "https://www.ncei.noaa.gov/data/oceans/archive/arc0153/0209268/";

async function get(url) {
  for (let attempt = 0; ; attempt++) {
    const res = await fetch(url, { headers, signal: AbortSignal.timeout(60_000) }).catch(() => null);
    if (res?.ok) return Buffer.from(await res.arrayBuffer());
    check(attempt < 4, `${url}: ${res?.status ?? "no answer"}`);
    await new Promise((r) => setTimeout(r, 5000 * (attempt + 1)));
  }
}

const ds = API ? null : localDataset("climatedata", "billion-dollar-disasters");
async function published(release) {
  if (ds) return parseCsv(ds.text(`table/${release}.csv`));
  const text = await get(`${API}/v1/billion-dollar-disasters/table/${release}.csv?site=climatedata`);
  return parseCsv(text.toString("utf8"));
}

/** Older releases quote every field; only the name (first) needs its quotes. */
const tail = (line) => line.replace(/^("[^"]*"|[^",]*),(.*)$/, (_, name, rest) => `${name},${rest.replaceAll('"', "")}`);

/** Own reader: the numbers and dates are unquoted and at the end, so a line is a name followed by them. */
function read(text) {
  const out = [];
  for (const line of text.split(/\r?\n/)) {
    const m = /^(?:"([^"]*)"|([^",]*)),([A-Za-z ]+),(\d{4})(\d\d)(\d\d),(\d{4})(\d\d)(\d\d),([\d.]+|TBD)(?:,([\d.]+|TBD))?,(\d+)$/.exec(tail(line));
    if (m) out.push({ name: m[1] ?? m[2], disaster: m[3], begin: `${m[4]}-${m[5]}-${m[6]}`, end: `${m[7]}-${m[8]}-${m[9]}`, adjusted: m[10], unadjusted: m[11], deaths: m[12] });
  }
  return out;
}
const same = (cell, text) => (text === undefined || text === "TBD" ? cell === "" : cell !== "" && Number(cell) === Number(text));

const names = [];
let total = 0;
let md5s = 0;
for (let n = 1; n <= 22; n++) {
  const release = n === 22 ? "website" : `${n}.${n}`;
  let url = "https://www.ncei.noaa.gov/access/billions/events-US-1980-2024.csv";
  let digest = null;
  if (n < 22) {
    const manifest = (await get(`${ROOT}0209268.${release}.xml`)).toString("utf8");
    const m = /<path>(data\/0-data\/[^<]*\.csv)<\/path>\s*<digest algorithm="md5">([0-9a-f]{32})/.exec(manifest);
    check(m, `release ${release}: no CSV in NOAA's manifest`);
    url = `${ROOT}${release}/${m[1]}`;
    digest = m[2];
  }
  const body = await get(url);
  if (digest) {
    check(createHash("md5").update(body).digest("hex") === digest, `${url}: MD5 is not the one in NOAA's manifest`);
    md5s += 1;
  }
  const want = read(body.toString("latin1"));
  if (NEGATIVE && n === 5) want[0].deaths = String(Number(want[0].deaths) + 1);
  const got = await published(release);
  check(want.length > 250 && got.length === want.length, `release ${release}: ${got.length} rows published, NOAA lists ${want.length}`);
  want.forEach((w, i) => {
    const g = got[i];
    const ok =
      g.name === w.name && g.disaster === w.disaster && g.begin_date === w.begin && g.end_date === w.end && Number(g.deaths) === Number(w.deaths) &&
      same(g.cost_adjusted, w.adjusted) && same(g.cost_unadjusted, w.unadjusted) && g.release === release && Number(g.event) === i + 1 && g.status === "original";
    check(ok, `release ${release} event ${i + 1}: published ${JSON.stringify(g)}, NOAA ${JSON.stringify(w)}`);
  });
  total += want.length;
  names.push(`${release}=${want.length}`);
  await new Promise((r) => setTimeout(r, 300));
}
console.log(`DISASTERS VERIFIED (${names.length} releases, ${total} rows, ${md5s} MD5s match NOAA's manifests; ${names.join(" ")})`);
