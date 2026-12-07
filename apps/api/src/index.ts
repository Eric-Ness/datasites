import { Hono } from "hono";
import { BILLING_CRON, reportUsage, webhook } from "./billing";
import { catalog, datasetMeta, download, index, locations, seriesFile, topFile, versions } from "./data";
import { problem, SECURITY_HEADERS, shortCache, json } from "./http";
import { authenticate, cors, meter, rateLimit, resolveSite, type AppEnv } from "./middleware";
import { openapi } from "./openapi";
import { emailSignup, githubCallback, githubStart, preflight, status as keysStatus } from "./signup";
import { runFreshnessCheck, siteStatus } from "./status";

// The main module may export only handlers and Durable Object classes (workerd rejects anything else).
export { UsageCounter } from "./usage";

export const app = new Hono<AppEnv>();

// Stripe calls this directly: signature-verified, so it skips authentication, rate limits and metering.
app.post("/billing/webhook", (c) => webhook(c));

// Self-serve keys (signup.ts): they answer with their own headers and limits, so they skip the API's middleware.
app.get("/keys", (c) => keysStatus(c));
app.options("/keys", () => preflight());
app.post("/keys/email", (c) => emailSignup(c));
app.options("/keys/email", () => preflight());
app.get("/keys/github", (c) => githubStart(c));
app.get("/keys/github/callback", (c) => githubCallback(c));

// Where to report a security problem (RFC 9116), for api.<domain>. Ahead of the middleware: it isn't API usage.
app.get("/.well-known/security.txt", (c) => {
  const host = new URL(c.req.url).host;
  const now = new Date();
  const expires = new Date(Date.UTC(now.getUTCFullYear() + 1, now.getUTCMonth(), now.getUTCDate())); // under a year, per the RFC
  const body = [
    "Contact: mailto:eric.ness@nulllabs.com",
    `Expires: ${expires.toISOString().replace(".000", "")}`,
    "Preferred-Languages: en",
    `Canonical: https://${host}/.well-known/security.txt`,
    "",
  ].join("\n");
  return new Response(body, {
    headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "public, max-age=86400", ...SECURITY_HEADERS },
  });
});

// meter wraps authenticate and rateLimit so 401s and 429s reach the analytics too (they are never billed).
app.use("*", cors, resolveSite, meter, authenticate, rateLimit);

app.get("/", (c) => index(c));
app.get("/v1", (c) => index(c));
app.get("/v1/catalog", (c) => catalog(c));
app.get("/v1/status", async (c) => json(await siteStatus(c.env.DATA, c.get("site").id, Date.now()), shortCache(60)));
app.get("/v1/openapi.json", (c) => openapi(c));
app.get("/v1/:ref", (c) => datasetMeta(c, c.req.param("ref")));
app.get("/v1/:ref/versions", (c) => versions(c, c.req.param("ref")));
app.get("/v1/:ref/locations", (c) => locations(c, c.req.param("ref")));
// Only names with an extension, so it never shadows /versions or /locations.
app.get("/v1/:ref/:file{[^/]+\.[A-Za-z0-9]+}", (c) => topFile(c, c.req.param("ref"), c.req.param("file")));
app.get("/v1/:ref/download/:file", (c) => download(c, c.req.param("ref"), c.req.param("file")));
app.get("/v1/:ref/:series/:file", (c) => seriesFile(c, c.req.param("ref"), c.req.param("series"), c.req.param("file")));
// Deeper paths of a files dataset, such as fire-perimeters' perimeters/<incident>/<snapshot>.geojson archive.
app.get("/v1/:ref/:path{.+/.+/.+\.[A-Za-z0-9]+}", (c) => topFile(c, c.req.param("ref"), c.req.param("path")));

app.notFound((c) => problem(c, 404, "not-found", "Not found", "No such endpoint.", { hint: "GET /v1" }));
app.onError((err, c) => {
  console.error(err);
  return problem(c, 500, "internal", "Internal error", "Something went wrong on our side.");
});

export default {
  fetch: app.fetch,
  async scheduled(controller: ScheduledController, env: Env, ctx: ExecutionContext) {
    if (controller.cron === BILLING_CRON) {
      ctx.waitUntil(
        reportUsage(env).then((summary) => {
          if (summary) console.log(`usage report (before ${summary.today}): ${summary.reported} sent, ${summary.skipped} skipped, ${summary.failed} failed`);
        }),
      );
      return;
    }
    ctx.waitUntil(
      runFreshnessCheck(env).then(
        (problems) => {
          if (problems.length) console.warn(`freshness problems:\n${problems.join("\n")}`);
        },
        (err) => console.error("freshness check failed", err),
      ),
    );
  },
} satisfies ExportedHandler<Env>;
