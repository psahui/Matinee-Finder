# Matinee Finder connector for Claude

An MCP server that lets Claude search the Matinee Finder listings. It reads the live
site's public `data/events.json`, so it picks up each daily refresh without redeploying.

**Connector address:** https://matinee-finder.matinee-finder-mcp-server.workers.dev/mcp
(added in Claude under Settings → Connectors → Add custom connector; no login).

It runs on Cloudflare Workers' free plan, with no card on the account, so it cannot
incur charges. It has no secrets, storage or write access.

## What it does

One read-only tool, `find_concerts`, with these behaviours:

- Matinees (before 5 PM) unless asked for evenings or everything
- Periods (`this_weekend`, `next_week`, `this_month`…) are worked out on the Sydney
  calendar on the server, Monday-to-Sunday weeks, never starting in the past
- Only publicly bookable Sydney events; regional dates on request
- "Willoughby" finds The Concourse, Chatswood, and "SSO" never matches the North Sydney
  Symphony
- Events with no published time are never called matinees; they are listed separately
  as "may or may not be matinees", unless they repeat a concert listed with a time
- Results warn when a source is failing or the listings are more than two days old

The acceptance questions were: matinees this weekend / next week / this month; where
they are; anything at the Opera House or Willoughby; anything from SSO.

## Working on it

Dependencies live in `node_modules/`, which is marked for Dropbox not to sync.

| Command (in this folder) | Effect |
|---|---|
| `npm install` | Install dependencies |
| `npm test` | Unit tests for the search rules |
| `npm run dev` | Run locally at http://127.0.0.1:8787/mcp |
| `node test/ask.mjs [address]` | Ask the acceptance questions of a running server |
| `npm run deploy` | Publish to Cloudflare (needs `npx wrangler login` once) |

Cloudflare's free plan allows 10 ms of computing per request. Some requests have used
up to 34 ms without being refused (measured 2026-12-09 with `npx wrangler tail`). If
requests start failing with error 1102, slim the data the Worker parses, or move to the
paid plan.
