import { describe, expect, it } from "vitest";
import { clientSetups, exampleQuestions, SERVER_NAME } from "../src/lib/assistants";

const URL = "https://mcp.visualizedata.dev/mcp";

describe("clientSetups", () => {
  it("gives every client the server's address under one name, as valid config", () => {
    const setups = clientSetups(URL);
    expect(setups.map((s) => s.id)).toEqual(["claude-code", "vscode", "cursor"]);
    expect(setups[0]!.code).toBe(`claude mcp add --transport http ${SERVER_NAME} ${URL}`);
    expect(JSON.parse(setups[1]!.code).servers[SERVER_NAME]).toEqual({ type: "http", url: URL });
    expect(JSON.parse(setups[2]!.code).mcpServers[SERVER_NAME]).toEqual({ url: URL });
    for (const s of setups) expect(s.withKey).toContain("X-API-Key");
  });
});

describe("exampleQuestions", () => {
  const site = { domain: "airdata.dev", name: "Air Data" };
  const series = { id: "pm25", title: "PM2.5", kind: "series", discontinued: false, locations: { explicit: { "us-ca": "California" } } };
  const table = { id: "aqs", title: "AQS monitors", kind: "table", discontinued: false, locations: {} };
  const old = { id: "old", title: "Old thing", kind: "series", discontinued: true, locations: {} };

  it("asks about the site's own live datasets, naming the site in each question", () => {
    const qs = exampleQuestions(site, [old, series, table] as never);
    expect(qs).toHaveLength(4);
    for (const q of qs) expect(q).toContain("airdata.dev");
    expect(qs.join(" ")).not.toContain("Old thing");
    expect(qs[2]).toContain("how has PM2.5 changed over the last ten years where I live");
    expect(qs[3]).toContain("AQS monitors table");
  });

  it("still has a question for a site with no datasets yet", () => {
    expect(exampleQuestions(site, [])).toEqual(["What datasets does airdata.dev have?"]);
  });
});
