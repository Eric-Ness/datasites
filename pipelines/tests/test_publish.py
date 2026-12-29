import json
from types import SimpleNamespace

from datasites_core import publish
import pytest

from datasites_core.layout import catalog_key, manifest_key, state_key, version_key
from datasites_core.publish import run_dataset, set_current
from datasites_core.store import PreconditionFailed, get_json

from conftest import GL_URL, MLO_URL, at


def manifest(store):
    return get_json(store, manifest_key("climatedata", "co2-monthly"))[0]


def state(store):
    return get_json(store, state_key("climatedata", "co2-monthly"))[0]


def test_first_run_publishes_everything(contract, store, upstream):
    result = run_dataset(contract, store, fetcher=upstream, now=at(9))
    assert result.outcome == "published"
    assert result.version.startswith("2026-10-09.")
    assert result.blobs_written == 10

    m = manifest(store)
    assert m["current"] == result.version
    assert m["snapshots"] == {"2026-10": result.version}

    doc = get_json(store, version_key("climatedata", "co2-monthly", result.version))[0]
    assert doc["validation"]["status"] == "pass"
    assert doc["coverage"] == {"start": "1958-03", "end": "2026-09"}
    assert doc["source"]["source_updated_at"] == "2026-10-09T19:23:07Z"
    assert {r["name"] for r in doc["source"]["raw"]} == {"noaa-mlo", "world"}
    assert all(store.exists(r["key"]) for r in doc["source"]["raw"])  # raw archive

    catalog = get_json(store, catalog_key("climatedata"))[0]
    # The catalog lists every climatedata contract; find this one by id rather than by position.
    entry = next(d for d in catalog["datasets"] if d["id"] == "co2-monthly")
    assert entry["current"] == result.version
    assert entry["coverage"]["end"] == "2026-09"

    s = state(store)
    assert s["consecutive_failures"] == 0 and s["blocked_version"] is None
    assert s["checked_at"] == "2026-10-09T14:23:00Z"


def test_unchanged_upstream_writes_only_state(contract, store, upstream):
    first = run_dataset(contract, store, fetcher=upstream, now=at(9))
    writes_before = store.writes
    second = run_dataset(contract, store, fetcher=upstream, now=at(10))
    assert second.outcome == "unchanged"
    assert second.version == first.version
    assert store.writes == writes_before + 1  # just the state file
    assert all(etag is not None for _, etag in upstream.requests[-2:])  # conditional GETs were sent
    assert state(store)["checked_at"] == "2026-10-10T14:23:00Z"


def test_regenerated_file_with_same_data_is_unchanged(contract, store, upstream):
    run_dataset(contract, store, fetcher=upstream, now=at(9))
    upstream.replace(MLO_URL, b"Fri Oct  9 13:08:07 2026", b"Sat Oct 10 02:00:00 2026")
    result = run_dataset(contract, store, fetcher=upstream, now=at(10))
    assert result.outcome == "unchanged"


def test_new_month_publishes_new_version(contract, store, upstream):
    first = run_dataset(contract, store, fetcher=upstream, now=at(9))
    upstream.replace(GL_URL, b"2026,7,2026.542,426.10,0.10,427.55,0.06\n",
                     b"2026,7,2026.542,426.10,0.10,427.55,0.06\n2026,8,2026.625,425.21,0.10,427.70,0.06\n")
    second = run_dataset(contract, store, fetcher=upstream, now=at(12))
    assert second.outcome == "published"
    assert second.version != first.version
    m = manifest(store)
    assert m["current"] == second.version
    assert m["previous"] == [first.version]
    assert m["snapshots"] == {"2026-10": first.version}  # first version of the month is the snapshot
    assert m["rev"] == 2


def test_bad_data_is_quarantined_and_old_version_keeps_serving(contract, store, upstream):
    good = run_dataset(contract, store, fetcher=upstream, now=at(9))
    upstream.replace(MLO_URL, b"2026,9,2026.7083,426.07", b"2026,9,2026.7083,4260.70")
    bad = run_dataset(contract, store, fetcher=upstream, now=at(12))
    assert bad.outcome == "blocked"

    m = manifest(store)
    assert m["current"] == good.version
    assert m["quarantined"] == [bad.version]
    s = state(store)
    assert s["blocked_version"] == bad.version
    assert "outside [250.0, 600.0]" in s["last_error"]

    # Still blocked on the next run with the same bad data.
    assert run_dataset(contract, store, fetcher=upstream, now=at(13)).outcome == "blocked"
    assert manifest(store)["quarantined"] == [bad.version]  # not duplicated

    # The source fixes the value: publishes and clears the block.
    upstream.replace(MLO_URL, b"2026,9,2026.7083,4260.70", b"2026,9,2026.7083,426.07")
    fixed = run_dataset(contract, store, fetcher=upstream, now=at(14))
    assert fixed.outcome in ("published", "unchanged")
    assert state(store)["blocked_version"] is None


def test_promote_a_reviewed_quarantined_version(contract, store, upstream):
    run_dataset(contract, store, fetcher=upstream, now=at(9))
    upstream.replace(MLO_URL, b"2026,9,2026.7083,426.07", b"2026,9,2026.7083,4260.70")
    bad = run_dataset(contract, store, fetcher=upstream, now=at(12))
    with pytest.raises(ValueError):
        set_current(store, contract, bad.version, allow_quarantined=False, now=at(12, 15))
    m = set_current(store, contract, bad.version, allow_quarantined=True, now=at(12, 15))
    assert m["current"] == bad.version and m["quarantined"] == []
    assert state(store)["blocked_version"] is None


