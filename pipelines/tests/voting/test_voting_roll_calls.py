"""electiondata/roll-calls: House Clerk and Senate roll-call XML, member by member.

Fixtures (fixtures/), captured 2026-11-26:
- house_1990_roll001.xml, house_2025_roll362.xml: https://clerk.house.gov/evs/<year>/roll<NNN>.xml, verbatim;
- senate_101_1_00001.xml: https://www.senate.gov/legislative/LIS/roll_call_votes/vote1011/vote_101_1_00001.xml;
- senate_menu_101_1_excerpt.xml: vote_menu_101_1.xml with its first three listed votes;
- legislators_*_1989_1990.json: unitedstates/congress-legislators (CC0), only people serving in 1989-1990,
  only the fields the matcher reads (IDs, name, terms).
"""

from __future__ import annotations

import collections
import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from datasites_core.cli import upstream_down
from datasites_core.contracts import load_contract
from datasites_core.outputs import Kept
from datasites_core.validate import validate_files
from datasites_voting import roll_calls as rc

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture(scope="module")
def members():
    return rc.Members(fixture("legislators_current_1989_1990.json"), fixture("legislators_historical_1989_1990.json"))


def test_a_2025_house_vote(members):
    r = rc.parse_house(fixture("house_2025_roll362.xml"), members, "u")
    assert (r["congress"], r["session"], r["roll"]) == (119, 1, 362)
    assert all(v["member_id"] for v in r["votes"])  # the Clerk gives Bioguide IDs since 2003
    assert r["votes"][0] == {"member_id": "A000370", "name": "Adams", "party": "D", "state": "NC", "vote": r["votes"][0]["vote"], "position": r["votes"][0]["position"]}
    assert sum(rc.totals(r).values()) == len(r["votes"])


def test_1990_house_members_are_matched_by_name_state_and_term(members):
    r = rc.parse_house(fixture("house_1990_roll001.xml"), members, "u")
    assert (r["date"], r["question"], r["type"]) == ("1990-01-23", "Call of the House", "QUORUM")
    ids = [v["member_id"] for v in r["votes"] if v["member_id"]]
    assert len(ids) == len(set(ids))  # no member matched twice
    unmatched = [(v["name"], v["state"]) for v in r["votes"] if not v["member_id"]]
    assert unmatched == [("Long", "IN")]  # Jill Long: congress-legislators files her under another surname
    smiths = {v["name"]: v["member_id"] for v in r["votes"] if v["state"] == "OR" and v["name"].startswith("Smith")}
    assert smiths == {"Smith, Denny (OR)": "S000527", "Smith (OR)": "S000607"}  # by first name, then by elimination
    # A quorum call: everyone present answers "Present". The file's own party totals: 151 R + 225 D.
    assert rc.totals(r)["present"] == 151 + 225


def test_a_1989_senate_vote(members):
    r = rc.parse_senate(fixture("senate_101_1_00001.xml"), members, "u")
    assert (r["congress"], r["session"], r["roll"], r["date"]) == (101, 1, 1, "1989-01-25")
    assert r["result"] == "Nomination Confirmed (99-0)" and r["measure"] == "PN128"
    adams = next(v for v in r["votes"] if v["name"] == "Adams (D-WA)")
    assert adams["member_id"] == "A000031" and adams["position"] == "yea"  # LIS S180 -> Bioguide A000031 (Brock Adams)
    assert rc.totals(r)["yea"] == 99 and all(v["member_id"] for v in r["votes"])


@pytest.mark.parametrize(
    ("text", "parsed"),
    [("Smith (NJ)", ("Smith", None)), ("Smith, Denny (OR)", ("Smith", "Denny")), ("Brown (OH), Sherrod", ("Brown", "Sherrod")), ("Ackerman", ("Ackerman", None))],
)
def test_house_display_names(text, parsed):
    assert rc.house_name(text) == parsed


@pytest.mark.parametrize(("vote", "position"), [("Yea", "yea"), ("Aye", "yea"), ("No", "nay"), ("Nay", "nay"), ("Present", "present"), ("Not Voting", "not-voting"), ("Jeffries", "other")])
def test_positions(vote, position):
    assert rc.position(vote) == position


def test_congress_and_session_from_the_year():
    assert rc.congress_of(1990) == (101, 2) and rc.congress_of(2025) == (119, 1) and rc.congress_of(2026) == (119, 2)
    assert rc.house_url(119, 2, 7) == "https://clerk.house.gov/evs/2026/roll007.xml"


