// Checks docs/research/at-risk/inventory.json and the acquisition reports in docs/research/05-at-risk-datasets.md:
// all ten datasets are there, every report has every section, and every claim is labelled verified or unconfirmed.
//   node scripts/verify/at-risk.mjs [--live | --negative-control]
// --live asks every recorded source again (headers only) and compares the status, and the size where one is recorded.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { ROOT, check, fail } from "./lib.mjs";

const IDS = ["ejscreen", "eji", "tri", "echo", "svi", "billion-dollar-disasters", "food-security", "embassy-air", "wqp", "future-risk-index"];
const SECTIONS = ["Sources", "Availability", "Coverage and gaps", "Acquisition and storage", "Quality and verification", "License", "Integration and open issues"];

function problems(doc, report) {
  const out = [];
  const ids = doc.datasets.map((d) => d.id);
  if (JSON.stringify(ids) !== JSON.stringify(IDS)) out.push(`datasets are ${ids.join(", ")}`);
  for (const d of doc.datasets) {
    for (const k of ["title", "publisher", "state", "site", "size_basis"]) if (!d[k]) out.push(`${d.id}: no ${k}`);
    if (!(d.estimated_bytes > 0)) out.push(`${d.id}: no size estimate`);
    if (!d.sources?.length) out.push(`${d.id}: no sources`);
    for (const s of d.sources ?? []) if (!/^https:\/\//.test(s.url) || !s.role || !s.status) out.push(`${d.id}: bad source ${s.url}`);
    if (!d.claims?.some((c) => c.label === "verified")) out.push(`${d.id}: no verified claim`);
    for (const c of d.claims ?? []) if (!["verified", "unconfirmed"].includes(c.label) || !c.basis) out.push(`${d.id}: unlabelled claim "${c.text}"`);
    if (d.files) {
      const total = d.files.reduce((n, f) => n + f.bytes, 0);
      if (total !== d.estimated_bytes) out.push(`${d.id}: files add to ${total}, not ${d.estimated_bytes}`);
    }
    const a = d.acquired;
    if (a?.complete) {
      if (!(a.files > 0 && a.bytes > 0 && a.verified)) out.push(`${d.id}: incomplete acquisition record`);
      else if (!report.includes(`| ${a.files.toLocaleString("en-US")} | ${a.bytes.toLocaleString("en-US")} |`)) out.push(`${d.id}: the report's held table does not match`);
    } else if (!a?.reason) out.push(`${d.id}: not acquired and no reason`);
    for (const p of d.published ?? []) {
      if (!/^[a-z]+\/[a-z0-9-]+$/.test(p.dataset) || !/^\d{4}-\d{2}-\d{2}\.[0-9a-f]{10}$/.test(p.version) || !["original", "revised", "derived", "reconstructed"].includes(p.label) || !p.verifier) out.push(`${d.id}: bad published record ${p.dataset}`);
      else if (!report.includes(`| \`${p.dataset}\` | ${p.version} | ${p.rows} | ${p.label} |`)) out.push(`${d.id}: the report's published table does not match ${p.dataset}`);
    }
    const start = report.indexOf(`<a id="${d.id}"></a>`);
    const section = start < 0 ? "" : report.slice(start, report.indexOf('<a id="', start + 1) < 0 ? undefined : report.indexOf('<a id="', start + 1));
    if (!section) out.push(`${d.id}: no report`);
    for (const s of SECTIONS) if (!section.includes(`- **${s}:**`)) out.push(`${d.id}: report lacks "${s}"`);
  }
  return out;
}

const doc = JSON.parse(readFileSync(join(ROOT, "docs/research/at-risk/inventory.json"), "utf8"));
const report = readFileSync(join(ROOT, "docs/research/05-at-risk-datasets.md"), "utf8");
const found = problems(doc, report);
check(found.length === 0, found.join("; "));

if (process.argv.includes("--negative-control")) {
  const bad = structuredClone(doc);
  bad.datasets[2].claims[0].label = "probably";
  bad.datasets[3].files[0].bytes += 1;
  bad.datasets[0].acquired.files += 1;
  bad.datasets[8].acquired = { complete: false }; // incomplete, with no reason given
  bad.datasets[1].published[0].version = "2026-12-04.0000000000";
  const caught = problems(bad, report.replaceAll("- **License:**", "- **Terms:**"));
  for (const want of ["tri: unlabelled claim", "echo: files add to", "ejscreen: the report's held table", "wqp: not acquired and no reason", "wqp: report lacks \"License\"", "eji: the report's published table"]) {
    check(caught.some((p) => p.startsWith(want)), `the check missed a planted fault: ${want}`);
  }
  console.log(`AT-RISK NEGATIVE CONTROL OK (${caught.length} planted problems caught)`);
} else if (process.argv.includes("--live")) {
  const headers = { "user-agent": doc.user_agent, "accept-encoding": "identity" };
  const bad = [];
  let n = 0;
  // Listed files are checked too, but a size that changed is only a problem for sources that claim to be fixed.
  const jobs = doc.datasets.flatMap((d) => [...d.sources.map((s) => ({ ...s, fixed: true })), ...(d.files ?? []).map((f) => ({ ...f, fixed: d.id === "tri" }))]);
  for (const j of jobs) {
    const res = await fetch(j.url, { method: "HEAD", headers, signal: AbortSignal.timeout(60_000) }).catch((e) => ({ status: `error ${e.name}`, headers: new Headers() }));
    n += 1;
    if (res.status !== j.status) bad.push(`${j.url}: ${res.status}, recorded ${j.status}`);
    const size = Number(res.headers.get("content-length"));
    if (j.fixed && j.bytes && size && size !== j.bytes) bad.push(`${j.url}: ${size} bytes, recorded ${j.bytes}`);
    await new Promise((r) => setTimeout(r, 250));
  }
  if (bad.length) fail(bad.join("\n"));
  console.log(`AT-RISK LIVE OK (${n} URLs answer as recorded)`);
} else {
  const claims = doc.datasets.flatMap((d) => d.claims);
  const total = doc.datasets.reduce((s, d) => s + d.estimated_bytes, 0);
  console.log(
    `AT-RISK INVENTORY OK (${doc.datasets.length} datasets, ${claims.filter((c) => c.label === "verified").length} verified and ${claims.filter((c) => c.label === "unconfirmed").length} unconfirmed claims, ${(total / 1e9).toFixed(1)} GB)`,
  );
}
