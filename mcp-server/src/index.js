// MCP server for the Sydney Matinee Finder. Read-only: it fetches the site's
// public events.json and answers searches over it. Runs on Cloudflare Workers.
import { createMcpHandler, McpServer } from "@modelcontextprotocol/server";
import * as z from "zod/v4";
import { PERIODS, render } from "./search.js";

const KEEP_MS = 15 * 60 * 1000; // the listings change once a day
let cached = null;

async function loadEvents(url) {
  if (cached && Date.now() - cached.at < KEEP_MS) return cached.data;
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(15000), cf: { cacheTtl: 900, cacheEverything: true } });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    cached = { at: Date.now(), data: await res.json() };
    return cached.data;
  } catch (err) {
    if (cached) return cached.data; // older listings beat none; render() warns on their age
    throw new Error(`The Matinee Finder listings could not be loaded (${err.message}). Try again in a minute.`);
  }
}

const date = (what) => z.iso.date().optional().describe(`${what}, YYYY-MM-DD, Sydney date. Overrides that end of 'when'`);
const names = (what) => z.array(z.string().min(1).max(100)).max(10).optional().describe(what);

const Input = z.strictObject({
  when: z.enum(PERIODS).optional().describe(
    "Period, worked out on the Sydney calendar. Prefer this to calculating dates. Omit for everything upcoming"),
  date_from: date("First day"),
  date_to: date("Last day"),
  time_of_day: z.enum(["matinee", "evening", "any"]).default("matinee").describe(
    "Leave as matinee unless the user explicitly asks for evenings or all performances"),
  places: names("Venues or areas; any may match. E.g. ['Opera House', 'Willoughby']. Willoughby includes The Concourse, Chatswood"),
  performers: names("Orchestras, companies or artists; any may match. E.g. ['SSO']"),
  keyword: z.string().min(2).max(100).optional().describe("Composer, work or title words, e.g. 'Brahms'"),
  include_outside_sydney: z.boolean().default(false).describe("Also include regional dates such as Newcastle"),
  limit: z.number().int().min(1).max(50).default(25),
  offset: z.number().int().min(0).default(0),
});

const INSTRUCTIONS = `Sydney classical concerts and opera, refreshed daily. Assume the user wants matinees (starting before 5 PM) unless they say otherwise. Give the date, time and venue of each performance. Never guess a start time that is not published.`;

const DESCRIPTION = `Find upcoming classical concerts and opera in Sydney. Returns matinees (before 5 PM) unless told otherwise, with date, time, venue, address, Metro walk and booking page. Only publicly bookable events are included.

Examples:
- "What's on this weekend?" -> when=this_weekend
- "Anything at the Opera House or at Willoughby?" -> places=["Opera House","Willoughby"]
- "Anything from SSO?" -> performers=["SSO"]`;

function createServer(url) {
  const server = new McpServer({ name: "matinee-finder-mcp-server", version: "1.0.0" }, { instructions: INSTRUCTIONS });
  server.registerTool("find_concerts", {
    title: "Find Sydney concerts",
    description: DESCRIPTION,
    inputSchema: Input,
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
  }, async (args) => ({
    content: [{ type: "text", text: render(await loadEvents(url), args, new Date()) }],
  }));
  return server;
}

let handler = null;

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== "/mcp") {
      return new Response("Sydney Matinee Finder connector for Claude. The connector address ends in /mcp.\n",
        { status: new URL(request.url).pathname === "/" ? 200 : 404 });
    }
    handler ??= createMcpHandler(() => createServer(env.EVENTS_URL));
    return handler.fetch(request);
  },
};
