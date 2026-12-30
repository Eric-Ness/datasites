"""roll-calls: every recorded vote of the US House (1990 on) and Senate (1989 on), member by member, from the
chambers' own public-domain records.

Sources:
- House: the Clerk's roll-call XML, https://clerk.house.gov/evs/<year>/roll<NNN>.xml, one file per vote,
  numbered from 1 each year. From 2003 each legislator carries its Bioguide ID (name-id); before that only a
  name, party and state.
- Senate: the Senate's LIS XML, https://www.senate.gov/legislative/LIS/roll_call_votes/vote<C><S>/
  vote_<C>_<S>_<NNNNN>.xml, one file per vote, listed by https://www.senate.gov/legislative/LIS/
  roll_call_lists/vote_menu_<C>_<S>.xml. Each senator carries an LIS member ID.
- Member IDs: unitedstates/congress-legislators (CC0), whose Bioguide IDs, LIS IDs and terms let every
  vote name a member. Senate votes map LIS IDs to Bioguide IDs exactly. House votes before 2003 are matched by
  surname, state and the dates of House terms; a member gets an ID only when exactly one fits, otherwise the
  ID is left empty and the name, party and state are kept as the Clerk printed them.

Published files (kind: files):
    index.json                                   what is covered, per chamber and Congress
    <chamber>/<congress>/index.json              every vote of that Congress: date, question, result, totals
    <chamber>/<congress>/<session>/<NNNN>.json   one vote, with every member's position
    <chamber>/<congress>/member-votes.csv        one row per member per vote, for bulk use

Every vote file is written once and kept. collect() lists the published version's files (ctx.previous_files)
and fetches only votes it doesn't have yet: the newest first, then older Congresses, the two chambers side by
side, each up to PER_RUN votes and all within FETCH_BUDGET_S, so the history since 1989 fills in over a few
weeks of daily runs and each run stays short; a chamber that answers 403 or 429 is left alone for the rest of
the run. The newest
REFRESH_RECENT votes of each chamber are fetched again every run, in case a record is corrected soon after.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any

import httpx

from datasites_core.outputs import Kept

HOUSE = "https://clerk.house.gov/evs/{year}/roll{roll:03d}.xml"
SENATE = "https://www.senate.gov/legislative/LIS/roll_call_votes/vote{c}{s}/vote_{c}_{s}_{n:05d}.xml"
SENATE_MENU = "https://www.senate.gov/legislative/LIS/roll_call_lists/vote_menu_{c}_{s}.xml"
LEGISLATORS = {
    "current": "https://unitedstates.github.io/congress-legislators/legislators-current.json",
    "historical": "https://unitedstates.github.io/congress-legislators/legislators-historical.json",
}
FIRST_HOUSE_YEAR = 1990
FIRST_SENATE_CONGRESS = 101  # 1989-1990
# Votes fetched per run, and the pause between them. senate.gov answered 403 after about 2,000 quick requests
# on 2026-11-26 (it has no robots.txt to say what it allows), so the Senate gets a small, slow share: its
# ~10,000 votes since 1989 take about 25 daily runs. The House Clerk had no objection to a faster pace.
PER_RUN = {"house": 2600, "senate": 400}
PAUSE_S = {"house": 0.05, "senate": 1.5}
# Fetching stops after this long whatever PER_RUN says, so a slow day publishes fewer votes instead of running
# into the job's 45-minute limit and publishing none (the first production run, 2026-11-27, did that).
FETCH_BUDGET_S = 25 * 60
REFRESH_RECENT = 10
LISTING = "previous.json"
ABOUT = (
    "Every recorded vote of the US House (1990 on) and Senate (1989 on), member by member, from the House Clerk's "
    "and the Senate's own roll-call records (public domain). member_id is the Bioguide ID (bioguide.congress.gov): "
    "Senate votes and House votes from 2003 carry it; earlier House votes are matched to congress-legislators by "
    "surname, state and House term, and left empty when more than one member fits. position is yea, nay, present, "
    "not-voting, or other (for example a name, in a vote for Speaker); vote is the chamber's own wording."
)
POSITIONS = {
    "yea": "yea", "aye": "yea", "yes": "yea", "guilty": "yea",
    "nay": "nay", "no": "nay", "not guilty": "nay",
    "present": "present", "present, giving live pair": "present",
    "not voting": "not-voting",
}
CSV_COLUMNS = ["chamber", "congress", "session", "roll", "date", "member_id", "name", "party", "state", "vote", "position"]


def congress_of(year: int) -> tuple[int, int]:
    """Calendar year -> (Congress, regular session). The 1st session is the odd year."""
    return (year - 1789) // 2 + 1, 1 if year % 2 == 1 else 2


def vote_path(chamber: str, congress: int, session: int, roll: int) -> str:
    return f"{chamber}/{congress}/{session}/{roll:04d}.json"


def house_url(congress: int, session: int, roll: int) -> str:
    """The Clerk numbers votes by calendar year; a Congress's 1st session is its odd year."""
    return HOUSE.format(year=1789 + 2 * (congress - 1) + (session - 1), roll=roll)


