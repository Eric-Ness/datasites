// The datasites MCP server: Streamable HTTP at /mcp, stateless (a fresh server per request, no sessions), JSON
// responses rather than SSE streams. See docs/MCP.md for how to connect and what the tools do.
import { WebStandardStreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/webStandardStreamableHttp.js";
import { Hono } from "hono";
import { apiBaseFor, liveSites } from "./api";
import { CORS_HEADERS, identify, problem } from "./access";
import { buildServer } from "./server";

const app = new Hono<{ Bindings: Env }>();

app.options("*", () => new Response(null, { status: 204, headers: CORS_HEADERS }));

app.get("/", (c) =>
  c.json(
    {
      name: "datasites MCP server",
      mcp: `${new URL(c.req.url).origin}/mcp`,
      transport: "Streamable HTTP (stateless, JSON responses)",
      docs: "https://github.com/Eric-Ness/datasites/blob/main/docs/MCP.md",
      tools: ["search_datasets", "describe_dataset", "get_series", "query_table", "get_download_link"],
      sites: liveSites.map((s) => s.domain),
      keys: "Optional. Send a datasites API key as X-API-Key for your plan's limit; without one, calls are keyless and limited.",
    },
    200,
    { ...CORS_HEADERS, "cache-control": "public, max-age=300" },
  ),
);

app.get("/.well-known/security.txt", (c) => {
  const now = new Date();
  const expires = new Date(Date.UTC(now.getUTCFullYear() + 1, now.getUTCMonth(), now.getUTCDate()));
  const body = [
    "Contact: mailto:eric.ness@nulllabs.com",
    `Expires: ${expires.toISOString().replace(".000", "")}`,
    "Preferred-Languages: en",
    `Canonical: ${new URL(c.req.url).origin}/.well-known/security.txt`,
    "",
  ].join("\n");
  return c.text(body, 200, { "cache-control": "public, max-age=86400" });
});

// No server-initiated streams and no sessions, so GET (an SSE stream) and DELETE (end a session) have nothing to do.
app.on(["GET", "DELETE"], "/mcp", () => problem(405, "Method not allowed", "This server answers POST only.", { allow: "POST, OPTIONS" }));

app.post("/mcp", async (c) => {
  const who = await identify(c.req.raw, c.env);
  if ("response" in who) return who.response;
  let exec: ExecutionContext | undefined;
  try {
    exec = c.executionCtx as unknown as ExecutionContext;
  } catch {
    exec = undefined; // unit tests
  }
  const colo = String((c.req.raw as { cf?: { colo?: unknown } }).cf?.colo ?? "");
  const server = buildServer({ env: c.env, exec, apiBase: apiBaseFor(c.env, new URL(c.req.url).hostname) }, who.caller, colo);
  const transport = new WebStandardStreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
  await server.connect(transport);
  const res = await transport.handleRequest(c.req.raw);
  const headers = new Headers(res.headers);
  for (const [name, value] of Object.entries(CORS_HEADERS)) headers.set(name, value);
  headers.set("x-plan", who.caller.plan);
  return new Response(res.body, { status: res.status, statusText: res.statusText, headers });
});

app.notFound(() => problem(404, "Not found", "The MCP endpoint is POST /mcp."));
app.onError((err) => {
  console.error(err);
  return problem(500, "Internal error", "Something went wrong on our side.");
});

export default { fetch: app.fetch } satisfies ExportedHandler<Env>;
