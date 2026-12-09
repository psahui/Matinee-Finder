#!/usr/bin/env python3
"""
Core data model, date handling, classification and output writers for the
Sydney Matinee Finder.

Nothing in here touches the network - see sources.py for that.

The two things most worth understanding before editing:

1. Timezones. Australia switches to daylight saving on the first Sunday of
   October and back on the first Sunday of April. A month-based
   approximation is wrong for roughly four weeks of every year, which
   showed every late-October concert an hour early and mislabelled 5pm
   shows as matinees. to_sydney_time() uses the IANA database when it can
   and falls back to the real first-Sunday rule when it cannot. Never
   reintroduce a naive datetime.now().

2. Two independent classification axes. "access" is who may book (public,
   schools, participants); "formats" is what kind of event it is (concert,
   film, masterclass...). A 10am schools concert genuinely is a matinee -
   it just isn't bookable - so is_matinee must never consult access.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
import hashlib
import json
import re
import unicodedata

try:
    from zoneinfo import ZoneInfo
    SYDNEY_TZ = ZoneInfo("Australia/Sydney")
except Exception:
    # zoneinfo lookup fails on Windows when the tzdata package is missing.
    # A manual first-Sunday DST fallback is used in to_sydney_time() below.
    SYDNEY_TZ = None

SCHEMA_VERSION = 1

# Performances starting before this hour are matinees.
MATINEE_CUTOFF_HOUR = 17

MONTH_NAMES = ("January|February|March|April|May|June|July|August|September|"
               "October|November|December")
DAY_NAMES = "Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"

# "Saturday, 08 August 2026 07:00 PM". Requiring the date before the time
# stops this matching on-sale notices like "9am, Wednesday 26 November 2025".
EXPLICIT_DATETIME_PATTERN = re.compile(
    rf'(?:{DAY_NAMES}),?\s+(\d{{1,2}})(?:st|nd|rd|th)?\s+({MONTH_NAMES})\s+(\d{{4}}),?\s+'
    rf'(\d{{1,2}})(?:[:.](\d{{2}}))?\s*(AM|PM)',
    re.IGNORECASE
)

# "21 March 2026"
DATE_ONLY_PATTERN = re.compile(
    rf'(\d{{1,2}})(?:st|nd|rd|th)?\s+({MONTH_NAMES})\s+(\d{{4}})',
    re.IGNORECASE
)

VENUE_ADDRESSES = {
    'concert hall': 'Bennelong Point, Sydney NSW 2000',
    'utzon room': 'Bennelong Point, Sydney NSW 2000',
    'joan sutherland theatre': 'Bennelong Point, Sydney NSW 2000',
    'drama theatre': 'Bennelong Point, Sydney NSW 2000',
    'playhouse': 'Bennelong Point, Sydney NSW 2000',
    'studio': 'Bennelong Point, Sydney NSW 2000',
    'sydney opera house': 'Bennelong Point, Sydney NSW 2000',
    'sydney town hall': '483 George St, Sydney NSW 2000',
    'city recital hall': '2 Angel Pl, Sydney NSW 2000',
    "st james' church": "173 King St, Sydney NSW 2000",
    "st james'": "173 King St, Sydney NSW 2000",
    'st james church, king st': "173 King St, Sydney NSW 2000",
    'state theatre': '49 Market St, Sydney NSW 2000',
    'the concourse': '409 Victoria Ave, Chatswood NSW 2067',
    'verbrugghen hall': 'Sydney Conservatorium of Music, Macquarie St, Sydney NSW 2000',
    'customs house': '31 Alfred St, Sydney NSW 2000',
    'st leonards park': 'Miller St, North Sydney NSW 2060',
    'smith auditorium': 'Shore School, Blue St, North Sydney NSW 2060',
    'north sydney girls': '365 Pacific Hwy, Crows Nest NSW 2065',
    "st philip's church": '3 York St, Sydney NSW 2000',
}


# =============================================================================
# TIME
# =============================================================================

def _first_sunday(year: int, month: int) -> int:
    """Day-of-month of the first Sunday in the given month."""
    d = datetime(year, month, 1)
    return 1 + (6 - d.weekday()) % 7


def to_sydney_time(dt_aware: datetime) -> datetime:
    """
    Convert an aware datetime to naive Sydney local time.
    Uses zoneinfo when available; otherwise falls back to the actual
    Australian DST rule (AEDT from first Sunday of October to first
    Sunday of April).
    """
    if SYDNEY_TZ is not None:
        return dt_aware.astimezone(SYDNEY_TZ).replace(tzinfo=None)

    # Manual fallback: tentatively convert with standard time (UTC+10),
    # then check whether that local date falls inside the DST window.
    local = (dt_aware.astimezone(timezone.utc) + timedelta(hours=10)).replace(tzinfo=None)
    m, y = local.month, local.year
    in_dst = (
        m > 10 or m < 4
        or (m == 10 and local.day >= _first_sunday(y, 10))
        or (m == 4 and local.day < _first_sunday(y, 4))
    )
    return local + timedelta(hours=1) if in_dst else local


def sydney_to_utc(naive_sydney: datetime) -> datetime:
    """
    Inverse of to_sydney_time: naive Sydney wall-clock -> aware UTC.
    Used for calendar feeds, which emit UTC so no client has to resolve a
    TZID reference.
    """
    if SYDNEY_TZ is not None:
        return naive_sydney.replace(tzinfo=SYDNEY_TZ).astimezone(timezone.utc)

    m, y, d = naive_sydney.month, naive_sydney.year, naive_sydney.day
    in_dst = (
        m > 10 or m < 4
        or (m == 10 and d >= _first_sunday(y, 10))
        or (m == 4 and d < _first_sunday(y, 4))
    )
    offset = 11 if in_dst else 10
    return (naive_sydney - timedelta(hours=offset)).replace(tzinfo=timezone.utc)


def now_sydney() -> datetime:
    """
    Current Sydney wall-clock time, as a naive datetime.

    Never use datetime.now() for anything date-related: GitHub Actions
    runners are UTC, and a run at 18:45 UTC is already 05:45 the next day
    in Sydney. That would shift the "future events" cutoff by a full day.
    """
    return to_sydney_time(datetime.now(timezone.utc))


def today_start_sydney() -> datetime:
    """Midnight at the start of today, Sydney time."""
    return now_sydney().replace(hour=0, minute=0, second=0, microsecond=0)


# =============================================================================
# PARSING
# =============================================================================

def parse_iso_datetime(iso_str: str, assume_utc: bool = False) -> Optional[datetime]:
    """
    Parse an ISO 8601 datetime string and return naive Sydney local time.

    - Strings with an explicit offset (or Z) are converted to Sydney time.
    - Naive strings are returned as-is, unless assume_utc=True, in which
      case they are treated as UTC first. The Sydney Opera House embeds UTC
      times in its JSON-LD without any timezone marker.
    """
    if not iso_str:
        return None

    s = iso_str.strip().replace('Z', '+00:00')
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        clean = re.sub(r'\.\d+', '', iso_str.strip()).rstrip('Zz')
        clean = re.sub(r'[+-]\d{2}:?\d{2}$', '', clean)
        try:
            dt = datetime.strptime(clean[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None

    if dt.tzinfo is None:
        if assume_utc:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            return dt

    return to_sydney_time(dt)


def parse_date_flexible(date_str: str, time_str: str = None) -> Optional[datetime]:
    """Parse a date string (and optional time) across many observed formats."""
    if not date_str:
        return None

    date_str = date_str.strip()
    time_str = time_str.strip() if time_str else ""

    date_formats = [
        "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%d/%m/%Y", "%Y-%m-%d",
        "%A %d %B %Y", "%A, %d %B %Y", "%a %d %b %Y", "%d %B", "%d %b",
    ]
    time_formats = ["%I:%M %p", "%I:%M%p", "%H:%M", "%I %p", "%I%p"]

    parsed_date = None
    for fmt in date_formats:
        try:
            parsed_date = datetime.strptime(date_str, fmt)
            if parsed_date.year == 1900:
                today = now_sydney()
                parsed_date = parsed_date.replace(year=today.year)
                if parsed_date < today:
                    parsed_date = parsed_date.replace(year=today.year + 1)
            break
        except ValueError:
            continue

    if not parsed_date:
        return None

    if time_str:
        time_clean = re.sub(r'\s+', ' ', time_str.upper().strip()).replace('.', ':')
        for fmt in time_formats:
            try:
                parsed_time = datetime.strptime(time_clean, fmt)
                parsed_date = parsed_date.replace(hour=parsed_time.hour,
                                                  minute=parsed_time.minute)
                break
            except ValueError:
                continue

    return parsed_date


def extract_explicit_datetimes(text: str) -> List[datetime]:
    """
    Find all "Saturday, 08 August 2026 07:00 PM" style date+times in a blob
    of text. Deduplicated, order preserved.
    """
    results, seen = [], set()
    for m in EXPLICIT_DATETIME_PATTERN.finditer(text):
        day, month, year, hour, minute, ampm = m.groups()
        minute = minute or "00"
        dt = parse_date_flexible(f"{day} {month} {year}", f"{hour}:{minute} {ampm.upper()}")
        if dt and dt not in seen:
            seen.add(dt)
            results.append(dt)
    return results


def normalize_title(title: str) -> str:
    """
    Normalize a concert title for cross-source matching: lowercase,
    alphanumerics only, standalone years removed ("Last Night of the Proms
    2026" and "Last Night Of The Proms" must compare equal).
    """
    norm = re.sub(r'[^a-z0-9]+', ' ', title.lower())
    norm = re.sub(r'\b(?:19|20)\d{2}\b', '', norm)
    return re.sub(r'\s+', ' ', norm).strip()


# Venues outside Sydney, checked BEFORE the generic hall names below.
# Without this, "Snow Concert Hall, Canberra" substring-matches the bare key
# "concert hall" and gets handed the Sydney Opera House's street address -
# which the site displayed, and which structured data would publish to
# search engines as fact. City-level only: better a true coarse address than
# a precise invented one.
NON_SYDNEY_VENUES = {
    'newcastle city hall': 'Newcastle, NSW',
    'newcastle': 'Newcastle, NSW',
    'snow concert hall': 'Canberra, ACT',
    'canberra': 'Canberra, ACT',
    'llewellyn hall': 'Canberra, ACT',
    'wollongong': 'Wollongong, NSW',
    'katoomba': 'Katoomba, NSW',
    'bowral': 'Bowral, NSW',
}


def lookup_venue_address(venue_name: str, default: str = 'Sydney, NSW') -> str:
    """
    Map a venue name to an address.

    Non-Sydney venues are matched first, then Sydney venues longest-key-first
    so a specific name beats a generic one.
    """
    lowered = venue_name.lower()

    for key, addr in NON_SYDNEY_VENUES.items():
        if key in lowered:
            return addr

    for key in sorted(VENUE_ADDRESSES, key=len, reverse=True):
        if key in lowered:
            return VENUE_ADDRESSES[key]

    return default


# "409 Victoria Ave, Chatswood NSW 2067" -> ("Chatswood", "NSW")
_LOCALITY_RE = re.compile(r'([A-Za-z][A-Za-z\'\- ]+?)\s+(NSW|ACT|VIC|QLD|SA|WA|TAS|NT)\b')


def parse_locality(address: str):
    """
    Pull (locality, state) out of an address string, or (None, None) when it
    can't be determined. Callers must omit the fields rather than guess:
    asserting a wrong suburb in structured data is worse than omitting it.
    """
    if not address:
        return None, None
    match = _LOCALITY_RE.search(address)
    if match:
        return match.group(1).strip().split(",")[-1].strip(), match.group(2)
    if "," in address:
        left, right = address.rsplit(",", 1)
        right = right.strip()
        if right in ("NSW", "ACT", "VIC", "QLD", "SA", "WA", "TAS", "NT"):
            return left.strip().split(",")[-1].strip(), right
    return None, None


# =============================================================================
# DATA MODEL
# =============================================================================

@dataclass
class Performance:
    """A single performance at a single date and time."""
    performer: str
    title: str
    date: datetime            # naive, Sydney local
    venue_name: str
    venue_address: str
    url: str
    source: str
    time_confirmed: bool = True
    works: List[dict] = field(default_factory=list)   # [{"composer", "work"}] as published
    format_hints: List[str] = field(default_factory=list)  # e.g. ["opera"] from a source genre

    # Populated by classify()
    composers: List[str] = field(default_factory=list)
    metro: Optional[dict] = None     # {"station", "minutes", "on_line"} for listed venues
    display_title: str = ""
    performer_group: str = ""
    programme: Optional[str] = None
    venue_group: str = ""
    access: str = "public"
    formats: List[str] = field(default_factory=list)
    region: str = "sydney"
    needs_review: bool = False
    classified_by: str = "default"
    stale: bool = False
    ordinal: int = 0          # nth performance of this concert on this day

    @property
    def is_matinee(self) -> bool:
        """
        Before 5pm. Deliberately independent of `access`: a 10am schools
        concert is still a matinee, it just isn't bookable by the public.
        Events with no confirmed time are never matinees - we don't guess.
        """
        if not self.time_confirmed:
            return False
        if self.date.hour == 0 and self.date.minute == 0:
            return False
        return self.date.hour < MATINEE_CUTOFF_HOUR

    @property
    def time_known(self) -> bool:
        return self.time_confirmed and not (self.date.hour == 0 and self.date.minute == 0)

    @property
    def time_str(self) -> str:
        if not self.time_known:
            return "Time TBA"
        return self.date.strftime("%I:%M %p").lstrip("0")

    @property
    def date_str(self) -> str:
        return self.date.strftime("%A, %d %B %Y")

    @property
    def sort_key(self) -> int:
        """
        Sortable integer. Unknown times sort to the end of their own day,
        so a TBA event never jumps ahead of a scheduled morning concert.
        """
        day = int(self.date.strftime("%Y%m%d"))
        minute = self.date.hour * 100 + self.date.minute if self.time_known else 9999
        return day * 10000 + minute

    def event_id(self) -> str:
        """
        Stable identifier for calendar UIDs.

        The clock time is excluded so that correcting 2:00pm to 2:30pm
        updates a subscriber's existing entry instead of leaving an orphan
        beside a new one. But a matinee and an evening show of the same
        concert on the same day are genuinely different performances, and
        sharing a UID would make calendar clients silently keep only one -
        losing exactly the matinee this site exists to surface. `ordinal`
        (assigned by assign_ordinals) separates them while staying stable
        under a time change.
        """
        venue_norm = re.sub(r'[^a-z0-9]+', ' ', self.venue_name.lower()).strip()
        raw = (f"{normalize_title(self.title)}|{self.date.strftime('%Y-%m-%d')}"
               f"|{venue_norm}|{self.ordinal}")
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]

    def unique_key(self) -> str:
        """
        Deduplication key. Uses the RAW title on purpose - stripping the
        "For Schools: " prefix here would collide a 10am schools show with
        an 8pm public performance of the same programme and silently drop
        one of them.
        """
        venue_norm = re.sub(r'[^a-z0-9]+', ' ', self.venue_name.lower()).strip()
        return f"{normalize_title(self.title)}|{self.date.strftime('%Y-%m-%d %H:%M')}|{venue_norm}"


# =============================================================================
# DEDUPLICATION
# =============================================================================

def deduplicate_performances(performances: List[Performance]) -> List[Performance]:
    """Remove exact duplicates, keeping the first occurrence."""
    seen, unique = set(), []
    for perf in performances:
        key = perf.unique_key()
        if key not in seen:
            seen.add(key)
            unique.append(perf)
    return unique


def suppress_unconfirmed_duplicates(performances: List[Performance]) -> List[Performance]:
    """
    Drop "Time TBA" entries when another source has the same concert on the
    same day with a confirmed time. The Willoughby Symphony site often omits
    times that The Concourse publishes exactly; the timed entry should win.

    The two sources word titles differently: Willoughby's own "Fate" is The
    Concourse's "Willoughby Symphony Orchestra 2027 – Fate". An exact title
    match missed every such pair and listed each concert twice. So at the
    same venue on the same day, a TBA entry is a duplicate when every word
    of its title appears in a timed entry's title. Different concerts on one
    day ("Firebird for Families" beside "Carmina Burana") still both stand.
    """
    def day_venue(perf: Performance) -> str:
        venue_norm = re.sub(r'[^a-z0-9]+', ' ', perf.venue_name.lower()).strip()
        return f"{perf.date.strftime('%Y-%m-%d')}|{venue_norm}"

    timed: Dict[str, List[Tuple[str, set]]] = {}
    for p in performances:
        if p.time_known:
            timed.setdefault(day_venue(p), []).append(
                (normalize_title(p.title), _title_tokens(p.title)))

    def has_timed_twin(perf: Performance) -> bool:
        exact, mine = normalize_title(perf.title), _title_tokens(perf.title)
        return any(exact == t_exact or (mine and mine <= t_tokens)
                   for t_exact, t_tokens in timed.get(day_venue(perf), []))

    return [p for p in performances if p.time_known or not has_timed_twin(p)]


_TITLE_FILLER = {"the", "a", "an", "of", "and", "in", "with", "by", "ft", "feat",
                 "featuring", "presents", "presented", "concert", "live"}


def _title_tokens(title: str) -> set:
    return {w for w in normalize_title(title).split() if w not in _TITLE_FILLER}


def suppress_aggregator_duplicates(performances: List[Performance],
                                   aggregators: List[str]) -> List[Performance]:
    """
    Drop an aggregator's copy of a concert another source already has.

    Organisers submit to aggregators by hand, so venue names and even
    streets differ ("Chatswood Ave" for The Concourse, 409 Victoria Ave) and
    the exact-key dedup cannot see the match. Instead: same start minute and
    mostly the same title words. Two aggregator listings at one venue and
    minute are one concert submitted twice; the first is kept.
    """
    primary = [p for p in performances if p.source not in aggregators and p.time_known]
    by_start: Dict[datetime, List[set]] = {}
    for p in primary:
        by_start.setdefault(p.date, []).append(_title_tokens(p.title))

    kept, seen_slots = [], set()
    for p in performances:
        if p.source not in aggregators or not p.time_known:
            kept.append(p)
            continue
        mine = _title_tokens(p.title)
        if any(mine and theirs and len(mine & theirs) / min(len(mine), len(theirs)) >= 0.6
               for theirs in by_start.get(p.date, [])):
            continue
        slot = (p.date, re.sub(r'[^a-z0-9]+', ' ', p.venue_name.lower()).strip())
        if slot in seen_slots:
            continue
        seen_slots.add(slot)
        kept.append(p)
    return kept


def assign_ordinals(performances: List[Performance]) -> List[Performance]:
    """
    Number the performances of the same concert on the same day, earliest
    first, so each gets a distinct but stable calendar UID. Must run before
    classify(), which resolves manual overrides by event id.
    """
    buckets: Dict[str, List[Performance]] = {}
    for perf in performances:
        venue_norm = re.sub(r'[^a-z0-9]+', ' ', perf.venue_name.lower()).strip()
        key = f"{normalize_title(perf.title)}|{perf.date.strftime('%Y-%m-%d')}|{venue_norm}"
        buckets.setdefault(key, []).append(perf)

    for group in buckets.values():
        for index, perf in enumerate(sorted(group, key=lambda p: p.sort_key)):
            perf.ordinal = index
    return performances


def sort_performances(performances: List[Performance]) -> List[Performance]:
    """
    Chronological, with a total ordering. The tiebreakers matter: without
    them, set iteration reorders equal-time events between runs and every
    daily commit shows a scrambled diff.
    """
    return sorted(performances,
                  key=lambda p: (p.sort_key, p.title.casefold(), p.venue_name, p.url))


# =============================================================================
# CLASSIFICATION
# =============================================================================

def _matches_any(text: str, patterns: List[str]) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def _map_group(value: str, groups: Dict[str, List[str]], default: str) -> str:
    """
    Map a messy real-world name onto a display group via alias lists.

    Longest alias first, as in lookup_venue_address(): "The Concourse Concert
    Hall" contains the Opera House alias "concert hall", and checking groups
    in file order filed every Chatswood concert under the Opera House.
    """
    lowered = value.lower().strip()
    pairs = [(alias, label) for label, aliases in groups.items() for alias in aliases]
    for alias, label in sorted(pairs, key=lambda p: len(p[0]), reverse=True):
        if alias in lowered:
            return label
    return default


# =============================================================================
# COMPOSERS
# =============================================================================
# Two routes in. Sydney Symphony event pages publish a structured programme,
# which is authoritative. Everything else falls back to spotting composer
# names (or signature works) in the title. A concert with neither shows no
# composers - like times, they are never guessed beyond what is published.

def fold(text: str) -> str:
    """Lowercase, accent-free, straight-quoted: 'Dvořák’s' -> "dvorak's"."""
    text = unicodedata.normalize("NFKD", text.replace("’", "'"))
    return "".join(c for c in text if not unicodedata.combining(c)).lower().strip()


def _tidy_case(name: str) -> str:
    """
    SSO sets surnames in capitals ('Dobrinka TABAKOVA'); restore them, but
    leave initials alone ('HK GRUBER' -> 'HK Gruber', not 'Hk').
    """
    def fix(w):
        if not w.isupper() or len(w) <= 2 or not re.search(r"[AEIOUY]", w):
            return w
        return w.title()
    return " ".join(fix(w) for w in name.split())


def canonical_composer(raw: str, config: dict) -> Optional[str]:
    """
    Map a published composer credit onto one display name.

    A bare capitalised surname ('BEETHOVEN', 'JS BACH') is looked up as an
    alias. A credit with a given name ('Fanny MENDELSSOHN') must match an
    alias in full - otherwise it would be folded into her brother.
    """
    name = re.split(r"\s+(?:arr\b|orch\b|trans\b)\.?|[(,/]", raw.replace("’", "'"),
                    flags=re.I)[0]
    name = re.sub(r"\s+", " ", name).strip(" .-")
    if not name or fold(name) in config.get("composer_skip", []):
        return None

    key = fold(name)
    composers = config.get("composers", {})
    for display, aliases in composers.items():
        if key == fold(display) or key in aliases:
            return display
    # A bare surname ('Pärt', 'BARBER') belongs to the one listed composer
    # with that surname; if two share it ('Williams'), it stays as written.
    if " " not in key:
        same = [d for d in composers if fold(d).split()[-1] == key]
        if len(same) == 1:
            return same[0]
    return _tidy_case(name)


def composers_from_title(title: str, config: dict) -> List[str]:
    """Composers named in a title, or implied by a signature work in it."""
    text = fold(title)
    for pattern in config.get("composer_title_ignore", []):
        text = re.sub(pattern, " ", text)

    found = []   # (start, end, name), so the order follows the title
    for display, aliases in config.get("composers", {}).items():
        for alias in [fold(display)] + aliases:
            m = re.search(r"(?<![\w-])" + re.escape(alias) + r"(?![\w-])", text)
            if m:
                found.append((m.start(), m.end(), display))
                break
    for pattern, display in config.get("composer_title_works", {}).items():
        m = re.search(pattern, text)
        if m:
            found.append((m.start(), m.end(), display))

    # 'Richard Strauss' also contains 'strauss'; keep only the longer credit.
    kept = [f for f in found
            if not any(o is not f and o[0] <= f[0] and f[1] <= o[1]
                       and (o[1] - o[0]) > (f[1] - f[0]) for o in found)]
    return _unique([name for _, _, name in sorted(kept)])


def _unique(names: List[str]) -> List[str]:
    seen, out = set(), []
    for n in names:
        if fold(n) not in seen:
            seen.add(fold(n))
            out.append(n)
    return out


def assign_composers(perf: Performance, config: dict) -> None:
    """Canonicalise published works, or fall back to the title."""
    works = []
    for w in perf.works:
        # Medley concerts ('Disney in Concert') put show titles in the
        # composer slot with no work beneath - an entry without a work is not
        # a composer credit, so it is dropped rather than shown as one.
        work = re.sub(r"\s+", " ", w.get("work", ""))
        work = re.sub(r"\s*\b(?:world|australian|sydney|nsw)\s+premiere\b",
                      "", work, flags=re.I)
        work = re.sub(r"\(\s*\)", "", work).strip(" *")    # '(WORLD PREMIERE)' leaves '()'
        name = canonical_composer(w.get("composer", ""), config)
        if name and work:
            works.append({"composer": name, "work": work})
    perf.works = works
    perf.composers = (_unique([w["composer"] for w in works]) if works
                      else composers_from_title(perf.title, config))


def assign_metro(perf: Performance, config: dict) -> None:
    """
    Nearest Metro station and walk for venues in config["metro"]. Only
    listed venues are tagged: an unknown venue is never assumed to be near
    the line. Longest match first, as with venue groups.
    """
    metro = config.get("metro", {})
    text = fold(f"{perf.venue_name} {perf.venue_address}")
    pairs = [(m, v) for v in metro.get("venues", []) for m in v.get("match", [])]
    for match, venue in sorted(pairs, key=lambda p: len(p[0]), reverse=True):
        if match in text:
            perf.metro = {
                "station": venue["station"],
                "minutes": venue["minutes"],
                "on_line": bool(venue.get("include"))
                           or venue["minutes"] <= metro.get("max_walk_minutes", 15),
            }
            return
    perf.metro = None


def classify(perf: Performance, config: dict) -> Performance:
    """Assign access, formats, region, groups and review flag. Mutates in place."""
    raw = perf.title
    lowered = raw.lower()

    # --- access: single-valued, first match by priority
    perf.access = config.get("access_default", "public")
    perf.classified_by = "default"
    for rule in sorted(config.get("access_rules", []), key=lambda r: r.get("priority", 100)):
        prefixes = rule.get("title_prefixes", [])
        if any(lowered.startswith(p) for p in prefixes) or \
           _matches_any(raw, rule.get("title_patterns", [])):
            perf.access = rule["id"]
            perf.classified_by = "keyword"
            break

    # --- display title: strip the access prefix for readability only
    perf.display_title = raw
    for rule in config.get("access_rules", []):
        for prefix in rule.get("title_prefixes", []):
            if lowered.startswith(prefix):
                perf.display_title = raw[len(prefix):].strip()
                break

    # --- needs_review: a restricted-sounding title that no access rule caught
    perf.needs_review = (
        perf.access == config.get("access_default", "public")
        and _matches_any(raw, config.get("needs_review_patterns", []))
    )

    # --- formats: multi-valued, all matches apply
    # A source's own genre (the Opera House's opera listing) counts as a
    # match; titles rarely say "opera".
    perf.formats = [r["id"] for r in config.get("format_rules", [])
                    if _matches_any(raw, r.get("title_patterns", []))
                    or r["id"] in perf.format_hints]
    if not perf.formats:
        perf.formats = [config.get("format_default", "concert")]

    # --- performer: separate programme strands from real ensembles
    other = config.get("performer_other_label", "Other / various")
    programme_labels = config.get("programme_labels", [])
    non_performers = config.get("non_performers", [])

    if perf.performer in programme_labels:
        perf.programme = perf.performer
        perf.performer_group = other
    elif perf.performer in non_performers:
        perf.programme = None
        perf.performer_group = other
    else:
        perf.programme = None
        perf.performer_group = _map_group(
            perf.performer, config.get("performer_groups", {}), other)

    # --- venue grouping
    perf.venue_group = _map_group(
        perf.venue_name, config.get("venue_groups", {}),
        config.get("venue_other_label", "Other venues"))

    # --- region: venue name first, address second. lookup_venue_address()
    # defaults unknown venues to "Sydney, NSW", so the address alone lies.
    haystack = f"{perf.venue_name} {perf.venue_address}".lower()
    perf.region = ("outside" if _matches_any(haystack, config.get("outside_sydney_patterns", []))
                   else "sydney")

    assign_composers(perf, config)
    assign_metro(perf, config)

    # --- manual overrides win over everything
    overrides = config.get("overrides", {})
    ov = overrides.get(perf.event_id()) or overrides.get(perf.url)
    if ov:
        for attr in ("access", "formats", "needs_review", "performer_group", "region"):
            if attr in ov:
                setattr(perf, attr, ov[attr])
        perf.classified_by = "override"

    return perf


def daypart_of(perf: Performance, config: dict) -> str:
    """Which time-of-day band this performance falls into."""
    if not perf.time_known:
        return "tba"
    hour = perf.date.hour
    for band in config.get("dayparts", []):
        if band["from"] <= hour < band["to"]:
            return band["id"]
    return "evening"


# =============================================================================
# OUTPUT: events.json
# =============================================================================

def build_item(perf: Performance, config: dict) -> dict:
    """Serialise one performance for the frontend."""
    utc = sydney_to_utc(perf.date) if perf.time_known else None
    return {
        "id": perf.event_id(),
        "title": perf.display_title or perf.title,
        "raw_title": perf.title,
        "performer": perf.performer,
        "performer_group": perf.performer_group,
        "programme": perf.programme,
        "composers": perf.composers,
        "works": perf.works,
        "venue_name": perf.venue_name,
        "venue_group": perf.venue_group,
        "venue_address": perf.venue_address,
        "region": perf.region,
        "metro": perf.metro,
        "url": perf.url,
        "source": perf.source,
        "date": perf.date.strftime("%Y-%m-%d"),
        "time": perf.date.strftime("%H:%M") if perf.time_known else None,
        "start_utc": utc.strftime("%Y%m%dT%H%M%SZ") if utc else None,
        "time_confirmed": perf.time_known,
        "sort_key": perf.sort_key,
        "date_string": perf.date_str,
        "time_string": perf.time_str,
        "month_key": perf.date.strftime("%Y-%m"),
        "month_label": perf.date.strftime("%B %Y"),
        "weekday": perf.date.weekday(),          # 0 = Monday
        "is_weekend": perf.date.weekday() >= 5,
        "is_matinee": perf.is_matinee,
        "daypart": daypart_of(perf, config),
        "access": perf.access,
        "formats": perf.formats,
        "needs_review": perf.needs_review,
        "classified_by": perf.classified_by,
        "stale": perf.stale,
    }


def build_facets(items: List[dict], config: dict) -> dict:
    """
    Facet lists with labels and defaults, so index.html can build every
    filter group from data rather than duplicating definitions in JS.
    """
    def ordered_unique(values, other_label=None):
        seen = [v for v in sorted(set(values)) if v != other_label]
        if other_label and any(v == other_label for v in values):
            seen.append(other_label)   # "Other" always sorts last
        return seen

    access_facets = [{"id": config.get("access_default", "public"),
                      "label": config.get("access_public_label", "Publicly bookable"),
                      "default_on": True}]
    for rule in sorted(config.get("access_rules", []), key=lambda r: r.get("priority", 100)):
        access_facets.append({"id": rule["id"], "label": rule["label"],
                              "default_on": rule.get("default_on", False)})

    format_facets = [{"id": config.get("format_default", "concert"),
                      "label": config.get("format_default_label", "Concert"),
                      "default_on": True}]
    for rule in config.get("format_rules", []):
        format_facets.append({"id": rule["id"], "label": rule["label"],
                              "default_on": rule.get("default_on", True)})

    daypart_facets = [{"id": b["id"], "label": b["label"],
                       "default_on": True, "matinee": b["to"] <= MATINEE_CUTOFF_HOUR}
                      for b in config.get("dayparts", [])]
    daypart_facets.append({"id": "tba",
                           "label": config.get("daypart_tba_label", "Time TBA"),
                           "default_on": True, "matinee": False})

    weekday_labels = ["Monday", "Tuesday", "Wednesday", "Thursday",
                      "Friday", "Saturday", "Sunday"]

    return {
        "dayparts": daypart_facets,
        "access": access_facets,
        "formats": format_facets,
        "weekdays": [{"id": str(i), "label": lbl, "default_on": True,
                      "weekend": i >= 5} for i, lbl in enumerate(weekday_labels)],
        "performers": ordered_unique([i["performer_group"] for i in items],
                                     config.get("performer_other_label")),
        "venues": ordered_unique([i["venue_group"] for i in items],
                                 config.get("venue_other_label")),
        # By surname, so 'Dobrinka Tabakova' files under T beside 'Tchaikovsky'.
        "composers": sorted({c for i in items for c in i["composers"]},
                            key=lambda c: (fold(c.split()[-1]), fold(c))),
        "regions": [{"id": "sydney", "label": "Greater Sydney", "default_on": True},
                    {"id": "outside", "label": "Outside Sydney", "default_on": False}],
        "metro": [{"id": "metro", "default_on": True,
                   "label": "Near a Metro station (Tallawong to Central)"},
                  {"id": "elsewhere", "label": "Elsewhere", "default_on": True}],
        "sources": sorted(set(i["source"] for i in items)),
    }


# Fields that define whether an event has genuinely changed. Volatile
# bookkeeping (stale flags, timestamps) is excluded on purpose.
_CHANGE_FIELDS = ("title", "date", "time", "venue_name", "venue_address",
                  "url", "access", "formats", "performer", "source")

# Bump whenever the .ics output for an event changes shape without the event
# data changing (description wording, escaping, new properties). Calendar
# clients only rewrite cached events whose DTSTAMP/LAST-MODIFIED/SEQUENCE
# moved, so a format fix without a bump never reaches existing subscribers.
# v2: fixed double-escaped newlines that broke every booking link (Oct 2026).
FEED_FORMAT = 2


def stamp_changes(items: List[dict], previous_items: List[dict]) -> List[dict]:
    """
    Give each event a `last_changed` timestamp that only moves when the event
    itself moves.

    Calendar feeds put this in DTSTAMP. Regenerating DTSTAMP on every build
    instead would rewrite every line of every .ics file daily - hundreds of
    kilobytes of git churn a day, and a diff nobody can read - while also
    misrepresenting what DTSTAMP means in RFC 5545.
    """
    prev = {i["id"]: i for i in previous_items}
    now = now_sydney().isoformat(timespec="seconds")

    for item in items:
        old = prev.get(item["id"])
        unchanged = (old
                     and old.get("feed_format") == FEED_FORMAT
                     and all(old.get(f) == item.get(f) for f in _CHANGE_FIELDS))
        if unchanged and old.get("last_changed"):
            item["last_changed"] = old["last_changed"]
            item["first_seen"] = old.get("first_seen", old["last_changed"])
            item["sequence"] = old.get("sequence", 0)
        else:
            item["last_changed"] = now
            item["first_seen"] = (old or {}).get("first_seen", now)
            # A previously published event with no stored sequence was
            # implicitly 0 to subscribers, so any change must go to >= 1.
            item["sequence"] = old.get("sequence", 0) + 1 if old else 0
        item["feed_format"] = FEED_FORMAT
    return items


def build_payload(performances: List[Performance], sources: List[dict],
                  config: dict, previous_items: List[dict] = None) -> dict:
    """Assemble the full events.json structure."""
    items = [build_item(p, config) for p in performances]
    stamp_changes(items, previous_items or [])
    public = [i for i in items if i["access"] == "public"]
    return {
        "schema": SCHEMA_VERSION,
        "generated_at": now_sydney().isoformat(timespec="seconds"),
        "generated_date": now_sydney().strftime("%Y-%m-%d"),
        "timezone": "Australia/Sydney",
        "counts": {
            "total": len(items),
            "public": len(public),
            "matinee": sum(1 for i in items if i["is_matinee"]),
            "public_matinee": sum(1 for i in public if i["is_matinee"]),
            "tba": sum(1 for i in items if not i["time_confirmed"]),
            "needs_review": sum(1 for i in items if i["needs_review"]),
            "stale": sum(1 for i in items if i["stale"]),
        },
        "facets": build_facets(items, config),
        "sources": sources,
        "items": items,
    }


JSONLD_START = "<!-- GENERATED:SEO:START - rebuilt by fetch_events.py, do not edit by hand -->"
JSONLD_END = "<!-- GENERATED:SEO:END -->"


def inject_seo_block(index_path, items: List[dict], config: dict) -> int:
    """
    Rewrite the generated <head> block in index.html: canonical link plus
    schema.org markup.

    The markup is baked into the served HTML rather than injected by the
    page's JavaScript. Crawlers do execute JS, but structured data present
    in the initial response is indexed far more reliably - and this page
    renders from a fetch(), so a JS-injected block would only appear on a
    second pass.

    Returns the number of events marked up.
    """
    html = index_path.read_text(encoding="utf-8")
    site = config.get("site_url", "").rstrip("/") + "/"
    jsonld = build_jsonld(items, config)
    marked = json.loads(jsonld)["@graph"]

    block = (
        f'{JSONLD_START}\n'
        f'<link rel="canonical" href="{site}">\n'
        f'<script type="application/ld+json">\n{jsonld}\n</script>\n'
        f'{JSONLD_END}'
    )

    pattern = re.compile(re.escape(JSONLD_START) + r".*?" + re.escape(JSONLD_END), re.S)
    if pattern.search(html):
        html = pattern.sub(lambda _: block, html)
    else:
        # First run: insert just before </head>
        html = html.replace("</head>", block + "\n</head>", 1)

    index_path.write_text(html, encoding="utf-8", newline="")
    return len(marked)


def write_sitemap(path, config: dict, lastmod: str) -> None:
    site = config.get("site_url", "").rstrip("/") + "/"
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
           f' <url>\n  <loc>{site}</loc>\n  <lastmod>{lastmod}</lastmod>\n'
           '  <changefreq>daily</changefreq>\n  <priority>1.0</priority>\n </url>\n'
           '</urlset>\n')
    path.write_text(xml, encoding="utf-8", newline="")


def write_robots(path, config: dict) -> None:
    site = config.get("site_url", "").rstrip("/") + "/"
    path.write_text(
        "User-agent: *\n"
        "Allow: /\n"
        "\n"
        f"Sitemap: {site}sitemap.xml\n",
        encoding="utf-8", newline="")


def write_events_json(payload: dict, path) -> None:
    """Write events.json with a readable, reviewable daily diff."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1, ensure_ascii=False)
        f.write("\n")


# =============================================================================
# OUTPUT: .ics calendar feeds
# =============================================================================

def ics_escape(text: str) -> str:
    """Escape per RFC 5545: backslash, semicolon, comma, newline."""
    return (str(text).replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def ics_fold(line: str) -> str:
    """
    Fold to 75 OCTETS per RFC 5545, not 75 characters.

    Folding by character count corrupts multi-byte sequences, and this data
    is full of them - curly apostrophes in "St James' King St", en-dashes in
    scraped titles, and names like Dvorak and Hakan Hardenberger.
    """
    if len(line.encode("utf-8")) <= 75:
        return line

    chunks, current, size = [], "", 0
    budget = 75          # first line may use all 75 octets
    for ch in line:
        n = len(ch.encode("utf-8"))
        if size + n > budget:
            chunks.append(current)
            current, size = ch, n
            budget = 74  # continuation lines spend one octet on the leading space
        else:
            current += ch
            size += n
    chunks.append(current)
    return "\r\n ".join(chunks)


def build_ics(items: List[dict], name: str, config: dict) -> str:
    """
    Build a calendar feed.

    Times are emitted in UTC rather than as a TZID reference: a TZID needs
    an embedded VTIMEZONE block to be RFC-compliant, and clients that can't
    resolve the identifier render the wrong time.
    """
    duration = timedelta(minutes=config.get("default_duration_minutes", 120))

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Sydney Matinee Finder//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{ics_escape(name)}",
        "X-WR-TIMEZONE:Australia/Sydney",
        "X-PUBLISHED-TTL:P1D",
        "REFRESH-INTERVAL;VALUE=DURATION:P1D",
    ]

    fallback_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    for item in items:
        if not item.get("start_utc"):
            continue

        # DTSTAMP tracks when this event last changed, not when the file was
        # built, so an unchanged feed is byte-identical between runs.
        if item.get("last_changed"):
            stamp = sydney_to_utc(
                datetime.fromisoformat(item["last_changed"])
            ).strftime("%Y%m%dT%H%M%SZ")
        else:
            stamp = fallback_stamp
        start = datetime.strptime(item["start_utc"], "%Y%m%dT%H%M%SZ")
        end = start + duration

        summary = item["title"]
        group = item.get("performer_group")
        if group and group != "Other / various" and fold(group) not in fold(item["title"]):
            summary = f"{item['title']} - {group}"

        # Real newlines here - ics_escape converts them to the RFC's \n
        # exactly once. Writing pre-escaped "\n" text instead gets the
        # backslash escaped AGAIN, so clients show literal "\n" and Google's
        # link detector swallows "\nListing" into the booking URL -> 404.
        description = (
            f"{item.get('performer', '')}\n"
            f"Venue: {item.get('venue_name', '')}\n"
            f"Confirm details and book: {item.get('url', '')}\n"
            f"Listing source: {item.get('source', '')}. "
            f"Times and availability change - always confirm with the venue."
        )

        lines += [
            "BEGIN:VEVENT",
            f"UID:{item['id']}@matinee-finder",
            f"DTSTAMP:{stamp}",
            # LAST-MODIFIED and SEQUENCE are what clients actually check
            # before overwriting a cached event; DTSTAMP alone is not enough.
            f"LAST-MODIFIED:{stamp}",
            f"SEQUENCE:{item.get('sequence', 0)}",
            f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}",
            f"DTEND:{end.strftime('%Y%m%dT%H%M%SZ')}",
            f"SUMMARY:{ics_escape(summary)}",
            f"LOCATION:{ics_escape(item.get('venue_name', '') + ', ' + item.get('venue_address', ''))}",
            f"DESCRIPTION:{ics_escape(description)}",
            f"URL:{item.get('url', '')}",
            f"CATEGORIES:{ics_escape(','.join(item.get('formats', [])))}",
            "TRANSP:TRANSPARENT",
            "STATUS:CONFIRMED",
            "END:VEVENT",
        ]

    lines.append("END:VCALENDAR")
    return "\r\n".join(ics_fold(l) for l in lines) + "\r\n"