# --- collecting -------------------------------------------------------------------------------------------


MARKERS = {"clerk.house.gov": b"<rollcall-vote", "www.senate.gov": b"<roll_call_vote"}


def _get(ctx: Any, url: str, marker: bytes | None = None, **options: Any) -> bytes | None:
    """A vote or menu file, or None if it doesn't exist. Neither chamber answers 404 for a vote it hasn't
    taken: the Clerk sent 200 with '<xml>Error sanitizing file ...</xml>' until late December 2026 and a 500 since
    (see _house_has), the Senate redirects to a web page. So a vote file exists only if its body is a vote record."""
    try:
        body = ctx.get(url, timeout=60, **options)
    except httpx.HTTPStatusError as err:
        if err.response.status_code == 404:
            return None
        raise
    if marker is None:
        marker = next((m for host, m in MARKERS.items() if f"//{host}/" in url and "/roll_call_lists/" not in url), None)
    if marker is not None and marker not in body[:2000]:
        return None
    if "/roll_call_lists/" in url and b"<vote_summary" not in body[:2000]:
        return None
    return body


def _no_such_vote(res: httpx.Response) -> bool:
    """Since 2026-12-29 the Clerk answers for a vote it hasn't taken with a 500 and 'The vote file could not be read.
    Please try again later.' (before, a 200: see _get)."""
    return res.status_code == 500 and b"vote file could not be read" in res.content


def _house_has(ctx: Any, year: int, roll: int) -> bool:
    """Whether a House roll call exists. Only for looking past the known votes: the Clerk could send the same 500 for
    a real vote it can't read, so fetching a vote known to exist still treats it as the site being down. A new vote
    missed that way is found by the next run."""
    try:
        return _get(ctx, HOUSE.format(year=year, roll=roll), final=_no_such_vote) is not None
    except httpx.HTTPStatusError as err:
        if _no_such_vote(err.response):
            return False
        raise


def house_rolls(ctx: Any, year: int, known: int) -> int:
    """How many roll calls the House has taken in a year: the highest N with roll N present, searched upward
    from the highest one already published (one request when nothing is new)."""
    if known and not _house_has(ctx, year, known + 1):
        return known
    low, high = max(known, 0), max(known, 0) + 64
    while _house_has(ctx, year, high):
        low, high = high, high * 2
        if high > 4000:
            raise RuntimeError(f"House {year}: more than 4,000 roll calls?")
    while high - low > 1:  # roll `low` exists (or is 0), roll `high` doesn't
        mid = (low + high) // 2
        if _house_has(ctx, year, mid):
            low = mid
        else:
            high = mid
    return low


