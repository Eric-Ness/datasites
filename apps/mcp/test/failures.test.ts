// The MCP server's plain pages, and what a model is told when the data behind a tool can't be read.
import { generateKey, clearKeyCache } from "@datasites/api/keys";
import { clearMemo } from "@datasites/api/store";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { FakeContext, FakeKV } from "../../api/test/fakes";
import type { FakeR2 } from "../../api/test/fake-r2";
import worker from "../src/index";
import { seededBucket } from "./fixtures";

let bucket: FakeR2;
let error: ReturnType<typeof vi.spyOn>;
let extra: Record<string, unknown>;

beforeEach(() => {
  clearMemo();
  clearKeyCache();
  bucket = seededBucket();
  extra = {};
  error = vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => vi.restoreAllMocks());

async function send(path: string, init: RequestInit = {}) {
  const ctx = new FakeContext();
  const env = { DATA: bucket.asBucket(), ENV: "production", ...extra } as unknown as Env;
  const res = await worker.fetch(new Request(`https://mcp.visualizedata.dev${path}`, init), env, ctx.asContext());
  await ctx.settle();
  return res;
}

function post(name: string, args: Record<string, unknown>, headers: Record<string, string> = {}) {
  return send("/mcp", {
    method: "POST",
    headers: { "content-type": "application/json", accept: "application/json, text/event-stream", ...headers },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } }),
  });
}

async function call(name: string, args: Record<string, unknown>) {
  const { result } = (await (await post(name, args)).json()) as { result: { isError?: boolean; content: { text: string }[] } };
  return { isError: result.isError ?? false, text: result.content[0]!.text };
}

it("describes itself at / and says who to contact", async () => {
  const about = (await (await send("/")).json()) as { mcp: string; tools: string[]; sites: string[] };
  expect(about.mcp).toBe("https://mcp.visualizedata.dev/mcp");
  expect(about.sites).toContain("climatedata.dev");
  const listed = await send("/mcp", {
    method: "POST",
    headers: { "content-type": "application/json", accept: "application/json, text/event-stream" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }),
  });
  const { result } = (await listed.json()) as { result: { tools: { name: string }[] } };
  expect(about.tools.sort()).toEqual(result.tools.map((t) => t.name).sort());

  const contact = await (await send("/.well-known/security.txt")).text();
  expect(contact).toContain("Contact: mailto:");
  expect(contact).toContain("Canonical: https://mcp.visualizedata.dev/.well-known/security.txt");
  const expires = Date.parse(/^Expires: (.+)$/m.exec(contact)![1]!);
  expect(expires).toBeGreaterThan(Date.now() + 360 * 86_400_000);
});

it("answers 500 without saying what broke", async () => {
  const kv = new FakeKV().asKV();
  extra = { KEYS: kv, MCP_ANON: { limit: async () => { throw new Error("limiter detail"); } } };
  const res = await post("search_datasets", { query: "co2" }, { "x-api-key": generateKey() });
  expect(res.status).toBe(500);
  expect(await res.text()).not.toContain("limiter detail");
  expect(error).toHaveBeenCalled();
});

it("slows down an address that keeps trying unknown keys", async () => {
  extra = { KEYS: new FakeKV().asKV(), MCP_ANON: { limit: async () => ({ success: false }) } };
  const res = await post("search_datasets", { query: "co2" }, { "x-api-key": generateKey() });
  expect(res.status).toBe(429);
  expect(res.headers.get("retry-after")).toBe("60");
});

it("says so when the key store is down", async () => {
  extra = { KEYS: { get: async () => { throw new Error("kv detail"); } } };
  const res = await post("search_datasets", { query: "co2" }, { "x-api-key": generateKey() });
  expect(res.status).toBe(503);
  expect(await res.text()).not.toContain("kv detail");
});

it("gives the model a plain reason when a series or a partition can't be read", async () => {
  bucket.get = async () => { throw new Error("bucket detail"); };
  for (const [tool, args] of [
    ["get_series", { dataset: "co2-monthly", series: "trend", location: "world" }],
    ["query_table", { dataset: "ejscreen-block-groups", partition: "DE" }],
  ] as const) {
    const answer = await call(tool, args);
    expect(answer.isError).toBe(true);
    expect(answer.text).not.toContain("bucket detail");
  }
});

it("says when the Parquet file behind a big partition is damaged", async () => {
  for (const key of bucket.objects.keys()) {
    if (key.includes("9".repeat(64))) bucket.objects.set(key, new Uint8Array(bucket.objects.get(key)!.byteLength));
  }
  const answer = await call("query_table", { dataset: "ejscreen-block-groups", partition: "CA", limit: 5 });
  expect(answer.isError).toBe(true);
  expect(answer.text).toContain("reading it from the Parquet file failed");
});
