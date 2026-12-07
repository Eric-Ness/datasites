# The datasites MCP server

One Model Context Protocol server gives AI assistants read access to every site's data:

**https://mcp.visualizedata.dev/mcp**

It speaks Streamable HTTP, statelessly, and answers with JSON (no event streams and no sessions). It needs no
sign-in. The code is in [apps/mcp](../apps/mcp); the design and the phases still to come are in
[research/06-mcp-server.md](research/06-mcp-server.md).

## Connecting

Each site explains this for its visitors at `/docs/assistants/` (for example https://airdata.dev/docs/assistants/),
with questions about that site's own data. The page is `apps/web/src/pages/docs/assistants.astro`.

**Claude (claude.ai, Claude Desktop):** add a custom connector with the URL above. A datasites API key is optional. If you
have one, give it in the connector's settings so it is sent as the `X-API-Key` header.

**Claude Code:**

```
claude mcp add --transport http datasites https://mcp.visualizedata.dev/mcp
```

With a key: add `--header "X-API-Key: dk_live_..."`.

**VS Code** (`.vscode/mcp.json`):

```json
{
  "servers": {
    "datasites": { "type": "http", "url": "https://mcp.visualizedata.dev/mcp" }
  }
}
```

With a key: add `"headers": { "X-API-Key": "dk_live_..." }` to the server.

**Cursor** (`~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "datasites": { "url": "https://mcp.visualizedata.dev/mcp" }
  }
}
```

With a key: add the same `headers` entry.

## Tools

All five are read-only and cover the published datasets of every live site.

| Tool | Does |
|---|---|
| `search_datasets` | Finds datasets by words (or lists one site's), with id, site, coverage and a one-line summary. |
| `describe_dataset` | Columns with units, coverage, series and locations or table partitions, caveats, source, license, attribution, downloads. `location_query` finds a place's id. |
| `get_series` | One series at one location, optionally between two dates (a year or month bound includes all of it). |
| `query_table` | Rows of one table partition: filters (`eq`, `ne`, `lt`, `lte`, `gt`, `gte`, `contains`, `in`), columns, sort, up to 200 rows with paging, and the total that matched. |
| `get_download_link` | The full CSV and Parquet files with their sizes, and the URL pattern for one partition or series. |

What every answer does:
- **Cites its data.** A `cite` object carries the dataset, version, source, license, attribution and the dataset's page.
- **Carries the caveats.** A dataset's caveats come as `read_with_care`, from the contract's `notes:` (the same list the
  dataset page shows under "Read with care"). The server's instructions tell the model to respect them.
- **Stays small.** An answer is at most 25,000 characters. A long series keeps its latest rows and says so; a long
  table answer keeps fewer rows; both point to the CSV.
- **Explains its errors.** An unknown dataset, series, location, column or partition gets a message listing what exists.
- **Takes a version.** Most tools accept `version` (an id from `describe_dataset`), so an answer can be reproduced.

**Big partitions.** `query_table` reads a partition's JSON whole when it is at most 10 MB. A bigger one (most EJScreen
states, the largest echo-facilities, svi-tract, water-quality-sites and water-quality-measures partitions) is answered
from the dataset's Parquet download by HTTP range reads, with `read_from` saying so. The answer is the same either way:
the Parquet file holds the same rows, in the same order within each partition.

- **What it reads:** only the row groups whose statistics can hold the partition, then only the columns the filters and
  sort need, then the returned columns only where the page's rows are.
- **Layout:** since phase 3 the pipeline writes each table's Parquet file partition by partition, in row groups of
  50,000 rows, so a partition is one run of row groups. Files published before that are in key order, which the
  reader handles too, but slower.
- **Limit:** an answer may scan at most 1,500,000 rows for matches. A partition scattered over more of a file (a
  water-quality-measures file in key order, before its rebuild) gets download links instead.
- **Time:** a few hundred milliseconds to a few seconds, most of it decompressing; wide tables sorted on a column take
  longest (echo-facilities has 60 columns).

## Limits and keys

Only tool calls count. `initialize` and `tools/list` are free.

| Caller | Limit |
|---|---|
| No key, from Claude's connectors (Anthropic's ranges 160.79.104.0/21 and 153.61.208.0/20) | 300 tool calls a minute, shared by everyone using Claude this way |
| No key, any other address (Claude Code, VS Code, Cursor and scripts call from the user's own machine) | 120 tool calls a minute per IP address |
| Free key | 600 a minute per account |
| Pro key | 6,000 a minute per account |

- **Keys:** the API's own keys (`dk_live_` plus 32 characters), sent as `X-API-Key` or `Authorization: Bearer`.
  Anyone can get a free one at https://visualizedata.dev/keys/ with an email address or a GitHub account.
  A key's tool calls are counted in the same daily usage counter as its API requests, one count per successful call.
- **Shared limits:** keyed limits use the API's rate-limit namespaces, so a key's API and MCP calls are meant to share
  one budget. Whether Cloudflare shares a namespace's counts across two Workers is not confirmed.
- **Errors:** a bad or revoked key gets HTTP 401, and a suspended account 403. There is deliberately no
  `WWW-Authenticate` challenge, because it would send clients looking for an OAuth server that doesn't exist. Going over
  a limit is not an HTTP error. The tool answers with a message the model can relay, saying to wait a minute or add a key.
- **Self-serve keys:** anyone gets a free key at https://visualizedata.dev/keys/, by email or GitHub (phase 4,
  [research/07-self-serve-keys.md](research/07-self-serve-keys.md)). Pro keys are still issued by hand (see
  [SETUP.md](SETUP.md)). A keyless caller over its limit is told where to get one.

**What is recorded:** for each tool call, the tool name, plan, account (keyed calls only), answer size, Cloudflare
location and whether it succeeded, in the `datasites_mcp_usage` Analytics Engine dataset. Tool arguments and answers
are not recorded.

## Running and testing

- **Tests:** `pnpm --filter @datasites/mcp test` runs the Worker's real handler over the API's in-memory R2 fixtures:
  the protocol, each tool, the limits and keys.
- **Locally:** `pnpm --filter @datasites/mcp dev` serves http://localhost:8788/mcp, over an empty local bucket.
- **Staging:** `https://datasites-mcp-staging.<account>.workers.dev/mcp` reads the staging bucket and links to the staging API.
  It deploys with the staging API (`deploy-staging.yml`) and has no keys.
- **Production:** `deploy.yml` deploys it after the API Worker. It needs the API Worker deployed first, because it uses the
  API's usage-counter Durable Object.
- **Live check:** `node scripts/verify/mcp.mjs <mcp-url> [--production]` re-derives every answer from the API directly
  and prints `MCP VERIFIED` only if all match. `--negative-control` proves the check can fail.

How it reads data: the Worker runs the API's own Hono app in-process, with an environment that has only the R2 bucket. Version
resolution, file shards, hiding quarantined versions and the edge cache are therefore exactly the API's, and the API's
middleware sees an unmetered keyless call. Limits and metering happen once per tool call, in the MCP layer.