def senate_rolls(ctx: Any, congress: int, session: int) -> list[int]:
    menu = _get(ctx, SENATE_MENU.format(c=congress, s=session))
    if menu is None:
        return []
    root = ET.fromstring(menu)
    return sorted(int(v.findtext("vote_number")) for v in root.iter("vote"))


def _throttled(err: httpx.HTTPStatusError, chamber: str, stopped: set[str], done: int = 0) -> None:
    """A 403 or 429 means the chamber's server is throttling us: leave it alone for the rest of this run and
    keep what we have; the next run carries on. Anything else is a real error."""
    if err.response.status_code not in (403, 429):
        raise err
    print(f"{chamber}: HTTP {err.response.status_code} after {done} votes; the rest waits for the next run", flush=True)
    stopped.add(chamber)


def previous_listing(ctx: Any) -> dict[str, str]:
    return {path: entry["blob"] for path, entry in ctx.previous_files().items() if re.fullmatch(r"(house|senate)/\d+/\d/\d{4}\.json", path)}


Vote = tuple[str, int, int, int, str]  # (chamber, congress, session, roll, url)


def _house_votes(ctx: Any, have: dict[tuple[str, int, int], set[int]]) -> list[Vote]:
    """Every House vote that exists, newest first."""
    wanted: list[Vote] = []
    this_year = ctx.now.year
    for year in range(this_year, FIRST_HOUSE_YEAR - 1, -1):
        congress, session = congress_of(year)
        known = have.get(("house", congress, session), set())
        past_complete = year < this_year - 1 and known and len(known) == max(known)
        count = max(known) if past_complete else house_rolls(ctx, year, max(known, default=0))
        wanted += [("house", congress, session, n, HOUSE.format(year=year, roll=n)) for n in range(count, 0, -1)]
    return wanted


def _senate_votes(ctx: Any, have: dict[tuple[str, int, int], set[int]]) -> list[Vote]:
    """Every Senate vote that exists, newest first."""
    wanted: list[Vote] = []
    current_congress = congress_of(ctx.now.year)[0]
    for congress in range(current_congress, FIRST_SENATE_CONGRESS - 1, -1):
        for session in (2, 1):
            known = have.get(("senate", congress, session), set())
            if congress < current_congress - 1 and known and len(known) == max(known):
                numbers = sorted(known)  # a past Congress fetched in full: its votes don't change
            else:
                numbers = senate_rolls(ctx, congress, session)
                time.sleep(PAUSE_S["senate"])
            wanted += [("senate", congress, session, n, SENATE.format(c=congress, s=session, n=n)) for n in reversed(numbers)]
    return wanted


def _chamber(ctx: Any, chamber: str, have: dict[tuple[str, int, int], set[int]], deadline: float) -> tuple[dict[str, bytes], int | None]:
    """One chamber's new votes (and its REFRESH_RECENT newest, again), newest first, until PER_RUN votes, the
    deadline, or a 403/429. Returns (raw files, votes still to fetch, or None if the chamber won't list its votes)."""
    started = time.monotonic()
    try:
        wanted = (_house_votes if chamber == "house" else _senate_votes)(ctx, have)
    except httpx.HTTPStatusError as err:
        _throttled(err, chamber, set())
        return {}, None
    todo = [w for i, w in enumerate(wanted) if i < REFRESH_RECENT or w[3] not in have.get(w[:3], set())]
    print(f"{chamber}: {len(wanted)} votes listed, {len(todo)} to fetch (found in {time.monotonic() - started:.0f}s)", flush=True)
    raw: dict[str, bytes] = {}
    for _, congress, session, roll, url in todo:
        if len(raw) >= PER_RUN[chamber] or time.monotonic() >= deadline:
            break
        try:
            body = _get(ctx, url)
        except httpx.HTTPStatusError as err:
            _throttled(err, chamber, set(), len(raw))
            break
        if body is None:
            raise RuntimeError(f"{chamber} vote {congress}-{session} #{roll} is listed but missing: {url}")
        raw[f"vote/{chamber}/{congress}/{session}/{roll}"] = body
        if len(raw) % 250 == 0:
            print(f"{chamber}: {len(raw)} fetched, {time.monotonic() - started:.0f}s", flush=True)
        time.sleep(PAUSE_S[chamber])
    print(f"{chamber}: {len(raw)} fetched in {time.monotonic() - started:.0f}s; {len(todo) - len(raw)} still to fetch", flush=True)
    return raw, len(todo) - len(raw)


