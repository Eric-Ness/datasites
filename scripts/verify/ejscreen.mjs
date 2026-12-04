// Independent check of pollutiondata/ejscreen-block-groups: reads each edition's national CSV straight out of the
// archived whole-edition ZIPs on disk (positional reads, zip64 aware, streamed inflate: the ZIPs are up to 6 GB and the
// CSVs up to 800 MB), maps EPA's columns with its own table, and compares every published row and value, both ways.
//   node --max-old-space-size=8192 scripts/verify/ejscreen.mjs --src D:/datasites-archive/ejscreen            against .data/r2
//   node --max-old-space-size=8192 scripts/verify/ejscreen.mjs --src D:/datasites-archive/ejscreen --api <base>
//   ... --negative-control   corrupts one expected value: must FAIL
import { closeSync, createReadStream, fstatSync, openSync, readFileSync, readSync } from "node:fs";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { createInflateRaw } from "node:zlib";
import { check, localDataset, parseCsv } from "./lib.mjs";

const arg = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : null);
const API = arg("--api")?.replace(/\/$/, "");
const SRC = arg("--src");
const NEGATIVE = process.argv.includes("--negative-control");
check(SRC, "--src <archive folder> is required");

const IA = "https://archive.org/download/fed-archive-epa-combined-2026";
const EDITIONS = {
  2015: [`${IA}/2015.zip`, "2015/EJSCREEN_20150505.csv.zip"],
  2016: [`${IA}/2016.zip`, "2016/EJSCREEN_V3_USPR_090216_CSV.zip"],
  2017: [`${IA}/2017.zip`, "2017/EJSCREEN_2017_USPR_Public.csv"],
  2018: [`${IA}/2018.zip`, "2018/EJSCREEN_2018_USPR_csv.zip"],
  2019: ["https://zenodo.org/api/records/14767363/files/2019.zip/content", "2019/EJSCREEN_2019_USPR.csv.zip"],
  2020: [`${IA}/2020.zip`, "2020/EJSCREEN_2020_USPR.csv.zip"],
  2021: [`${IA}/2021.zip`, "2021/EJSCREEN_2021_USPR.csv.zip"],
  2022: [`${IA}/2022.zip`, "2022/EJSCREEN_2022_with_AS_CNMI_GU_VI.csv.zip"],
  2023: [`${IA}/2023.zip`, "2023/2.22_September_UseMe/EJSCREEN_2023_BG_with_AS_CNMI_GU_VI.csv.zip"],
  2024: [`${IA}/2024.zip`, "2024/2.32_August_UseMe/EJSCREEN_2024_BG_with_AS_CNMI_GU_VI.csv.zip"],
};
// published column -> [2015 name, 2016-2022 name, 2023-2024 name]
const MAP = {
  block_group: ["FIPS", "ID", "ID"], state: ["ST", "ST_ABBREV", "ST_ABBREV"], population: ["pop", "ACSTOTPOP", "ACSTOTPOP"],
  demographic_index: ["pctile.VSI.eo", "P_VULEOPCT", "P_DEMOGIDX_2"],
  ej_pm25: ["pctile.EJ.DISPARITY.pm.eo", "P_PM25_D2", "P_D2_PM25"],
  ej_ozone: ["pctile.EJ.DISPARITY.o3.eo", "P_OZONE_D2", "P_D2_OZONE"],
  ej_diesel: ["pctile.EJ.DISPARITY.dpm.eo", "P_DSLPM_D2", "P_D2_DSLPM"],
  ej_cancer: ["pctile.EJ.DISPARITY.cancer.eo", "P_CANCR_D2", "P_D2_CANCER"],
  ej_respiratory: ["pctile.EJ.DISPARITY.resp.eo", "P_RESP_D2", "P_D2_RESP"],
  ej_toxic_air: [null, null, "P_D2_RSEI_AIR"],
  ej_traffic: ["pctile.EJ.DISPARITY.traffic.score.eo", "P_PTRAF_D2", "P_D2_PTRAF"],
  ej_lead_paint: ["pctile.EJ.DISPARITY.pctpre1960.eo", "P_LDPNT_D2", "P_D2_LDPNT"],
  ej_superfund: ["pctile.EJ.DISPARITY.proximity.npl.eo", "P_PNPL_D2", "P_D2_PNPL"],
  ej_rmp: ["pctile.EJ.DISPARITY.proximity.rmp.eo", "P_PRMP_D2", "P_D2_PRMP"],
  ej_hazardous_waste: ["pctile.EJ.DISPARITY.proximity.tsdf.eo", "P_PTSDF_D2", "P_D2_PTSDF"],
  ej_storage_tanks: [null, "P_UST_D2", "P_D2_UST"],
  ej_wastewater: ["pctile.EJ.DISPARITY.proximity.npdes.eo", "P_PWDIS_D2", "P_D2_PWDIS"],
  ej_no2: [null, null, "P_D2_NO2"],
  ej_drinking_water: [null, null, "P_D2_DWATER"],
};
const OUT = Object.keys(MAP);
const NUMERIC = OUT.filter((c) => c !== "block_group" && c !== "state");

