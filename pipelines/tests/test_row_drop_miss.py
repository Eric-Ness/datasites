"""checks.row_drop_is_miss: a source that answers short for a few hours (Space-Track's GP query returned 16,218 of
~32,700 element sets at 03:19 UTC on 2026-12-15, and was whole again by 12:04) counts as a source miss under
--alert-after instead of blocking and paging at once."""

from dataclasses import replace
from functools import partial

import pytest

from datasites_core import cli
from datasites_core.contracts import ContractError, load_contract
from datasites_core.layout import manifest_key, state_key
from datasites_core.publish import run_dataset
from datasites_core.store import get_json

from conftest import GL_URL, MLO_URL, at

OLD_ROWS = b"1979,1,1979.042,336.56,0.10,335.92,0.09\n1979,2,1979.125,337.29,0.09,336.26,0.09\n"


@pytest.fixture
def lenient(contract):
    return replace(contract, checks=replace(contract.checks, row_drop_is_miss=True))


def manifest(store):
    return get_json(store, manifest_key("climatedata", "co2-monthly"))[0]


def state(store):
    return get_json(store, state_key("climatedata", "co2-monthly"))[0]


def go_short(upstream):
    upstream.replace(GL_URL, OLD_ROWS, b"")


def test_first_short_answer_is_a_miss_and_the_second_blocks(lenient, store, upstream):
    good = run_dataset(lenient, store, fetcher=upstream, now=at(9), alert_after=2)
    go_short(upstream)

    short = run_dataset(lenient, store, fetcher=upstream, now=at(10, 3), alert_after=2)
    assert short.outcome == "upstream-short"
    assert short.report.only_row_drop
    m = manifest(store)
    assert m["current"] == good.version  # the last good version keeps serving
    assert m["quarantined"] == [short.version]  # the short version is kept for review
    s = state(store)
    assert s["blocked_version"] is None  # the API reports "ok": the freshness check does not page
    assert s["consecutive_failures"] == 1
    assert s["checked_at"] == "2026-10-09T14:23:00Z"  # not advanced, so the next scheduled run retries
    assert s["last_error"].startswith("source answered short: row count fell")

    # Still short at the retry: the second miss in a row is a real block.
    again = run_dataset(lenient, store, fetcher=upstream, now=at(10, 6), alert_after=2)
    assert again.outcome == "blocked"
    assert again.version == short.version  # same content: the existing quarantined version
    assert manifest(store)["quarantined"] == [short.version]
    assert state(store)["blocked_version"] == short.version


def test_a_whole_answer_at_the_retry_publishes_and_resets(lenient, store, upstream):
    run_dataset(lenient, store, fetcher=upstream, now=at(9), alert_after=2)
    whole = upstream.bodies[GL_URL]
    go_short(upstream)
    assert run_dataset(lenient, store, fetcher=upstream, now=at(10, 3), alert_after=2).outcome == "upstream-short"

    upstream.bodies[GL_URL] = whole
    retry = run_dataset(lenient, store, fetcher=upstream, now=at(10, 6), alert_after=2)
    assert retry.outcome in ("published", "unchanged")
    s = state(store)
    assert s["consecutive_failures"] == 0 and s["blocked_version"] is None and s["last_error"] is None
    assert s["checked_at"] == "2026-10-10T06:23:00Z"


def test_without_the_flag_a_row_drop_blocks_at_once(contract, store, upstream):
    run_dataset(contract, store, fetcher=upstream, now=at(9), alert_after=2)
    go_short(upstream)
    assert run_dataset(contract, store, fetcher=upstream, now=at(10), alert_after=2).outcome == "blocked"


def test_without_alert_after_a_row_drop_blocks_at_once(lenient, store, upstream):
    run_dataset(lenient, store, fetcher=upstream, now=at(9))
    go_short(upstream)
    assert run_dataset(lenient, store, fetcher=upstream, now=at(10)).outcome == "blocked"


def test_a_row_drop_with_other_errors_blocks_at_once(lenient, store, upstream):
    run_dataset(lenient, store, fetcher=upstream, now=at(9), alert_after=2)
    go_short(upstream)
    upstream.replace(MLO_URL, b"2026,9,2026.7083,426.07", b"2026,9,2026.7083,4260.70")  # out of range too
    bad = run_dataset(lenient, store, fetcher=upstream, now=at(10), alert_after=2)
    assert bad.outcome == "blocked"
    assert not bad.report.only_row_drop


def test_cli_reports_the_miss_and_only_missed_retries_it(monkeypatch, lenient, store, upstream, capsys):
    monkeypatch.setattr(cli, "_refs", lambda target: [lenient.ref])
    monkeypatch.setattr(cli, "load_contract", lambda ref: lenient)
    monkeypatch.setattr(cli, "open_store", lambda target: store)
    monkeypatch.setattr(cli, "run_dataset", partial(run_dataset, fetcher=upstream, now=at(9)))
    assert cli.main(["run", lenient.ref, "--alert-after", "2"]) == 0
    capsys.readouterr()

    go_short(upstream)
    monkeypatch.setattr(cli, "run_dataset", partial(run_dataset, fetcher=upstream, now=at(10, 3)))
    assert cli.main(["run", lenient.ref, "--alert-after", "2"]) == 0
    out = capsys.readouterr().out
    assert '"outcome": "upstream-short"' in out and "upstream down 1" in out

    # The 06:19-style retry runs the missed dataset although it isn't due; still short: blocked, exit 2.
    monkeypatch.setattr(cli, "run_dataset", partial(run_dataset, fetcher=upstream, now=at(10, 6)))
    assert cli.not_due(lenient, store, at(10, 6))
    assert cli.main(["run", lenient.ref, "--only-missed", "--alert-after", "2"]) == 2


def test_only_missed_skips_a_healthy_dataset_without_a_request(monkeypatch, lenient, store, upstream, capsys):
    run_dataset(lenient, store, fetcher=upstream, now=at(9, 3))
    requests = len(upstream.requests)
    monkeypatch.setattr(cli, "_refs", lambda target: [lenient.ref])
    monkeypatch.setattr(cli, "load_contract", lambda ref: lenient)
    monkeypatch.setattr(cli, "open_store", lambda target: store)
    monkeypatch.setattr(cli, "run_dataset", partial(run_dataset, fetcher=upstream, now=at(10, 6)))
    assert cli.main(["run", lenient.ref, "--only-missed", "--alert-after", "2"]) == 0
    assert '"outcome": "not-missed"' in capsys.readouterr().out
    assert len(upstream.requests) == requests


def test_the_flag_needs_a_row_ratio(tmp_path, monkeypatch):
    datasets = tmp_path / "contracts" / "sites" / "testsite" / "datasets"
    datasets.mkdir(parents=True)
    (datasets / "t.yaml").write_text(
        "id: t\nversion: 1\ntitle: T\ndescription: d\npipeline: datasites_climate.noaa_gml_co2\n"
        "check_every: P1D\ncadence: P1D\nsla: P2D\n"
        "source: {id: s, name: s, url: 'https://x', license: CC0-1.0, commercial_ok: true, attribution: a}\n"
        "schema: [{name: date, type: month}, {name: value, type: float}]\n"
        "series: {t: T}\nlocations: {world: World}\nchecks: {row_drop_is_miss: true}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DATASITES_ROOT", str(tmp_path))
    with pytest.raises(ContractError, match="row_drop_is_miss needs checks.rows_min_ratio"):
        load_contract("testsite/t")


def test_gp_current_opts_in():
    gp = load_contract("satellitedata/gp-current")
    assert gp.checks.row_drop_is_miss and gp.checks.rows_min_ratio == 0.95