def collect(ctx: Any) -> dict[str, bytes]:
    listing = previous_listing(ctx)
    have: dict[tuple[str, int, int], set[int]] = {}
    for path in listing:
        chamber, congress, session, roll = path.removesuffix(".json").split("/")
        have.setdefault((chamber, int(congress), int(session)), set()).add(int(roll))

    # The chambers are different servers, so they're fetched side by side, each at its own pace. Both stop at
    # the same deadline, which leaves the job time to build and publish what was fetched.
    deadline = time.monotonic() + FETCH_BUDGET_S
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda chamber: _chamber(ctx, chamber, have, deadline), ("house", "senate")))
    raw: dict[str, bytes] = {}
    for files, _ in results:
        raw.update(files)
    raw["legislators/current"] = ctx.get(LEGISLATORS["current"])
    raw["legislators/historical"] = ctx.get(LEGISLATORS["historical"])
    raw[LISTING] = json.dumps({"files": listing, "missing": {"house": results[0][1], "senate": results[1][1]}}, sort_keys=True).encode()
    return raw


def normalize(name: str, body: bytes) -> bytes:
    """Change detection: only new or corrected votes count; the legislators files and the listing ride along."""
    return b"" if name == LISTING or name.startswith("legislators/") else body


# --- members ------------------------------------------------------------------------------------------------


class Members:
    """Bioguide IDs from congress-legislators: by LIS ID (Senate), and by surname, state and House term."""

    def __init__(self, current: bytes, historical: bytes):
        self.by_lis: dict[str, str] = {}
        self.house_terms: dict[tuple[str, str], list[tuple[date, date, str, set[str]]]] = {}
        for person in json.loads(historical) + json.loads(current):
            ids = person.get("id", {})
            bioguide = ids.get("bioguide")
            if not bioguide:
                continue
            if ids.get("lis"):
                self.by_lis[ids["lis"]] = bioguide
            name = person.get("name", {})
            last = fold(name.get("last", ""))
            firsts = {fold(name.get(k, "")) for k in ("first", "nickname", "middle")} - {""}
            for term in person.get("terms", []):
                if term.get("type") == "rep":
                    key = (last, term["state"])
                    self.house_terms.setdefault(key, []).append((date.fromisoformat(term["start"]), date.fromisoformat(term["end"]), bioguide, firsts))

    def senator(self, lis_id: str) -> str | None:
        return self.by_lis.get(lis_id)

    def representatives(self, surname: str, state: str, on: date, first: str | None = None) -> set[str]:
        """Bioguide IDs of members with that surname in that state's House delegation that day; a first name,
        when the Clerk prints one to tell two members apart, must match too."""
        fits = [(b, f) for start, end, b, f in self.house_terms.get((fold(surname), state), []) if start <= on <= end]
        if first:
            fits = [(b, f) for b, f in fits if fold(first) in f]
        return {b for b, _ in fits}


def fold(name: str) -> str:
    """'Ros-Lehtinen' and 'ros lehtinen' alike: lower case, letters only."""
    import unicodedata

    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", plain.lower())


def house_name(text: str) -> tuple[str, str | None]:
    """The Clerk's display name -> (surname, first name if printed): 'Smith (NJ)' -> ('Smith', None),
    'Smith, Denny (OR)' -> ('Smith', 'Denny'), 'Brown (OH), Sherrod' -> ('Brown', 'Sherrod')."""
    plain = re.sub(r"\([^)]*\)", "", text)  # drop "(OR)"
    surname, _, first = plain.partition(",")
    return surname.strip(), (first.strip() or None)