def feed_definitions(config: dict) -> List[dict]:
    """
    The published feeds. Each URL is a permanent contract with subscribers,
    so add sparingly and never rename.
    """
    return [
        {"file": "all.ics", "name": "Sydney Classical - All Concerts",
         "filter": lambda i: True},
        {"file": "matinees.ics", "name": "Sydney Classical - Matinees",
         "filter": lambda i: i["is_matinee"]},
        {"file": "weekend-matinees.ics", "name": "Sydney Classical - Weekend Matinees",
         "filter": lambda i: i["is_matinee"] and i["is_weekend"]},
    ]


# =============================================================================
# OUTPUT: schema.org structured data
# =============================================================================

def eligible_for_jsonld(item: dict) -> bool:
    """
    Which events get structured data.

    Only events a reader could actually attend: schools-only performances
    and participation workshops are excluded, because marking them up as
    public events would advertise something nobody can book. Events with no
    confirmed time are excluded since startDate is a required field, and
    carried-over stale events are excluded because we can't currently
    confirm them against the source.

    Region is deliberately NOT filtered: those events are on the page (one
    checkbox away), and Google's guidelines require markup to describe
    content the page actually shows.
    """
    return (item.get("time_confirmed")
            and item.get("access") == "public"
            and not item.get("stale"))


