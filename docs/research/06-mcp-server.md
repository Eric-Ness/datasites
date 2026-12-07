# An MCP server for the datasites APIs

Planned 5 December 2026. **[V]** means verified that day: measured on the production APIs, read in this repository's code,
or read on the vendor's own documentation page. **[U]** means unconfirmed: an inference, or a page that did not say it outright.

The goal: anyone using an AI assistant (Claude, ChatGPT, VS Code, Cursor, Claude Code) can ask a question that our data answers
and get numbers from our APIs, with sources and caveats, without writing code. The Model Context Protocol (MCP) is the standard way
to offer that: one server, added to an assistant by its URL, exposes a few tools the model can call.

## What we have to work with

The 13 sites have 54 datasets in their production catalogs [V]: 22 are tables, 28 are series and 4 are file sets. Each API already serves:
- `/v1/catalog`: every dataset on a site, with title, description, coverage and cadence.
- `/v1/{dataset}`: metadata, source, license, attribution, downloads and links.
- `/v1/{dataset}/locations`: the series and the locations or partitions each has.
- `/v1/{dataset}/{series}/{location}.json`: one series for one place (small files).
- `/v1/{dataset}/table/{partition}.json`: one partition of a table (by state, year or category, depending on the dataset).
- `/v1/{dataset}/download/...`: the whole dataset as CSV and Parquet.

Two things in the data shape the design:
- **Some partitions are far too big for a model, and some too big for a Worker.** EJScreen's California partition is 112 MB of JSON [V].
  echo-facilities' California is 24 MB, svi-tract's 19 MB and water-quality-sites' Alaska 14 MB [V]. A Worker has 128 MB of memory [V], so
  parsing the EJScreen file whole would fail, and even the 19 MB ones cost hundreds of milliseconds of CPU per call.