def no_such_house_vote(url):
    """The Clerk's answer for a vote it hasn't taken, since 2026-12-29."""
    response = httpx.Response(500, content=b"The vote file could not be read. Please try again later.")
    return httpx.HTTPStatusError("500", request=httpx.Request("GET", url), response=response)


class FakeChambers:
    """ctx serving the fixtures: House 2026 has `house_2026` votes, 2025 has 3, earlier years none; the Senate
    has three 119-2 votes; everything else is the chambers' 'no such vote' answers."""

    now = datetime(2026, 11, 26, tzinfo=timezone.utc)
    old_clerk = False  # the Clerk's answer for a missing vote before 2026-12-29: 200 with an error body

    def __init__(self, previous=None, house_2026=5):
        self.previous = previous or {}
        self.house_2026 = house_2026
        self.urls: list[str] = []
        self.reads: list[str] = []

    def previous_files(self):
        return {path: {"blob": f"blob:{path}"} for path in self.previous}

    def read_blob(self, sha):
        self.reads.append(sha.removeprefix("blob:"))
        return self.previous.get(sha.removeprefix("blob:"))

    def get(self, url, timeout=120, final=None):
        self.urls.append(url)
        if "congress-legislators" in url:
            return fixture("legislators_current_1989_1990.json" if "current" in url else "legislators_historical_1989_1990.json")
        if "clerk.house.gov" in url:
            year, roll = int(url.split("/evs/")[1][:4]), int(url.rsplit("roll", 1)[1][:-4])
            limit = {2026: self.house_2026, 2025: 3}.get(year, 0)
            if roll > limit:
                if self.old_clerk:
                    return b'<xml>Error sanitizing file "x". Please try again.</xml>'
                raise no_such_house_vote(url)
            body = fixture("house_2025_roll362.xml").decode()
            congress, session = rc.congress_of(year)
            body = body.replace("<rollcall-num>362</rollcall-num>", f"<rollcall-num>{roll}</rollcall-num>")
            body = body.replace("<session>1st</session>", f"<session>{'1st' if session == 1 else '2nd'}</session>")
            return body.encode()
        if "/roll_call_lists/vote_menu_119_2" in url:
            return fixture("senate_menu_101_1_excerpt.xml").replace(b"<congress>101</congress>", b"<congress>119</congress>")
        if "/roll_call_lists/" in url:
            return b"<html>moved</html>"
        if "vote_119_2_" in url:
            n = int(url.rsplit("_", 1)[1][:-4])
            body = fixture("senate_101_1_00001.xml")
            for a, b in ((b"<congress>101</congress>", b"<congress>119</congress>"), (b"<session>1</session>", b"<session>2</session>"), (b"<vote_number>1</vote_number>", f"<vote_number>{n}</vote_number>".encode())):
                body = body.replace(a, b)
            return body
        raise httpx.HTTPStatusError("404", request=httpx.Request("GET", url), response=httpx.Response(404))


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(rc, "PAUSE_S", {"house": 0, "senate": 0})


@pytest.mark.parametrize("old_clerk", [True, False])
def test_missing_votes_are_recognised_by_the_clerks_answer(old_clerk):
    ctx = FakeChambers()
    ctx.old_clerk = old_clerk
    assert not rc._house_has(ctx, 2026, 999) and rc._house_has(ctx, 2026, 1)
    assert rc.house_rolls(ctx, 2026, 0) == 5 and rc.house_rolls(ctx, 2026, 5) == 5
    assert rc.house_rolls(ctx, 2027, 0) == 0  # a new year, before its first vote


def test_the_clerks_no_such_vote_answer_for_a_known_vote_is_an_outage():
    """The same 500 for every vote means the site can't read its files: keep the last version, don't call it done."""

    class Unreadable(FakeChambers):
        def get(self, url, timeout=120, final=None):
            raise no_such_house_vote(url)

    with pytest.raises(httpx.HTTPStatusError) as err:
        rc._chamber(Unreadable(), "house", {("house", 119, 2): {1, 2, 3, 4, 5}}, float("inf"))
    assert upstream_down(err.value)


def test_other_500s_while_looking_for_new_votes_are_an_outage():
    class Down(FakeChambers):
        def get(self, url, timeout=120, final=None):
            response = httpx.Response(500, content=b"Internal Server Error")
            assert not final(response)  # so the fetcher retries it
            raise httpx.HTTPStatusError("500", request=httpx.Request("GET", url), response=response)

    with pytest.raises(httpx.HTTPStatusError):
        rc.house_rolls(Down(), 2026, 5)