def local_iso_with_offset(item: dict) -> Optional[str]:
    """
    "2026-08-09T14:00:00+10:00" - local wall-clock plus the real offset.

    Preferred over a bare UTC stamp for schema.org: it states the local
    start time a reader would turn up for, and carries the offset so the
    instant is still unambiguous across the daylight-saving boundary.
    """
    if not item.get("time") or not item.get("start_utc"):
        return None
    local = datetime.fromisoformat(f"{item['date']}T{item['time']}:00")
    utc = datetime.strptime(item["start_utc"], "%Y%m%dT%H%M%SZ")
    offset = local - utc
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    hours, remainder = divmod(abs(total), 3600)
    return f"{local.isoformat()}{sign}{hours:02d}:{remainder // 60:02d}"


def address_node(address: str) -> dict:
    """
    schema.org PostalAddress, omitting anything we can't stand behind.

    Locality and region are derived from the address rather than assumed to
    be Sydney/NSW - some listings are in Newcastle and Canberra.
    """
    locality, state = parse_locality(address)
    node = {"@type": "PostalAddress", "addressCountry": "AU"}
    # Only claim streetAddress when it really is one. City-level fallbacks
    # like "Newcastle, NSW" are a locality, not a street.
    if address and re.search(r'\d|\b(st|street|ave|avenue|rd|road|pl|place|point|hwy|highway)\b',
                             address, re.IGNORECASE):
        node["streetAddress"] = address
    if locality:
        node["addressLocality"] = locality
    if state:
        node["addressRegion"] = state
    return node