// ---- zip structures by positional reads --------------------------------------------------------------------------
function readAt(fd, pos, len) {
  const b = Buffer.alloc(len);
  let got = 0;
  while (got < len) got += readSync(fd, b, got, len - got, pos + got);
  return b;
}
// find `name` in the ZIP that occupies [base, base + size) of the file; returns {method, start, csize}
function locate(fd, base, size, wanted) {
  const tailLen = Math.min(size, 1 << 20);
  const tail = readAt(fd, base + size - tailLen, tailLen);
  const at = tail.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  check(at >= 0, "no end of central directory");
  let cdSize = tail.readUInt32LE(at + 12), cdOff = tail.readUInt32LE(at + 16);
  if (cdOff === 0xffffffff || cdSize === 0xffffffff) {
    const loc = tail.lastIndexOf(Buffer.from([0x50, 0x4b, 0x06, 0x07]), at);
    const rec = readAt(fd, base + Number(tail.readBigUInt64LE(loc + 8)), 56);
    cdSize = Number(rec.readBigUInt64LE(40));
    cdOff = Number(rec.readBigUInt64LE(48));
  }
  const cd = readAt(fd, base + cdOff, cdSize);
  for (let p = 0; p < cd.length && cd.readUInt32LE(p) === 0x02014b50;) {
    const method = cd.readUInt16LE(p + 10), nlen = cd.readUInt16LE(p + 28), xlen = cd.readUInt16LE(p + 30), clen = cd.readUInt16LE(p + 32);
    let csize = cd.readUInt32LE(p + 20), usize = cd.readUInt32LE(p + 24), off = cd.readUInt32LE(p + 42);
    const name = cd.toString("utf8", p + 46, p + 46 + nlen);
    if (wanted(name)) {
      for (let q = p + 46 + nlen; q < p + 46 + nlen + xlen;) {
        const id = cd.readUInt16LE(q), n = cd.readUInt16LE(q + 2);
        if (id === 1) {
          let r = q + 4;
          if (usize === 0xffffffff) { usize = Number(cd.readBigUInt64LE(r)); r += 8; }
          if (csize === 0xffffffff) { csize = Number(cd.readBigUInt64LE(r)); r += 8; }
          if (off === 0xffffffff) off = Number(cd.readBigUInt64LE(r));
        }
        q += 4 + n;
      }
      const lh = readAt(fd, base + off, 30);
      check(lh.readUInt32LE(0) === 0x04034b50, `no local header for ${name}`);
      return { name, method, csize, start: base + off + 30 + lh.readUInt16LE(26) + lh.readUInt16LE(28) };
    }
    p += 46 + nlen + xlen + clen;
  }
  throw new Error(`member not found in the ZIP at ${base}`);
}