- **The caveats are not in the API.** 14 of the 54 contracts carry a "Read with care" block (for example "EJScreen editions are snapshots,
  not a time series"), but only as YAML comments, which [gen-registry.mjs](../../scripts/gen-registry.mjs) does not carry into the
  registry or the metadata [V]. A model can only respect caveats it is given.

## Tools

Five tools, all read-only, across every site from one server:

| Tool | Input | Returns | Built on |
|---|---|---|---|
| `search_datasets` | words, optional site | up to 10 datasets: id, site, title, coverage, kind, one-line description | all 13 catalogs, cached |
| `describe_dataset` | dataset id | columns with units, coverage, partitions, caveats, source, license and the attribution to cite | `/v1/{dataset}` and `/locations` |
| `get_series` | dataset, series, location | the series values, trimmed to a date range if asked | series files |
| `query_table` | dataset, partition, filters on columns, columns to return, limit | at most 200 rows, the total that matched, and a download link for the rest | table data (see the next section) |
| `get_download_link` | dataset, format | the URL and size of the full CSV or Parquet file | `/download/` |

Rules for every result:
- It carries the dataset's attribution text and version, so the model can cite it and an answer can be reproduced.
- It stays small: around 25,000 characters at most. Anything bigger becomes a count plus a download link. A model that receives
  4 MB of JSON answers worse, not better.
- Errors say what to do next ("no partition TX in launches; partitions are: ..."), because the model reads them.

Not in the first version: arbitrary SQL (untrusted queries, unbounded cost) and charts (the sites already draw them; a tool can
return the site's page link instead).

## Data access for query_table

Filtering has to happen on our side, inside the 128 MB and per-call CPU budget. Three ways, in order of preference:

1. **Read the Parquet download by HTTP range** with a pure-JavaScript Parquet reader such as hyparquet [U: it fits a Worker by its
   design; not yet tried here]. The reader fetches only the footer, then the row groups whose statistics can match the filter, and only the
   columns asked for. Tables are already sorted by their partition column, so a state filter touches a few row groups. If it holds up,
   this needs no change to publishing.
2. **Publish smaller query shards.** The pipeline would also write each large partition in pieces of at most about 5 MB, with an index.
   This is certain to work but adds files to every publish of the large tables.
3. **Stream the partition JSON** and stop at the row limit. This bounds memory but still reads the whole file when a filter matches
   little, so it is only for partitions under about 10 MB.

The first build should try option 1 on EJScreen California (the worst case) and measure CPU and memory, then fall back to 2 for any
table where it fails. Series files are small already and need none of this.

## API keys

### What exists today [V]
- Keys look like `dk_live_` plus 32 characters. KV stores only the key's SHA-256, with its account and plan
  ([keys.ts](../../apps/api/src/keys.ts)).
- The API accepts a key as `Authorization: Bearer` or `X-API-Key`. A valid key gets its plan's per-account limit (free 600 requests a minute,
  pro 6,000). No key means anonymous: 120 a minute per IP address ([middleware.ts](../../apps/api/src/middleware.ts),
  [wrangler.jsonc](../../apps/api/wrangler.jsonc)).
- Keyed requests are counted exactly per account per day in a Durable Object, ready for Stripe billing, which stays off until the
  paid tiers ([usage.ts](../../apps/api/src/usage.ts), [billing.ts](../../apps/api/src/billing.ts)).
- To revoke a key, `keys.mjs` marks it revoked; workers drop their cached copy within five minutes.
- **There is no self-serve signup.** Keys are issued by hand with `node apps/api/scripts/keys.mjs issue <account> --plan free --remote`
  ([SETUP.md](../SETUP.md)). The free key signup was planned for phase 3 of [PLAN.md](../PLAN.md).

### Why MCP changes the picture
- **Shared IP addresses.** Claude's connectors call a server from Anthropic's cloud, even in Claude Desktop, from 160.79.104.0/21 and
  153.61.208.0/20 [V]. ChatGPT calls from OpenAI's published ranges [V]. Every claude.ai user without a key would therefore share
  one anonymous per-IP limit: one heavy user would throttle everyone. Claude Code, Cursor and VS Code run on the user's machine, so
  their calls come from the user's own IP [U].
- **Clients differ in how they send a key:**

| Client | No sign-in | Key in a header | OAuth sign-in |
|---|---|---|---|
| Claude (web, Desktop) custom connectors | yes | yes: an "API key" option sent as `Authorization` or `X-API-Key` | yes |
| Claude Code | yes | yes (`--header`) | yes |
| VS Code | yes | yes (`headers`) | yes |
| Cursor | [U] | yes (`headers`) | yes |
| ChatGPT | yes | not documented [U] | yes |

  Our existing header format already works in every client except ChatGPT. On Claude Team and Enterprise a connector's key is
  shared by the whole organization [V], so usage counts against that organization's account, which is the right unit anyway.
  ChatGPT's custom MCP servers are limited to Business, Enterprise and Edu plans, with Pro limited to read and fetch [V].

### The options

1. **No sign-in at all.** Works everywhere today. The risk is the shared IP: Claude's and ChatGPT's users would share one limit.
2. **Our existing key in a header.** No new code for auth: the MCP server checks the key exactly as the API does. Each user gets
   their own limit and usage count. It needs a way for people to get a key, since today only the owner can issue one.
3. **A key in the URL** (`/mcp/k/dk_live_...`). It works in every client, but URLs end up in logs, screenshots and shared config
   files, and a key that leaks there can be used by anyone until it is revoked. Not recommended.
4. **OAuth sign-in.** The spec's own method, and the only per-user option in ChatGPT. Cloudflare's `workers-oauth-provider` provides the
   OAuth server; we write the sign-in page and decide what signing in means [V]. Two caveats: when a server uses OAuth, the spec says it
   must not accept other tokens [V], so the header-key method would need its own path; and the spec revision of 28 July 2026 moved
   client registration to Client ID Metadata Documents [V], which the library supports behind a compatibility flag [V].

### Recommendation
- **Launch with options 1 and 2 together.** With no key, a caller gets a modest anonymous limit. With a key in the header, the
  caller gets their own plan's limit. For the shared ranges, the anonymous limit is set per vendor range rather than per IP, so it
  can be set to an overall budget we accept (say 300 tool calls a minute for all of Claude's keyless users). This keeps
  first use free of sign-in, which matters more for adoption than anything else on this page.
- **Build self-serve keys next, for the API and MCP alike.** A signup page that issues a free key immediately and shows it once.
  Our domains only receive mail (hello@ forwarding) and send none, with DMARC set to reject, so the sign-in should not depend on email: "Sign in with GitHub"
  is the simplest, and it also gives each account a real identity to suspend. Email magic links would need outbound mail set up first.
  (Decided later: both, with outbound mail through Resend; see decision 3.)
- **Add OAuth only if ChatGPT matters,** on a separate path such as `/mcp/oauth`, backed by the same accounts: signing in creates
  or finds the account, and the token carries that account. Users never have to copy a key.
- **Count one per tool call.** The MCP server should read R2 and KV through its own bindings, not by calling the public API, so a
  `query_table` that touches six files counts once, not six times, and isn't subject to the API's own rate limit on top.
- **Revoke and suspend as today.** The same KV records apply, so revoking a key or suspending an account stops its MCP use within
  five minutes.

## Where it runs

- **A new Worker, `apps/mcp`,** separate from the API so a heavy query can't affect the API's latency, with the same R2 bucket, the
  KEYS namespace, rate-limit bindings and the UsageCounter Durable Object. It imports the key, metering and data code from `apps/api`
  rather than copying it.
- **Stateless:** Cloudflare's `createMcpHandler` serves Streamable HTTP with no session state and needs no Durable Object per session [V].
  `McpAgent`, which kept a Durable Object per session, is deprecated [V]. The 28 July 2026 spec revision makes the protocol itself
  stateless [V]; whether `createMcpHandler` already speaks that revision is [U] and should be checked at build time.
- **One server for all 13 sites,** so a single connector covers everything and `search_datasets` can find data across sites. The
  hostname is a decision (below).

## Cost

Prices from Cloudflare's pages on the day [V]:

| Item | Included in Workers Paid ($5 a month) | Beyond that |
|---|---|---|
| Worker requests | 10 million a month | $0.30 per million |
| CPU time | 30 million ms a month | $0.02 per million ms |
| R2 reads (Class B) | 10 million a month | $0.36 per million |
| R2 egress | free | free |
| Durable Object requests (usage counting) | 1 million a month | $0.15 per million |

- **The AI model costs us nothing:** the user's own Claude or ChatGPT plan pays for it.
- **A tool call costs us one Worker request, a few R2 reads and its CPU time.** CPU is the cost to watch. At 200 ms a call, a million
  calls is 200 million ms, about $3.40 beyond the included amount. Reading Parquet by range should keep calls well under that.
- **Usage counting** adds one Durable Object request per keyed call, already the case for the API.
- **Rough monthly total:** under $1 above today's bill at 100,000 tool calls a month, a few dollars at a million. The existing
  Cloudflare budget alert covers it.
- **No per-session cost,** because the server is stateless.

## Phases

1. **Caveats in the metadata.** Done 5 December 2026 (PR 88). Move each "Read with care" block from YAML comments into a `notes:` list in the contract, carried
   into the registry and `/v1/{dataset}`. It is useful to API users and the sites as well, and `describe_dataset` depends on it.
2. **MCP server, first version.** Done 6 December 2026: live at https://mcp.visualizedata.dev/mcp, documented in
   [docs/MCP.md](../MCP.md). `apps/mcp` with `search_datasets`, `describe_dataset`, `get_series` and `get_download_link`, plus
   `query_table` for tables whose partitions are under 10 MB. No sign-in plus header keys, metering, limits per vendor range, tests,
   staging and production deploys, and a check in `scripts/verify/`. Try it in Claude (web and Code) and VS Code.
3. **Large tables.** Done 6 December 2026: option 1 (Parquet by range) held up, so no query shards. On EJScreen California a
   query reads 4 of 18 row groups and uses 0.5-1 s of CPU in the Worker. Ten tables have partitions over 10 MB; all are
   answered from Parquet. Table Parquet files are now written partition-first in 50,000-row groups; water-quality-measures,
   whose key-order file scatters a partition over most of it, gets that layout when it is rebuilt (contract version 2).
4. **Self-serve keys** with email or GitHub sign-in, for the API and MCP together, then a page on each site saying how to connect an
   assistant. Planned in [07-self-serve-keys.md](07-self-serve-keys.md). Keys done 7 December 2026 (PRs 91-92); the
   `/docs/assistants/` page on every site followed, with the keys page linked from each site's footer, home page and 429 errors.
5. **OAuth, if wanted for ChatGPT,** and a listing in the public MCP registry and Anthropic's connector directory.

Phases 1 and 2 are a few days each; 3 depends on the trial. Each ends with its own PR.

## Decisions for you

1. **The hostname.** Decided 6 December 2026: `mcp.visualizedata.dev`.
2. **Keyless access at launch,** and the limit for keyless callers sharing Claude's or ChatGPT's addresses. Decided 6 December 2026:
   keyless, with 300 tool calls a minute shared by Claude's connector ranges (and 120 a minute per address for everyone else).
3. **How people sign in to get a key.** Decided 7 December 2026: both. Email (the key is sent through Resend from
   visualizedata.dev) for people without GitHub, and GitHub (the key is shown once). See [07-self-serve-keys.md](07-self-serve-keys.md).
4. **Whether ChatGPT is worth OAuth,** given that its custom servers are limited to paid business plans.
5. **Directory listings:** whether to submit the server to the MCP registry and the Claude and ChatGPT directories once it is stable.

## Similar servers

- **Data Commons (Google)** hosts a remote server that takes a free key in an `X-API-Key` header, with no OAuth [V]: the same model as
  the recommendation here.
- **FRED (St. Louis Fed)** hosts one added as a custom connector; users sign in with a FRED connector account, and no FRED API key is needed [V].
- **The Census Bureau's** server on GitHub runs locally and needs the user's own Census key [V]. That it is an official Bureau
  project is [U].

## Sources

- MCP authorization (revision 2026-07-28): https://modelcontextprotocol.io/specification/latest/basic/authorization
- MCP changelog, 2026-07-28: https://modelcontextprotocol.io/specification/2026-07-28/changelog
- MCP Streamable HTTP transport: https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
- Claude custom connectors: https://claude.com/docs/connectors/custom/remote-mcp and https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp
- Claude's outbound IP addresses: https://platform.claude.com/docs/en/api/ip-addresses
- Claude Code MCP: https://code.claude.com/docs/en/mcp
- ChatGPT developer mode: https://developers.openai.com/api/docs/guides/developer-mode and plans: https://help.openai.com/en/articles/12584461-developer-mode-and-mcp-apps-in-chatgpt
- OpenAI's outbound IP addresses: https://developers.openai.com/api/docs/guides/ip-addresses
- VS Code MCP configuration: https://code.visualstudio.com/docs/agents/reference/mcp-configuration
- Cloudflare MCP transport and `createMcpHandler`: https://developers.cloudflare.com/agents/model-context-protocol/transport/
- Cloudflare `McpAgent` (deprecated): https://developers.cloudflare.com/agents/model-context-protocol/mcp-agent-api/
- Cloudflare `workers-oauth-provider`: https://github.com/cloudflare/workers-oauth-provider
- Workers pricing and limits: https://developers.cloudflare.com/workers/platform/pricing/ and https://developers.cloudflare.com/workers/platform/limits/
- R2 pricing: https://developers.cloudflare.com/r2/pricing/
- Data Commons MCP: https://docs.datacommons.org/mcp/run_tools.html
- FRED MCP connector: https://fred.stlouisfed.org/help/data/connecting-fred-to-ai-services/FRED-MCP-Connector
- Census Bureau MCP server: https://github.com/uscensusbureau/us-census-bureau-data-api-mcp