def build_jsonld(items: List[dict], config: dict) -> str:
    """
    schema.org MusicEvent markup for the listing page.

    Deliberately conservative: no price, availability or description is
    emitted, because this project doesn't scrape those and inventing them
    would be worse than omitting them. Every event points at the venue's own
    page as its canonical URL - this site is a directory, not the authority.
    """
    duration = timedelta(minutes=config.get("default_duration_minutes", 120))
    events = []

    for item in items:
        if not eligible_for_jsonld(item):
            continue
        start = local_iso_with_offset(item)
        if not start:
            continue

        local = datetime.fromisoformat(f"{item['date']}T{item['time']}:00")
        end_item = dict(item, time=(local + duration).strftime("%H:%M"),
                        date=(local + duration).strftime("%Y-%m-%d"))
        end_utc = datetime.strptime(item["start_utc"], "%Y%m%dT%H%M%SZ") + duration
        end_item["start_utc"] = end_utc.strftime("%Y%m%dT%H%M%SZ")
        end = local_iso_with_offset(end_item)

        node = {
            "@type": "MusicEvent",
            "name": item["title"],
            "startDate": start,
            "eventStatus": "https://schema.org/EventScheduled",
            "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
            "location": {
                "@type": "Place",
                "name": item["venue_name"],
                "address": address_node(item.get("venue_address", "")),
            },
            "url": item["url"],
        }
        if end:
            node["endDate"] = end
        performer = item.get("performer_group") or item.get("performer")
        if performer and performer != config.get("performer_other_label"):
            node["performer"] = {"@type": "PerformingGroup", "name": performer}
        events.append(node)

    return json.dumps({"@context": "https://schema.org", "@graph": events},
                      indent=1, ensure_ascii=False)


def eligible_for_feeds(item: dict) -> bool:
    """
    Only publicly bookable, time-confirmed, Sydney events reach a calendar.
    A vague date must never land in someone's diary.
    """
    return (item.get("time_confirmed")
            and item.get("access") == "public"
            and item.get("region") == "sydney"
            and not item.get("stale"))


# =============================================================================
# SANITY
# =============================================================================

def sanity_check(items: List[dict], previous_path, config: dict) -> bool:
    """
    Refuse to overwrite good data with a collapsed dataset.

    Returning False means the caller writes nothing and exits non-zero, so
    the workflow goes red and emails rather than silently publishing a
    blank page.
    """
    import os
    if not os.path.exists(previous_path):
        return len(items) > 0
    try:
        with open(previous_path, encoding="utf-8") as f:
            prev = len(json.load(f).get("items", []))
    except (ValueError, OSError):
        return len(items) > 0

    ratio = config.get("global_sanity_ratio", 0.7)
    if prev >= 20 and len(items) < ratio * prev:
        print(f"  SANITY FAIL: item count collapsed {prev} -> {len(items)}. "
              "Site markup may have changed. Keeping existing data.")
        return False
    return True


def load_config(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)