# --- parsing one vote --------------------------------------------------------------------------------------


def position(vote: str) -> str:
    return POSITIONS.get(vote.strip().lower(), "other")


def _text(el: ET.Element | None, path: str) -> str | None:
    value = el.findtext(path) if el is not None else None
    value = value.strip() if value else None
    return value or None


def parse_house(body: bytes, members: Members, url: str) -> dict[str, Any]:
    root = ET.fromstring(body)
    meta = root.find("vote-metadata")
    if meta is None:
        raise ValueError(f"{url}: no vote-metadata")
    held = datetime.strptime(_text(meta, "action-date"), "%d-%b-%Y").date()
    session = {"1st": 1, "2nd": 2, "3rd": 3}[_text(meta, "session")]
    votes, candidates = [], []
    for rv in root.iter("recorded-vote"):
        leg = rv.find("legislator")
        if leg is None:
            raise ValueError(f"{url}: a recorded vote without a legislator")
        name = (leg.text or "").strip()
        state = leg.get("state") or ""
        surname, first = house_name(name)
        cast = (rv.findtext("vote") or "").strip()
        given = leg.get("name-id")
        candidates.append({given} if given else members.representatives(surname, state, held, first))
        votes.append({"member_id": given, "name": name, "party": leg.get("party"), "state": state, "vote": cast, "position": position(cast)})
    # Unique fits first; then, by elimination, a member whose other possible IDs are all taken by members of
    # the same vote ('Smith (OR)' once 'Smith, Denny (OR)' is matched).
    taken: set[str] = set()
    for _ in range(3):
        for v, fits in zip(votes, candidates):
            if v["member_id"] is None and len(fits - taken) == 1:
                v["member_id"] = next(iter(fits - taken))
            if v["member_id"]:
                taken.add(v["member_id"])
    return {
        "chamber": "house",
        "congress": int(_text(meta, "congress")),
        "session": session,
        "roll": int(_text(meta, "rollcall-num")),
        "date": held.isoformat(),
        "question": _text(meta, "vote-question"),
        "type": _text(meta, "vote-type"),
        "result": _text(meta, "vote-result"),
        "measure": _text(meta, "legis-num"),
        "description": _text(meta, "vote-desc"),
        "source_url": url,
        "votes": votes,
    }


def parse_senate(body: bytes, members: Members, url: str) -> dict[str, Any]:
    root = ET.fromstring(body)
    stamp = re.sub(r"\s+", " ", _text(root, "vote_date") or "")
    held = datetime.strptime(stamp.split(",")[0] + "," + stamp.split(",")[1], "%B %d, %Y").date()
    votes = []
    for m in root.iter("member"):
        lis = _text(m, "lis_member_id")
        cast = _text(m, "vote_cast") or ""
        votes.append({
            "member_id": members.senator(lis) if lis else None,
            "name": _text(m, "member_full"),
            "party": _text(m, "party"),
            "state": _text(m, "state"),
            "vote": cast,
            "position": position(cast),
        })
    doc = root.find("document")
    return {
        "chamber": "senate",
        "congress": int(_text(root, "congress")),
        "session": int(_text(root, "session")),
        "roll": int(_text(root, "vote_number")),
        "date": held.isoformat(),
        "question": _text(root, "vote_question_text") or _text(root, "question"),
        "type": _text(root, "question"),
        "result": _text(root, "vote_result_text") or _text(root, "vote_result"),
        "measure": _text(doc, "document_name"),
        "description": _text(root, "vote_title") or _text(doc, "document_title"),
        "majority_requirement": _text(root, "majority_requirement"),
        "source_url": url,
        "votes": votes,
    }


def totals(record: dict[str, Any]) -> dict[str, int]:
    out = {"yea": 0, "nay": 0, "present": 0, "not-voting": 0, "other": 0}
    for v in record["votes"]:
        out[v["position"]] += 1
    return out