def test_rollback_to_previous_version(contract, store, upstream):
    first = run_dataset(contract, store, fetcher=upstream, now=at(9))
    upstream.replace(GL_URL, b"426.10,0.10", b"426.11,0.10")
    second = run_dataset(contract, store, fetcher=upstream, now=at(12))
    assert second.outcome == "published"
    m = set_current(store, contract, first.version, allow_quarantined=False, now=at(12, 16))
    assert m["current"] == first.version
    assert m["previous"][0] == second.version
    with pytest.raises(ValueError):
        set_current(store, contract, "2020-01-01.0000000000", allow_quarantined=False)


def test_concurrent_manifest_change_loses_the_race(contract, store, upstream):
    run_dataset(contract, store, fetcher=upstream, now=at(9))
    key = manifest_key("climatedata", "co2-monthly")
    body, etag = store.get(key)
    store.put(key, body.replace(b'"rev":1', b'"rev":99'), "application/json")  # someone else wrote
    with pytest.raises(PreconditionFailed):
        store.put(key, body, "application/json", if_match=etag)


def test_fetch_failure_counts_and_reraises(contract, store, upstream):
    run_dataset(contract, store, fetcher=upstream, now=at(9))

    def broken(url, etag, last_modified):
        raise ConnectionError("gml.noaa.gov unreachable")

    for day in (10, 11, 12):
        with pytest.raises(ConnectionError):
            run_dataset(contract, store, fetcher=broken, now=at(day))
    s = state(store)
    assert s["consecutive_failures"] == 3
    assert "unreachable" in s["last_error"]
    assert s["checked_at"] == "2026-10-09T14:23:00Z"  # last successful check, so "late" can fire

    assert run_dataset(contract, store, fetcher=upstream, now=at(13)).outcome == "unchanged"
    assert state(store)["consecutive_failures"] == 0


def test_state_and_manifest_are_plain_json(contract, store, upstream):
    run_dataset(contract, store, fetcher=upstream, now=at(9))
    for key in (manifest_key("climatedata", "co2-monthly"), state_key("climatedata", "co2-monthly")):
        json.loads(store.get(key)[0])


def test_a_collect_pipelines_raw_files_are_archived_in_parallel_and_in_order(store):
    """roll-calls returns ~3,000 raw files a run; archiving them one at a time took 17 minutes (2026-11-28)."""
    import threading
    import time
    import types

    from datasites_core.contracts import load_contract
    from datasites_core.publish import _collect

    class SlowStore:
        def __init__(self, inner):
            self.inner, self.active, self.peak, self.lock = inner, 0, 0, threading.Lock()

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def put(self, key, body, content_type, **kw):
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            time.sleep(0.02)  # a network round trip
            with self.lock:
                self.active -= 1
            return self.inner.put(key, body, content_type, **kw)

    files = {f"vote/house/119/2/{n}": f"<rollcall-vote>{n}</rollcall-vote>".encode() for n in range(1, 101)}
    files |= {f"empty/{n}": b"" for n in range(5)}  # same bytes, same key: archived once, by one writer
    module = types.SimpleNamespace(collect=lambda ctx: files)
    slow = SlowStore(store)
    bodies, upstream, _ = _collect(module, load_contract("electiondata/roll-calls"), slow, {"upstream": {}}, None, at(9))
    assert list(bodies) == list(files) and list(upstream) == list(files)  # same order as collect() returned
    assert all(store.exists(u["raw_key"]) for u in upstream.values())
    assert slow.peak > 1  # uploads overlapped
    assert len({u["raw_key"] for k, u in upstream.items() if k.startswith("empty/")}) == 1


def test_the_code_version_comes_from_github_then_git_then_nothing(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "0123456789abcdef")
    assert publish.git_sha() == "0123456"
    monkeypatch.delenv("GITHUB_SHA")
    monkeypatch.setattr(
        publish.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="abc1234\n"),
    )
    assert publish.git_sha() == "abc1234"

    def no_git(*args, **kwargs):
        raise OSError("no git")

    monkeypatch.setattr(publish.subprocess, "run", no_git)
    assert publish.git_sha() == "unknown"


def test_a_pipeline_outside_a_package_has_version_zero():
    assert (
        publish.pipeline_version(SimpleNamespace(__name__="loose_module.part"))
        == "loose_module 0.0.0"
    )


def test_switching_versions_needs_one_that_exists_and_an_unchanged_manifest(
    contract, store, upstream, monkeypatch
):
    with pytest.raises(ValueError, match="has never been published"):
        set_current(store, contract, "v", allow_quarantined=False)
    first = run_dataset(contract, store, fetcher=upstream, now=at(10)).version
    upstream.replace(
        GL_URL, b"2026,7,2026.542,426.10,0.10", b"2026,7,2026.542,426.11,0.10"
    )
    run_dataset(contract, store, fetcher=upstream, now=at(11))

    def lost(*args):
        raise PreconditionFailed("manifest")

    with monkeypatch.context() as m:
        m.setattr(publish, "write_manifest", lost)
        with pytest.raises(RuntimeError, match="run the command again"):
            set_current(store, contract, first, allow_quarantined=False)
    store.delete(version_key(contract.site, contract.id, first))
    with pytest.raises(ValueError, match=f"version document for {first} is missing"):
        set_current(store, contract, first, allow_quarantined=False)
