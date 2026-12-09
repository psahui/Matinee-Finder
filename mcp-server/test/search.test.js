import test from "node:test";
import assert from "node:assert/strict";
import { periodRange, search, sydneyToday } from "../src/search.js";

const base = { access: "public", region: "sydney", time_confirmed: true, is_matinee: true,
  venue_name: "City Recital Hall", venue_group: "", venue_address: "", performer: "", performer_group: "" };
let n = 0;
const ev = (o) => ({ ...base, title: "Concert", date: "2026-12-12", sort_key: n++, ...o });
const NOW = new Date("2026-12-09T03:00:00Z"); // Wednesday 2 PM in Sydney
const find = (items, args = {}) => search(items, { time_of_day: "matinee", ...args }, NOW);

test("periods use Monday-to-Sunday weeks and never start in the past", () => {
  const wed = "2026-12-09", sun = "2026-12-13";
  assert.deepEqual(periodRange("this_weekend", wed), ["2026-12-12", "2026-12-13"]);
  assert.deepEqual(periodRange("this_weekend", sun), [sun, sun]);
  assert.deepEqual(periodRange("next_weekend", wed), ["2026-12-19", "2026-12-20"]);
  assert.deepEqual(periodRange("next_week", sun), ["2026-12-14", "2026-12-20"]);
  assert.deepEqual(periodRange("this_month", wed), [wed, "2026-12-31"]);
  assert.deepEqual(periodRange("next_month", wed), ["2027-01-01", "2027-01-31"]);
});

test("today is Sydney's date, not UTC's", () => {
  assert.equal(sydneyToday(new Date("2026-12-11T14:00:00Z")), "2026-12-12");
});

test("matinees only by default; schools, regional and started events are left out", () => {
  const r = find([ev({ title: "yes" }), ev({ is_matinee: false }), ev({ access: "schools" }),
    ev({ region: "outside" }), ev({ date: "2026-12-09", start_utc: "20261209T020000Z" })]);
  assert.deepEqual(r.matches.map((e) => e.title), ["yes"]);
  assert.equal(r.otherTimes, 1);
});

test("Willoughby finds The Concourse, and the orchestra even when billed as various artists", () => {
  const items = [ev({ title: "Willoughby Symphony Orchestra – Opera Gala", performer: "Various artists",
    venue_name: "The Concourse Concert Hall" }), ev({})];
  assert.equal(find(items, { places: ["Willoughby"] }).matches.length, 1);
  assert.equal(find(items, { performers: ["Willoughby Symphony Orchestra"] }).matches.length, 1);
});

test("SSO does not pick up the North Sydney Symphony", () => {
  const items = [ev({ performer: "Sydney Symphony Orchestra" }), ev({ performer: "North Sydney Symphony Orchestra" })];
  assert.equal(find(items, { performers: ["SSO"] }).matches[0], items[0]);
  assert.equal(find(items, { performers: ["SSO"] }).matches.length, 1);
  assert.equal(find(items, { performers: ["North Sydney Symphony"] }).matches[0], items[1]);
});

test("unpublished times are never matinees, and repeats of a timed concert are dropped", () => {
  const tba = { time_confirmed: false, is_matinee: false };
  const r = find([ev({ title: "WSO: Gala" }), ev({ title: "Gala", ...tba }), ev({ title: "Rosie", ...tba })]);
  assert.deepEqual(r.matches.map((e) => e.title), ["WSO: Gala"]);
  assert.deepEqual(r.tba.map((e) => e.title), ["Rosie"]);
});
