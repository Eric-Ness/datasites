// Live check of the MCP server (apps/mcp) against the API it is built on. Every fact the MCP answers is re-derived
// here from the API directly, with separate code, so a bug in the tools can't confirm itself.
//
//   node scripts/verify/mcp.mjs <mcp-url> [--production] [--negative-control]
//
// <mcp-url> is the /mcp endpoint, for example https://mcp.visualizedata.dev/mcp or the staging workers.dev URL.
// Without --production the API is the staging API (?site=<id>); with it, api.<domain>.
// --negative-control corrupts this script's own copy of one expected value and passes only if the check then fails.
// Prints "MCP VERIFIED ..." only when every assertion passes.

const [url, ...flags] = process.argv.slice(2);
if (!url) {
  console.error("usage: node scripts/verify/mcp.mjs <mcp-url> [--production] [--negative-control]");
  process.exit(2);
}
const production = flags.includes("--production");
const negative = flags.includes("--negative-control");
const UA = { "user-agent": "datasites-client" };
// Staging: the staging API on the same workers.dev account as the MCP Worker.
const stagingApi = production ? null : `https://${new URL(url).hostname.replace(/^datasites-mcp-staging\./,"datasites-api-staging.")}`;
const MAX_CHARS = 25_000;

const api = (site, path) =>
  production ? `https://api.${site}.dev${path}` : `${stagingApi}${path}${path.includes("?") ? "&" : "?"}site=${site}`;

async function apiJson(site, path) {
  const res = await fetch(api(site, path), { headers: UA });
  if (!res.ok) throw new Error(`${api(site, path)}: HTTP ${res.status}`);
  return res.json();
}

let id = 0;
async function rpc(method, params) {
  const res = await fetch(url, {
    method: "POST",
    headers: { ...UA, "content-type": "application/json", accept: "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18" },
    body: JSON.stringify({ jsonrpc: "2.0", id: ++id, method, params }),
  });
  if (!res.ok) throw new Error(`${method}: HTTP ${res.status} ${await res.text()}`);
  const body = await res.json();
  if (body.error) throw new Error(`${method}: ${JSON.stringify(body.error)}`);
  return body.result;
}

const sizes = [];
async function tool(name, args) {
  const result = await rpc("tools/call", { name, arguments: args });
  const text = result.content[0].text;
  sizes.push([name, text.length]);
  let data = text;
  try {
    data = JSON.parse(text);
  } catch {
    /* a plain-text error */
  }
  return { isError: result.isError === true, text, data };
}

const failures = [];
function check(label, ok, detail = "") {
  console.log(`${ok ? "ok  " : "FAIL"} ${label}${detail ? `: ${detail}` : ""}`);
  if (!ok) failures.push(label);
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

// 1. The protocol.
const init = await rpc("initialize", { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "verify-mcp", version: "1" } });
check("initialize names the datasites server", init.serverInfo?.name === "datasites", init.serverInfo?.name);
const tools = (await rpc("tools/list", {})).tools.map((t) => t.name).sort();
check("tools/list has the five tools", same(tools, ["describe_dataset", "get_download_link", "get_series", "query_table", "search_datasets"]), tools.join(","));

// 2. search_datasets finds co2-monthly, with the catalog's coverage.
const climate = await apiJson("climatedata", "/v1/catalog");
const co2Entry = climate.datasets.find((d) => d.id === "co2-monthly");
const search = await tool("search_datasets", { query: "carbon dioxide Mauna Loa" });
const co2Hit = search.data.results?.find((r) => r.dataset === "co2-monthly");
check("search finds co2-monthly", Boolean(co2Hit), search.data.results?.map((r) => r.dataset).join(","));
check("search coverage equals the catalog's", same(co2Hit?.coverage, co2Entry.coverage), JSON.stringify(co2Hit?.coverage));

// 3. describe_dataset: version, caveats and partitions equal the API's.
const ejMeta = await apiJson("pollutiondata", "/v1/ejscreen-block-groups");
const ejLocs = await apiJson("pollutiondata", "/v1/ejscreen-block-groups/locations");
const ej = await tool("describe_dataset", { dataset: "ejscreen-block-groups" });
check("EJScreen version equals the API's", ej.data.version === ejMeta.version, ej.data.version);
check("EJScreen caveats equal the API's notes", ejMeta.notes.length > 0 && same(ej.data.read_with_care, ejMeta.notes), `${ej.data.read_with_care?.length} notes`);
const parts = ejLocs.series.find((s) => s.id === "table").locations;
check("EJScreen partition count equals the API's", ej.data.partitions?.total === parts.length, String(ej.data.partitions?.total));

// 4. get_series: the latest Mauna Loa value equals the API's series file.
const mlo = await apiJson("climatedata", "/v1/co2-monthly/average/noaa-mlo.json");
let expectedLast = mlo.data.at(-1);
if (negative) expectedLast = { ...expectedLast, value: expectedLast.value + 1 };
const series = await tool("get_series", { dataset: "co2-monthly", series: "average", location: "noaa-mlo" });
check("co2 series row count equals the API's", series.data.rows_in_range === mlo.data.length, `${series.data.rows_in_range} vs ${mlo.data.length}`);
check("co2 latest value equals the API's", same(series.data.data?.at(-1), expectedLast), JSON.stringify(series.data.data?.at(-1)));
const year = (expectedLast.date ?? "").slice(0, 4);
const ranged = await tool("get_series", { dataset: "co2-monthly", series: "average", location: "noaa-mlo", start: year, end: year });
const inYear = mlo.data.filter((r) => r.date.startsWith(year)).length;
check(`co2 rows in ${year} equal the API's`, ranged.data.rows_in_range === inYear, `${ranged.data.rows_in_range} vs ${inYear}`);

