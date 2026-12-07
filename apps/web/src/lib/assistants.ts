// What the "AI assistants" page (src/pages/docs/assistants.astro) shows: how to add the MCP server to each
// assistant, and questions to try that are about the site's own datasets.
import type { Dataset, Site } from "@datasites/registry";

export interface ClientSetup {
  id: string;
  name: string;
  /** Where the config goes or what to run, in one sentence. */
  where: string;
  code: string;
  /** How to add a key in this client. */
  withKey: string;
}

/** The name the server is given in each client's config. */
export const SERVER_NAME = "visualizedata";

export function clientSetups(mcpUrl: string): ClientSetup[] {
  const json = (o: unknown) => JSON.stringify(o, null, 2);
  return [
    {
      id: "claude-code",
      name: "Claude Code",
      where: "Run this once in a terminal.",
      code: `claude mcp add --transport http ${SERVER_NAME} ${mcpUrl}`,
      withKey: 'Add --header "X-API-Key: <your key>" to the command.',
    },
    {
      id: "vscode",
      name: "VS Code",
      where: "Put this in .vscode/mcp.json in your project, then start the server from that file.",
      code: json({ servers: { [SERVER_NAME]: { type: "http", url: mcpUrl } } }),
      withKey: 'Add "headers": { "X-API-Key": "<your key>" } next to "url".',
    },
    {
      id: "cursor",
      name: "Cursor",
      where: "Put this in ~/.cursor/mcp.json (or .cursor/mcp.json in a project).",
      code: json({ mcpServers: { [SERVER_NAME]: { url: mcpUrl } } }),
      withKey: 'Add "headers": { "X-API-Key": "<your key>" } next to "url".',
    },
  ];
}

type QuestionDataset = Pick<Dataset, "id" | "title" | "kind" | "discontinued">;

/** A title inside a sentence: "Daily air quality" becomes "daily air quality", but "PM2.5" and "CO2 levels" stay. */
function midSentence(title: string): string {
  return /^[A-Z][a-z]/.test(title) ? title[0]!.toLowerCase() + title.slice(1) : title;
}

/** Three or four questions to try, about this site's data, each naming the site so the assistant looks there. */
export function exampleQuestions(site: Pick<Site, "domain" | "name">, datasets: readonly QuestionDataset[]): string[] {
  const live = datasets.filter((d) => !d.discontinued);
  const questions = [`What datasets does ${site.domain} have?`];
  const first = live[0];
  if (first) questions.push(`Where does the ${midSentence(first.title)} data on ${site.domain} come from, and what should I watch out for when I use it?`);
  const series = live.find((d) => d.kind === "series");
  if (series) questions.push(`Using ${site.domain}, how has ${midSentence(series.title)} changed over the last ten years where I live? Cite the source.`);
  const table = live.find((d) => d.kind === "table");
  if (table) questions.push(`From the ${midSentence(table.title)} table on ${site.domain}, show me ten rows and say what the columns mean.`);
  return questions;
}