def test_first_run_takes_the_newest_votes_first_and_counts_the_rest(monkeypatch):
    monkeypatch.setattr(rc, "PER_RUN", {"house": 3, "senate": 3})
    raw = rc.collect(FakeChambers())
    fetched = sorted(k for k in raw if k.startswith("vote/"))
    # The chambers take turns, newest first: the three Senate votes aren't starved by the House's eight.
    assert len(fetched) == 6
    assert json.loads(raw[rc.LISTING])["missing"] == {"house": 8 - 3, "senate": 0}
    assert fetched == sorted(["vote/house/119/2/5", "vote/house/119/2/4", "vote/house/119/2/3", "vote/senate/119/2/3", "vote/senate/119/2/2", "vote/senate/119/2/1"])


def test_the_archive_grows_and_old_votes_are_carried(monkeypatch):
    monkeypatch.setattr(rc, "PER_RUN", {"house": 100, "senate": 100})
    monkeypatch.setattr(rc, "REFRESH_RECENT", 2)
    ctx = FakeChambers()
    files, stats = rc.build(rc.collect(ctx), ctx)
    assert stats["votes"] == 11
    assert json.loads(files["index.json"])["history_complete"] is True
    # Next day: two new House votes. Only those and the refreshed recent ones are fetched; the rest is read back.
    previous = {p: b for p, b in files.items() if p.count("/") == 3}
    ctx2 = FakeChambers(previous=previous, house_2026=7)
    raw2 = rc.collect(ctx2)
    assert not any(u.endswith("roll001.xml") and "/2025/" in u for u in ctx2.urls)  # an old vote isn't refetched
    files2, stats2 = rc.build(raw2, ctx2)
    assert stats2["votes"] == 13
    index = json.loads(files2["house/119/index.json"])["votes"]
    assert [(v["session"], v["roll"]) for v in index] == [(1, 1), (1, 2), (1, 3)] + [(2, n) for n in range(1, 8)]
    rows = list(csv.DictReader(io.StringIO(files2["house/119/member-votes.csv"].decode())))
    assert len(rows) == 10 * len(json.loads(files2["house/119/2/0007.json"])["votes"])
    assert collections.Counter(r["position"] for r in rows)["yea"] > 0
    coverage = json.loads(files2["index.json"])["chambers"]
    assert coverage["house"]["119"]["votes"] == 10 and coverage["senate"]["119"]["votes"] == 3


def bodies(files, previous):
    """build()'s files as bytes: what it carried over unread comes from the published version."""
    return {p: previous[b.entry["blob"].removeprefix("blob:")] if isinstance(b, Kept) else b for p, b in files.items()}


@pytest.fixture
def day_one(monkeypatch):
    monkeypatch.setattr(rc, "PER_RUN", {"house": 100, "senate": 100})
    monkeypatch.setattr(rc, "REFRESH_RECENT", 1)
    ctx = FakeChambers()
    return rc.build(rc.collect(ctx), ctx)


def day_two(previous):
    ctx = FakeChambers(previous=previous, house_2026=7)
    raw = rc.collect(ctx)
    return ctx, *rc.build(raw, ctx)


def test_new_votes_are_spliced_in_without_reading_the_published_ones(day_one):
    previous, _ = day_one
    ctx, files, stats = day_two(previous)
    assert not [p for p in ctx.reads if p.count("/") == 3]  # no vote file is read back
    assert isinstance(files["house/119/1/0001.json"], Kept)
    # The same bytes as a build from nothing, and as a rebuild from the vote files alone.
    everything = FakeChambers(house_2026=7)
    full, full_stats = rc.build(rc.collect(everything), everything)
    assert (bodies(files, previous), stats) == (full, full_stats)
    ctx, rebuilt, rebuilt_stats = day_two({p: b for p, b in previous.items() if p.count("/") == 3})
    assert len([p for p in ctx.reads if p.count("/") == 3]) == 11 - 1  # all but the refreshed Senate vote
    assert (bodies(rebuilt, previous), rebuilt_stats) == (full, full_stats)


def test_a_congress_without_new_votes_keeps_its_index_and_csv(day_one, monkeypatch):
    previous, before = day_one
    ctx = FakeChambers(previous=previous)
    raw = {k: v for k, v in rc.collect(ctx).items() if not k.startswith("vote/senate/")}
    files, stats = rc.build(raw, ctx)
    assert isinstance(files["senate/119/index.json"], Kept) and isinstance(files["senate/119/member-votes.csv"], Kept)
    assert "senate/119/member-votes.csv" not in ctx.reads
    assert bodies(files, previous) == previous and stats == before