// 5. query_table on a small EJScreen partition: the match count equals a filter done here.
const de = await apiJson("pollutiondata", "/v1/ejscreen-block-groups/table/DE.json");
const column = "ej_pm25";
const threshold = 80;
const expectedMatched = de.rows.filter((r) => typeof r[column] === "number" && r[column] >= threshold).length;
const query = await tool("query_table", {
  dataset: "ejscreen-block-groups",
  filters: [{ column: "state", op: "eq", value: "DE" }, { column, op: "gte", value: threshold }],
  columns: ["block_group", "edition", column],
  sort: { column, descending: true },
  limit: 5,
});
check(`DE block groups with ${column} >= ${threshold} equal the API's count`, query.data.matched === expectedMatched, `${query.data.matched} vs ${expectedMatched}`);
const top = Math.max(...de.rows.map((r) => r[column]).filter((v) => typeof v === "number"));
check(`DE's highest ${column} equals the API's`, query.data.rows?.[0]?.[column] === top, String(query.data.rows?.[0]?.[column]));

// 6. Partitions over 10 MB are answered from the Parquet file. Oregon (13 MB) is checked row for row against its
//    partition JSON, filtered and sorted here; California (112 MB, the worst case) must answer at all.
const or = await apiJson("pollutiondata", "/v1/ejscreen-block-groups/table/OR.json");
const orWant = or.rows
  .map((r, i) => ({ r, i }))
  .filter(({ r }) => r.edition === 2024 && typeof r[column] === "number" && r[column] >= threshold)
  .sort((a, b) => b.r[column] - a.r[column] || a.i - b.i)
  .map(({ r }) => ({ block_group: r.block_group, population: r.population, [column]: r[column] }));
const orGot = await tool("query_table", {
  dataset: "ejscreen-block-groups",
  partition: "OR",
  filters: [{ column: "edition", op: "eq", value: 2024 }, { column, op: "gte", value: threshold }],
  columns: ["block_group", "population", column],
  sort: { column, descending: true },
  limit: 40,
});
check("EJScreen OR (over 10 MB) is read from the Parquet file", /Parquet download/.test(orGot.data.read_from ?? ""), orGot.data.read_from ?? orGot.text.slice(0, 160));
check(`EJScreen OR 2024 block groups with ${column} >= ${threshold} equal the API's count`, orGot.data.matched === orWant.length, `${orGot.data.matched} vs ${orWant.length}`);
check("EJScreen OR's top 40 rows equal the API's, in order", same(orGot.data.rows, orWant.slice(0, 40)), JSON.stringify(orGot.data.rows?.[0]));
const ca = await tool("query_table", { dataset: "ejscreen-block-groups", partition: "CA", filters: [{ column: "edition", op: "eq", value: 2024 }], columns: ["block_group", "state", "edition"], limit: 5 });
check(
  "EJScreen CA (112 MB) answers rows from the Parquet file",
  !ca.isError && ca.data.matched > 20_000 && ca.data.rows?.length === 5 && ca.data.rows.every((r) => r.block_group.startsWith("06") && r.edition === 2024),
  ca.data.error ?? `${ca.data.matched} matched`,
);

// 7. get_download_link points at the API's files, which answer with the stated size.
const link = await tool("get_download_link", { dataset: "ejscreen-block-groups", format: "parquet" });
const want = ejMeta.downloads.find((d) => d.name.endsWith(".parquet"));
const got = link.data.downloads?.[0];
// The API's own links are paths; on staging they already carry ?site=.
const wantUrl = want && (production ? `https://api.pollutiondata.dev${want.url}` : `${stagingApi}${want.url}`);
check("Parquet link equals the API's", Boolean(want) && got?.url === wantUrl && got?.bytes === want.bytes, got?.url);
const head = await fetch(got.url, { method: "HEAD", headers: UA });
check("Parquet link answers with its size", head.ok && Number(head.headers.get("content-length")) === want.bytes, `${head.status} ${head.headers.get("content-length")}`);

// 8. Every answer stayed small.
const biggest = sizes.reduce((a, b) => (b[1] > a[1] ? b : a));
check(`every answer is at most ${MAX_CHARS} characters`, biggest[1] <= MAX_CHARS, `largest ${biggest[0]} ${biggest[1]}`);

if (negative) {
  if (failures.length === 1 && failures[0] === "co2 latest value equals the API's") {
    console.log("NEGATIVE CONTROL OK (the corrupted expected value was caught)");
    process.exit(0);
  }
  console.error(`NEGATIVE CONTROL FAILED: expected exactly the corrupted check to fail, got: ${failures.join("; ") || "none"}`);
  process.exit(1);
}
if (failures.length) {
  console.error(`${failures.length} check(s) failed`);
  process.exit(1);
}
console.log(`MCP VERIFIED (${production ? "production" : "staging"}: ${url}; ${sizes.length} tool calls, largest answer ${biggest[1]} characters)`);
