// Builds the MCP server and its five tools for one request (the Worker is stateless).
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import type { jsonSchemaValidator } from "@modelcontextprotocol/sdk/validation/types.js";
import type { Ctx } from "./api";
import { charge, meter, type Caller } from "./access";
import {
  describeDataset,
  describeInput,
  downloadInput,
  getDownloadLink,
  getSeries,
  queryInput,
  queryTable,
  searchDatasets,
  searchInput,
  seriesInput,
  type ToolResult,
} from "./tools";

export const SERVER_NAME = "datasites";
export const SERVER_VERSION = "1.0.0";

const INSTRUCTIONS = [
  "Public US and world open data from the datasites collection (air, carbon, climate, economy, elections, health, housing,",
  "justice, pollution, satellites, water, wildfire and visualization boundaries). Start with search_datasets, then",
  "describe_dataset for columns, locations or partitions and caveats, then get_series (time series) or query_table (tables).",
  "Read and respect read_with_care: it says how the data must not be misread. Cite the attribution and version from cite",
  "in your answer. Results are capped in size; for whole datasets use get_download_link.",
].join(" ");

/**
 * The server never elicits input, the only use of the SDK's JSON Schema validator. Its default validator (Ajv)
 * compiles schemas with generated code, which Workers forbid, so a stub stands in and refuses if ever used.
 */
const noValidator: jsonSchemaValidator = {
  getValidator() {
    throw new Error("JSON Schema validation is not available on this server");
  },
};

const READ_ONLY = { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false } as const;

export function buildServer(ctx: Ctx, caller: Caller, colo: string): McpServer {
  const server = new McpServer(
    { name: SERVER_NAME, version: SERVER_VERSION, title: "datasites open data" },
    { instructions: INSTRUCTIONS, jsonSchemaValidator: noValidator },
  );

  // Every tool call: charged to the caller's limit first, metered once after.
  const tool = <A>(name: string, run: (ctx: Ctx, args: A) => Promise<ToolResult>) => async (args: A): Promise<ToolResult> => {
    const refused = await charge(ctx.env, caller);
    if (refused) return { content: [{ type: "text", text: refused }], isError: true };
    let result: ToolResult;
    try {
      result = await run(ctx, args);
    } catch (err) {
      console.error(`${name} failed`, err);
      result = { content: [{ type: "text", text: "Something went wrong on the server reading that data. Try again shortly." }], isError: true };
    }
    const chars = result.content.reduce((n, c) => n + c.text.length, 0);
    const done = meter(ctx.env, caller, name, !result.isError, chars, colo);
    if (ctx.exec) ctx.exec.waitUntil(done);
    else await done;
    return result;
  };

  server.registerTool(
    "search_datasets",
    {
      title: "Search datasets",
      description:
        "Find datasets across every datasites site by words (topic, place type, measure, source). Returns up to 10 published " +
        "datasets with their id, site, coverage and a one-line summary. Pass site alone to list one site's datasets.",
      inputSchema: searchInput,
      annotations: READ_ONLY,
    },
    tool("search_datasets", searchDatasets),
  );
  server.registerTool(
    "describe_dataset",
    {
      title: "Describe a dataset",
      description:
        "Everything needed to use one dataset: columns with units, coverage, series and locations (or table partitions), " +
        "caveats to respect (read_with_care), source, license and the attribution to cite, and download links.",
      inputSchema: describeInput,
      annotations: READ_ONLY,
    },
    tool("describe_dataset", describeDataset),
  );
  server.registerTool(
    "get_series",
    {
      title: "Get a time series",
      description:
        "The values of one series at one location of a series dataset, optionally between start and end dates. " +
        "Long series are cut to the latest rows that fit; the CSV link has all of it.",
      inputSchema: seriesInput,
      annotations: READ_ONLY,
    },
    tool("get_series", getSeries),
  );
  server.registerTool(
    "query_table",
    {
      title: "Query a table",
      description:
        "Rows of one partition of a table dataset, filtered, sorted and limited (at most 200 rows), with the total that " +
        "matched. Big partitions are read from the Parquet file and take a few seconds; the few too big even for that get " +
        "download links instead.",
      inputSchema: queryInput,
      annotations: READ_ONLY,
    },
    tool("query_table", queryTable),
  );
  server.registerTool(
    "get_download_link",
    {
      title: "Get download links",
      description: "URLs and sizes of a dataset's full CSV and Parquet files, for analysis outside the conversation.",
      inputSchema: downloadInput,
      annotations: READ_ONLY,
    },
    tool("get_download_link", getDownloadLink),
  );
  return server;
}

