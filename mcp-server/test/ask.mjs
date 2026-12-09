// Calls a running server the way Claude does: node test/ask.mjs [address]
import { Client, StreamableHTTPClientTransport } from "@modelcontextprotocol/client";
const url = process.argv[2] || "http://127.0.0.1:8787/mcp";
const client = new Client({ name: "ask", version: "1.0.0" });
await client.connect(new StreamableHTTPClientTransport(new URL(url)));
console.log("Tools:", (await client.listTools()).tools.map((t) => t.name).join(", "));
for (const [question, args] of [
  ["Matinees this weekend?", { when: "this_weekend" }],
  ["Next week?", { when: "next_week" }],
  ["This month?", { when: "this_month" }],
  ["Opera House or Willoughby?", { places: ["Opera House", "Willoughby"], limit: 8 }],
  ["Anything from SSO?", { performers: ["SSO"], limit: 5 }],
  ["SSO this weekend?", { performers: ["SSO"], when: "this_weekend" }],
  ["Bad input", { when: "someday" }],
]) {
  const t = performance.now();
  const r = await client.callTool({ name: "find_concerts", arguments: args });
  console.log(`\n=== ${question} (${Math.round(performance.now() - t)} ms${r.isError ? ", error" : ""})\n${r.content[0].text}`);
}
await client.close();
