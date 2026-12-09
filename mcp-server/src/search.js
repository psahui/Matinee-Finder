// Search rules, kept free of network and MCP code so they can be tested alone.

export const PERIODS = ["today", "tomorrow", "this_weekend", "next_weekend", "this_week",
  "next_week", "this_month", "next_month"];

// ---- Dates: plain YYYY-MM-DD strings, always on the Sydney calendar ----

// Built and used once at start-up: the first use is slow, and Cloudflare's free
// plan allows only 10 ms of computing per request but is lenient at start-up.
const SYDNEY_DATE = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Australia/Sydney", year: "numeric", month: "2-digit", day: "2-digit",
});
SYDNEY_DATE.format(new Date(0));

export const sydneyToday = (now) => SYDNEY_DATE.format(now);

const iso = (d) => d.toISOString().slice(0, 10);

function addDays(date, n) {
  const d = new Date(date + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return iso(d);
}

/** Last day of the month `offset` months after the one containing `date`. */
function monthEnd(date, offset) {
  const [y, m] = date.split("-").map(Number);
  return iso(new Date(Date.UTC(y, m + offset, 0)));
}

/** Weeks run Monday to Sunday. Periods in progress start today, not in the past. */
export function periodRange(period, today) {
  const weekday = (new Date(today + "T00:00:00Z").getUTCDay() + 6) % 7; // Monday = 0
  const monday = addDays(today, -weekday);
  const notPast = (d) => (d < today ? today : d);
  switch (period) {
    case "today": return [today, today];
    case "tomorrow": return [addDays(today, 1), addDays(today, 1)];
    case "this_weekend": return [notPast(addDays(monday, 5)), addDays(monday, 6)];
    case "next_weekend": return [addDays(monday, 12), addDays(monday, 13)];
    case "this_week": return [today, addDays(monday, 6)];
    case "next_week": return [addDays(monday, 7), addDays(monday, 13)];
    case "this_month": return [today, monthEnd(today, 0)];
    case "next_month": return [addDays(monthEnd(today, 0), 1), monthEnd(today, 1)];
    default: return [today, null];
  }
}

// ---- Text matching ----

function norm(s) {
  return (s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()
    .replace(/[^a-z0-9]+/g, " ").trim()
    // Otherwise a search for "Sydney Symphony" would also find this orchestra.
    .replace(/north sydney symphony( orchestra)?/g, "nsso");
}

const PLACE_ALIASES = {
  // The Concourse is Willoughby council's concert hall and the orchestra's home.
  willoughby: ["willoughby", "concourse"],
  chatswood: ["chatswood", "concourse"],
  soh: ["opera house"],
  crh: ["city recital hall"],
  "angel place": ["city recital hall", "angel pl"],
  qvb: ["queen victoria building"],
  conservatorium: ["conservatorium", "verbrugghen"],
};

const PERFORMER_ALIASES = {
  sso: ["sydney symphony"],
  "sydney symphony orchestra": ["sydney symphony"],
  aco: ["australian chamber orchestra"],
  abo: ["brandenburg"],
  wso: ["willoughby symphony"],
  "willoughby symphony orchestra": ["willoughby symphony"],
  oa: ["opera australia"],
};

const contains = (text, term) => (" " + text + " ").includes(" " + term + " ");

function matchesAny(text, wanted, aliases) {
  return wanted.some((w) => {
    const term = norm(w).replace(/^the /, "");
    return term && (aliases[term] || [term]).some((t) => contains(text, t));
  });
}

const placeText = (e) => norm([e.venue_name, e.venue_group, e.venue_address].join(" | "));
// Titles count: The Concourse lists Willoughby Symphony concerts as "Various artists".
const performerText = (e) => norm([e.performer, e.performer_group, e.title].join(" | "));
const keywordText = (e) => norm([e.title, e.performer, e.programme, ...(e.composers || []),
  ...(e.works || []).map((w) => w.work)].join(" | "));

/** A "Time TBA" entry that repeats a concert already listed with a real time. */
function isTbaTwin(e, items) {
  const title = norm(e.title);
  return items.some((o) => o.time_confirmed && o.date === e.date
    && o.venue_name === e.venue_name && contains(norm(o.title), title));
}

// ---- Search ----

export function search(items, args, now) {
  const today = sydneyToday(now);
  let [from, to] = periodRange(args.when, today);
  if (args.date_from) from = args.date_from < today ? today : args.date_from;
  if (args.date_to) to = args.date_to;

  const stamp = now.toISOString().replace(/[-:]/g, "").replace(/\.\d+/, "");
  const wanted = items.filter((e) => e.access === "public"
    && (args.include_outside_sydney || e.region === "sydney")
    && e.date >= today
    && !(e.time_confirmed && e.start_utc && e.start_utc < stamp) // already started
    && (!args.places?.length || matchesAny(placeText(e), args.places, PLACE_ALIASES))
    && (!args.performers?.length || matchesAny(performerText(e), args.performers, PERFORMER_ALIASES))
    && (!args.keyword || contains(keywordText(e), norm(args.keyword))))
    .sort((a, b) => a.sort_key - b.sort_key);

  const inRange = (e) => e.date >= from && (!to || e.date <= to);
  const rightTime = (e) => e.time_confirmed && (args.time_of_day === "any"
    || e.is_matinee === (args.time_of_day === "matinee"));

  const matches = wanted.filter((e) => inRange(e) && rightTime(e));
  return {
    today, from, to, matches,
    tba: wanted.filter((e) => inRange(e) && !e.time_confirmed && !isTbaTwin(e, items)),
    otherTimes: wanted.filter((e) => inRange(e) && e.time_confirmed && !rightTime(e)).length,
    // When the period is empty, the next thing that would have matched.
    next: matches.length ? null : wanted.find((e) => e.date > (to || from) && rightTime(e)) || null,
  };
}

// ---- Wording ----

function describe(e) {
  const lines = [`- **${e.title}**: ${e.date_string}, ${e.time_confirmed ? e.time_string : "time not yet published"}`];
  const metro = e.metro?.station ? ` (${e.metro.minutes} min walk from ${e.metro.station} Metro)` : "";
  const address = e.venue_address && e.venue_address !== e.venue_name ? `, ${e.venue_address}` : "";
  lines.push(`  Where: ${e.venue_name}${address}${metro}`);
  if (e.performer && e.performer !== "Various artists") lines.push(`  Performer: ${e.performer}`);
  if (e.composers?.length) lines.push(`  Composers: ${e.composers.join(", ")}`);
  if (e.needs_review) lines.push("  Caution: may not be open to the public; check before booking");
  if (e.stale) lines.push("  Caution: last known listing; the source could not be re-read");
  lines.push(`  Details: ${e.url}`);
  return lines.join("\n");
}

export function render(data, args, now) {
  const r = search(data.items, args, now);
  const { limit, offset } = args;
  const page = r.matches.slice(offset, offset + limit);
  const kind = { matinee: "matinee (before 5 PM)", evening: "evening (5 PM or later)", any: "any-time" }[args.time_of_day];

  const out = [`Today in Sydney: ${r.today}. Searched ${r.from} to ${r.to || "the end of the listings"}.`,
    `${r.matches.length} ${kind} performance(s) found${page.length < r.matches.length ? `, showing ${page.length} from number ${offset + 1}` : ""}.`];
  if (page.length) out.push(page.map(describe).join("\n"));
  if (offset + page.length < r.matches.length) out.push(`More: call again with offset=${offset + page.length}.`);
  if (r.next) out.push(`Nothing in that period. The next match after it:\n${describe(r.next)}`);
  if (r.tba.length && offset === 0) {
    out.push(`Start time not yet published, so these may or may not be matinees:\n${r.tba.slice(0, 10).map(describe).join("\n")}`);
  }
  if (r.otherTimes) out.push(`${r.otherTimes} more performance(s) match at other times of day.`);
  if (!r.matches.length && args.places?.length) out.push(`Main venues covered: ${data.facets.venues.join("; ")}.`);

  const failing = data.sources.filter((s) => s.status !== "ok").map((s) => s.name);
  if (failing.length) out.push(`Warning: these sources are not updating, so listings may be incomplete: ${failing.join(", ")}.`);
  if (data.generated_date < addDays(r.today, -2)) out.push(`Warning: listings were last refreshed on ${data.generated_date}.`);
  return out.join("\n\n");
}