@pytest.mark.parametrize("damage", ["csv short a row", "csv columns", "index short a vote", "index columns", "no csv"])
def test_a_published_index_or_csv_that_does_not_fit_is_rebuilt_from_the_vote_files(day_one, damage):
    previous = dict(day_one[0])
    index, table = "house/119/index.json", "house/119/member-votes.csv"
    doc = json.loads(previous[index])
    if damage == "csv short a row":
        previous[table] = previous[table].rsplit(b"\n", 2)[0] + b"\n"
    elif damage == "csv columns":
        previous[table] = previous[table].replace(b"position", b"stance", 1)
    elif damage == "no csv":
        del previous[table]
    elif damage == "index short a vote":
        doc["votes"].pop(0)
    else:
        del doc["votes"][0]["measure"]
    previous[index] = rc.dumps(doc)
    ctx, files, stats = day_two(previous)
    everything = FakeChambers(house_2026=7)
    full, full_stats = rc.build(rc.collect(everything), everything)
    assert "house/119/1/0001.json" in ctx.reads
    assert (bodies(files, previous), stats) == (full, full_stats)


def test_a_vote_file_that_is_another_vote_is_rejected(monkeypatch):
    monkeypatch.setattr(rc, "PER_RUN", {"house": 100, "senate": 100})
    ctx = FakeChambers()
    raw = rc.collect(ctx)
    raw["vote/house/119/2/4"] = raw["vote/house/119/2/5"]
    with pytest.raises(ValueError, match="the file is vote 119-2 #5"):
        rc.build(raw, ctx)


def test_a_throttled_chamber_is_left_alone_and_the_rest_is_kept(monkeypatch):
    monkeypatch.setattr(rc, "PER_RUN", {"house": 100, "senate": 100})

    class Throttled(FakeChambers):
        def get(self, url, timeout=120, final=None):
            if "vote_119_2_00002" in url:
                raise httpx.HTTPStatusError("403", request=httpx.Request("GET", url), response=httpx.Response(403))
            return super().get(url, timeout)

    ctx = Throttled()
    raw = rc.collect(ctx)
    senate = sorted(k for k in raw if k.startswith("vote/senate/"))
    assert senate == ["vote/senate/119/2/3"]  # vote 3 fetched, then 403 on vote 2: vote 1 isn't even asked for
    assert not any("vote_119_2_00001" in u for u in ctx.urls)
    assert len([k for k in raw if k.startswith("vote/house/")]) == 8
    assert json.loads(raw[rc.LISTING])["missing"] == {"house": 0, "senate": 2}


@pytest.mark.parametrize(("known", "left", "total"), [({"house": 9, "senate": 40}, 40, 40), (None, None, None), ({"house": 9, "senate": 0}, 0, 0)])
def test_a_chamber_that_will_not_list_its_votes_is_not_counted_as_complete(day_one, known, left, total):
    class Blocked(FakeChambers):
        def get(self, url, timeout=120, final=None):
            if "senate.gov" in url:
                raise httpx.HTTPStatusError("403", request=httpx.Request("GET", url), response=httpx.Response(403))
            return super().get(url, timeout)

    previous = dict(day_one[0])
    doc = json.loads(previous["index.json"])
    doc.pop("votes_still_to_fetch_by_chamber")  # versions published before 2026-12-03 have none
    previous["index.json"] = rc.dumps({**doc, **({"votes_still_to_fetch_by_chamber": known} if known else {})})
    ctx = Blocked(previous=previous)
    index = json.loads(rc.build(rc.collect(ctx), ctx)[0]["index.json"])
    assert index["votes_still_to_fetch_by_chamber"] == {"house": 0, "senate": left}
    assert index["votes_still_to_fetch"] == total and index["history_complete"] is (total == 0)
    assert index["chambers"]["senate"]["119"]["votes"] == 3  # what was published stays


def test_output_passes_the_contract(monkeypatch):
    monkeypatch.setattr(rc, "PER_RUN", {"house": 100, "senate": 100})
    contract = load_contract("electiondata/roll-calls")
    ctx = FakeChambers()
    files, stats = rc.build(rc.collect(ctx), ctx)
    report = validate_files(contract, set(files), stats)
    assert report.status == "pass", report.as_dict()