// the national CSV's lines, streamed
function csvLines(path, member) {
  const fd = openSync(path, "r");
  const outer = locate(fd, 0, fstatSync(fd).size, (n) => n === member);
  let csv = outer;
  if (member.endsWith(".zip")) {
    check(outer.method === 0, `${member} is a compressed inner ZIP (method ${outer.method}); this reader needs it stored`);
    csv = locate(fd, outer.start, outer.csize, (n) => n.toLowerCase().endsWith(".csv"));
  }
  closeSync(fd);
  check(csv.method === 8, `${csv.name}: compression method ${csv.method}`);
  const raw = createReadStream(path, { start: csv.start, end: csv.start + csv.csize - 1, highWaterMark: 1 << 22 });
  return createInterface({ input: raw.pipe(createInflateRaw()), crlfDelay: Infinity });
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

// ---- published rows (the full download CSV), keyed by block group and edition ---------------------------------------------------------------
const ds = API ? null : localDataset("pollutiondata", "ejscreen-block-groups");
const fetchText = async (path) => {
  if (ds) return ds.text(path);
  for (let i = 0; ; i++) {
    try {
      const r = await fetch(`${API}/v1/ejscreen-block-groups/${path}?site=pollutiondata`, { headers: { "user-agent": "datasites-client" } });
      check(r.ok, `${path}: ${r.status}`);
      return await r.text();
    } catch (e) {
      if (i >= 4) throw e;
      await new Promise((ok) => setTimeout(ok, 2000 * (i + 1)));
    }
  }
};
const text = await fetchText("download/ejscreen-block-groups.csv");
const lines = text.split(String.fromCharCode(10)).filter(Boolean);
check(lines[0] === OUT.slice(0, 1).concat("edition", OUT.slice(1)).join(","), `download CSV header: ${lines[0]}`);
const published = new Map();
for (const line of lines.slice(1)) {
  const cells = line.split(",", 2);
  published.set(`${cells[0]}|${cells[1]}`, line);
}
lines.length = 0;

// ---- compare ----------------------------------------------------------------------------------------------------------
const ledger = readFileSync(join(SRC, "ledger.jsonl"), "utf8").trim().split(String.fromCharCode(10)).map((l) => JSON.parse(l));
let compared = 0, planted = !NEGATIVE;
const perEdition = {};
for (const [edition, [url, member]] of Object.entries(EDITIONS)) {
  const entry = ledger.filter((r) => r.url === url).at(-1);
  check(entry, `${url} is not in ${SRC}`);
  const era = edition === "2015" ? 0 : Number(edition) <= 2022 ? 1 : 2;
  let header = null, n = 0;
  for await (const line of csvLines(join(SRC, "files", entry.sha256, entry.name), member)) {
    if (!line) continue;
    const cells = splitCsv(line);
    if (!header) { header = Object.fromEntries(cells.map((c, i) => [c.replace(/^\uFEFF/, ""), i])); continue; }
    const v = (col) => { const name = MAP[col][era]; if (name === null || !(name in header)) return null; const t = cells[header[name]].trim(); return t === "" || t === "NA" || t === "None" ? null : t; };
    const id = v("block_group"), key = `${id}|${edition}`;
    const got = published.get(key);
    check(got, `${key}: in EPA's file, not published`);
    const g = got.split(",");
    const want = Object.fromEntries(OUT.map((c) => [c, v(c)]));
    if (!planted) { want.ej_traffic = "123.5"; planted = true; }
    const pub = Object.fromEntries(OUT.map((c, i) => [c, g[i === 0 ? 0 : i + 1]]));
    check(g[1] === edition, `${key}: edition ${g[1]}`);
    for (const c of OUT) {
      const w = want[c], p = pub[c];
      const ok = w === null ? p === "" : NUMERIC.includes(c) ? p !== "" && Number(p) === Number(w) : p === w;
      check(ok, `${key}: ${c} published ${JSON.stringify(p)}, EPA ${JSON.stringify(w)}`);
    }
    published.delete(key);
    n++;
  }
  perEdition[edition] = n;
  compared += n;
}
check(published.size === 0, `${published.size} published rows are not in EPA's files, e.g. ${[...published.keys()][0]}`);
console.log(`EJSCREEN VERIFIED (${compared} block-group rows in 10 editions, every value equal to EPA's national CSVs: ${Object.entries(perEdition).map(([e, n]) => `${e} ${n}`).join(", ")})`);