# --- building ---------------------------------------------------------------------------------------------


def dumps(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


INDEX_KEYS = ("session", "roll", "date", "question", "type", "result", "measure", "description", "totals", "path")
Rows = dict[tuple[int, int], list[list[str]]]  # (session, roll) -> that vote's rows of member-votes.csv


def _read(ctx: Any, entries: dict[str, dict[str, Any]], paths: list[str]) -> dict[str, bytes]:
    """Published files, read back in parallel."""
    with ThreadPoolExecutor(max_workers=16) as pool:
        bodies = dict(zip(paths, pool.map(lambda p: ctx.read_blob(entries[p]["blob"]), paths)))
    missing = [p for p, b in bodies.items() if b is None]
    if missing:
        raise RuntimeError(f"roll-calls: {len(missing)} published vote files can't be read, e.g. {missing[0]}")
    return bodies


def _index_row(record: dict[str, Any], path: str) -> dict[str, Any]:
    return {k: {**record, "path": path}.get(k) for k in INDEX_KEYS}


def _csv_rows(r: dict[str, Any]) -> list[list[str]]:
    where = [r["chamber"], str(r["congress"]), str(r["session"]), str(r["roll"]), r["date"]]
    return [[*where, *(v[k] or "" for k in ("member_id", "name", "party", "state", "vote", "position"))] for v in r["votes"]]


def _published_rows(body: bytes, index: dict[str, dict[str, Any]]) -> Rows | None:
    """A published member-votes.csv by vote, or None if its columns or row counts aren't what its index says."""
    reader = csv.reader(io.StringIO(body.decode(), newline=""))
    if next(reader, None) != CSV_COLUMNS:
        return None
    rows: Rows = {(v["session"], v["roll"]): [] for v in index.values()}
    for row in reader:
        key = (int(row[2]), int(row[3]))
        if key not in rows:
            return None
        rows[key].append(row)
    if any(len(rows[v["session"], v["roll"]]) != sum(v["totals"].values()) for v in index.values()):
        return None
    return rows


def build(raw: dict[str, bytes], ctx: Any = None) -> tuple[dict[str, bytes | Kept], dict[str, Any]]:
    """The published votes are carried over unread (Kept): reading all ~13,000 back took 12 minutes of a run on
    2026-12-02, and more each day. A Congress with no new vote keeps its index and CSV too; one with new votes gets
    them spliced into its published index and CSV. Only a Congress whose published index or CSV is missing or
    doesn't match its vote files is rebuilt from those files. So a change to what
    INDEX_KEYS lists rebuilds every Congress by itself, but a change to the CSV alone reaches a past Congress only
    when its index also changes."""
    members = Members(raw["legislators/current"], raw["legislators/historical"])
    listing = json.loads(raw[LISTING])["files"] if LISTING in raw else {}
    if listing and ctx is None:
        raise RuntimeError("roll-calls: the published votes can only be read inside a datasites run")
    entries = ctx.previous_files() if listing else {}
    if gone := [p for p, blob in listing.items() if entries.get(p, {}).get("blob") != blob]:
        raise RuntimeError(f"roll-calls: the published version changed during the run, e.g. {gone[0]}")

    records: dict[str, dict[str, Any]] = {}  # this run's new and refreshed votes
    for name in sorted(n for n in raw if n.startswith("vote/")):
        _, chamber, congress, session, roll = name.split("/")
        if chamber == "house":
            record = parse_house(raw[name], members, house_url(int(congress), int(session), int(roll)))
        else:
            record = parse_senate(raw[name], members, SENATE.format(c=congress, s=session, n=int(roll)))
        if (record["congress"], record["session"], record["roll"]) != (int(congress), int(session), int(roll)):
            raise ValueError(f"{name}: the file is vote {record['congress']}-{record['session']} #{record['roll']}")
        record["totals"] = totals(record)
        records[vote_path(chamber, int(congress), int(session), int(roll))] = record
    if not records and not listing:
        raise ValueError("roll-calls: no votes")

    files: dict[str, bytes | Kept] = {path: Kept(entries[path]) for path in listing}
    old: dict[tuple[str, int], set[str]] = {}
    new: dict[tuple[str, int], dict[str, dict[str, Any]]] = {}
    for path in listing:
        chamber, congress = path.split("/")[:2]
        old.setdefault((chamber, int(congress)), set()).add(path)
    for path, r in records.items():
        new.setdefault((r["chamber"], r["congress"]), {})[path] = r
        files[path] = dumps(r)

    wanted = ["index.json", *(f"{c}/{n}/index.json" for c, n in old)]
    published = {p: json.loads(b) for p, b in _read(ctx, entries, [p for p in wanted if p in entries]).items()}
    known = published.get("index.json", {}).get("chambers", {})
    coverage: dict[str, dict[str, Any]] = {"house": {}, "senate": {}}
    rows = votes = 0
    for chamber, congress in sorted({*old, *new}):
        paths, fresh = old.get((chamber, congress), set()), new.get((chamber, congress), {})
        index_path, csv_path = f"{chamber}/{congress}/index.json", f"{chamber}/{congress}/member-votes.csv"
        listed = published.get(index_path, {}).get("votes", [])
        index = {v["path"]: v for v in listed if set(v) == set(INDEX_KEYS)}
        usable = bool(paths) and set(index) == paths and len(listed) == len(paths) and csv_path in entries
        covered = known.get(chamber, {}).get(str(congress), {})
        if usable and not fresh and covered.get("votes") == len(paths):
            files[index_path], files[csv_path] = Kept(entries[index_path]), Kept(entries[csv_path])
            coverage[chamber][str(congress)] = covered
            rows += sum(sum(v["totals"].values()) for v in index.values())
            votes += len(paths)
            continue
        old_rows = _published_rows(_read(ctx, entries, [csv_path])[csv_path], index) if usable else None
        if old_rows is None:  # rebuild from the vote files
            bodies = _read(ctx, entries, sorted(paths - set(fresh)))
            stored = {p: json.loads(b) for p, b in bodies.items()}
            index = {p: _index_row(r, p) for p, r in stored.items()}
            old_rows = {(r["session"], r["roll"]): _csv_rows(r) for r in stored.values()}
        for path, r in fresh.items():
            index[path] = _index_row(r, path)
            old_rows[r["session"], r["roll"]] = _csv_rows(r)
        ordered = sorted(index.values(), key=lambda v: (v["session"], v["roll"]))
        files[index_path] = dumps({"chamber": chamber, "congress": congress, "votes": ordered})
        table = [row for v in ordered for row in old_rows[v["session"], v["roll"]]]
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows([CSV_COLUMNS, *table])
        files[csv_path] = buf.getvalue().encode()
        coverage[chamber][str(congress)] = {
            "votes": len(ordered),
            "first": ordered[0]["date"],
            "last": ordered[-1]["date"],
            "members_without_id": sum(1 for row in table if not row[CSV_COLUMNS.index("member_id")]),
        }
        rows += len(table)
        votes += len(ordered)
    # A chamber that wouldn't list its votes this run keeps its last published count; null if there is none.
    counts = json.loads(raw[LISTING])["missing"] if LISTING in raw else {"house": 0, "senate": 0}
    last = published.get("index.json", {}).get("votes_still_to_fetch_by_chamber", {})
    left = {chamber: n if n is not None else last.get(chamber) for chamber, n in counts.items()}
    total = None if None in left.values() else sum(left.values())
    files["index.json"] = dumps({
        "about": ABOUT,
        "chambers": coverage,
        "history_complete": total == 0,
        "votes_still_to_fetch": total,
        "votes_still_to_fetch_by_chamber": left,
    })
    return files, {"rows": rows, "votes": votes}