def test_fetching_stops_at_the_time_budget_and_keeps_what_it_has(monkeypatch):
    monkeypatch.setattr(rc, "PER_RUN", {"house": 100, "senate": 100})
    monkeypatch.setattr(rc, "FETCH_BUDGET_S", 0)  # the deadline has passed before the first vote
    raw = rc.collect(FakeChambers())
    assert not any(k.startswith("vote/") for k in raw)
    assert json.loads(raw[rc.LISTING])["missing"] == {"house": 8, "senate": 3}  # counted, for the next run
    assert "legislators/current" in raw


def test_a_missing_file_is_none_and_other_errors_stop_the_run():
    class Broken(FakeChambers):
        def get(self, url, timeout=120, final=None):
            raise httpx.HTTPStatusError(
                "x",
                request=httpx.Request("GET", url),
                response=httpx.Response(self.status),
            )

    ctx = Broken()
    ctx.status = 404
    assert rc._get(ctx, rc.HOUSE.format(year=2026, roll=1)) is None
    ctx.status = 500
    with pytest.raises(httpx.HTTPStatusError):  # not throttling: a real error
        rc._chamber(ctx, "house", {}, float("inf"))


def test_a_year_with_many_votes_is_searched_upward():
    assert rc.house_rolls(FakeChambers(house_2026=700), 2026, 0) == 700
    with pytest.raises(RuntimeError, match="more than 4,000"):
        rc.house_rolls(FakeChambers(house_2026=10**6), 2026, 0)


def test_a_past_congress_fetched_in_full_is_not_listed_again():
    ctx = FakeChambers()
    wanted = rc._senate_votes(ctx, {("senate", 110, 1): {1, 2, 3}})
    assert [w[:4] for w in wanted if w[1] == 110] == [
        ("senate", 110, 1, n) for n in (3, 2, 1)
    ]
    assert not any("vote_menu_110_1" in u for u in ctx.urls) and any(
        "vote_menu_110_2" in u for u in ctx.urls
    )


def test_a_listed_vote_that_is_not_there_stops_the_run(monkeypatch):
    monkeypatch.setattr(
        rc,
        "_senate_votes",
        lambda ctx, have: [("senate", 119, 1, 9, rc.SENATE.format(c=119, s=1, n=9))],
    )
    with pytest.raises(
        RuntimeError, match="senate vote 119-1 #9 is listed but missing"
    ):
        rc._chamber(FakeChambers(), "senate", {}, float("inf"))


def test_change_detection_looks_at_votes_only():
    assert (
        rc.normalize(rc.LISTING, b"x")
        == rc.normalize("legislators/current", b"x")
        == b""
    )
    assert rc.normalize("vote/house/119/2/1", b"x") == b"x"


def test_vote_files_missing_their_parts_are_rejected(members):
    assert rc.Members(
        b'[{"id": {"lis": "S1"}, "name": {}, "terms": []}]', b"[]"
    )  # nobody to match: skipped
    with pytest.raises(ValueError, match="no vote-metadata"):
        rc.parse_house(b"<rollcall-vote/>", members, "u")
    body = fixture("house_2025_roll362.xml")
    at = body.index(b"<legislator")
    end = body.index(b"</legislator>", at) + len(b"</legislator>")
    with pytest.raises(ValueError, match="a recorded vote without a legislator"):
        rc.parse_house(body[:at] + body[end:], members, "u")


def test_published_votes_must_be_readable_and_unchanged(day_one):
    legislators = {
        f"legislators/{k}": fixture(f"legislators_{k}_1989_1990.json")
        for k in ("current", "historical")
    }
    path = "house/119/2/0001.json"
    listing = {
        rc.LISTING: json.dumps(
            {"files": {path: f"blob:{path}"}, "missing": {}}
        ).encode()
    }
    with pytest.raises(ValueError, match="no votes"):
        rc.build(legislators)
    with pytest.raises(RuntimeError, match="only be read inside a datasites run"):
        rc.build(legislators | listing)
    with pytest.raises(RuntimeError, match=f"changed during the run, e.g. {path}"):
        rc.build(legislators | listing, FakeChambers())
    with pytest.raises(RuntimeError, match=f"can't be read, e.g. {path}"):
        rc._read(FakeChambers(), {path: {"blob": "gone"}}, [path])


def test_a_published_csv_with_a_vote_its_index_lacks_is_not_used():
    body = (
        ",".join(rc.CSV_COLUMNS)
        + "\n"
        + ",".join(["house", "119", "2", "9", *["x"] * (len(rc.CSV_COLUMNS) - 4)])
        + "\n"
    )
    assert (
        rc._published_rows(
            body.encode(), {"p": {"session": 2, "roll": 1, "totals": {}}}
        )
        is None
    )
