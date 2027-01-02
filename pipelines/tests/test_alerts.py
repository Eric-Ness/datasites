"""The report an ingest run sends to the monitor: whose problem a failure is, and nothing secret."""

from datetime import timedelta
from functools import partial

import httpx
import pytest

from datasites_core import alerts, cli
from datasites_core.publish import load_state, run_dataset, save_state

from conftest import MLO_URL, at

REQUEST = httpx.Request("GET", "https://api.example.test/v2/gdp?key=sekret-value-1")


def status(code):
    return httpx.HTTPStatusError(f"{code} for url {REQUEST.url}", request=REQUEST, response=httpx.Response(code, request=REQUEST))


def chained(err, cause):
    err.__cause__ = cause
    return err


@pytest.mark.parametrize(
    "err, kind, said",
    [
        (httpx.ConnectError("x", request=REQUEST), alerts.DOWN, "api.example.test: ConnectError"),
        (httpx.ReadTimeout("x"), alerts.DOWN, "the source: ReadTimeout"),
        (status(503), alerts.DOWN, "api.example.test answered 503"),
        (status(429), alerts.DOWN, "api.example.test answered 429"),
        (status(410), alerts.CHANGED, "api.example.test answered 410"),
        (status(400), alerts.CHANGED, "api.example.test answered 400"),
        (chained(status(400), status(503)), alerts.DOWN, "api.example.test answered 400"),
        (chained(RuntimeError("Census ACS 2024"), status(404)), alerts.CHANGED, "api.example.test answered 404"),
        (ValueError("bad\n column"), alerts.OURS, "ValueError: bad column"),
    ],
)
def test_whose_problem_an_error_is(err, kind, said):
    assert alerts.classify(err) == kind
    assert alerts.describe(err) == said


def test_secrets_never_leave(monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "sekret-value-1")
    monkeypatch.setenv("SHORT_KEY", "a")
    assert alerts.redact("x?key=sekret-value-1 a") == "x?key=*** a"
    assert "sekret" not in alerts.describe(ValueError(f"no data from {REQUEST.url}"))


def test_the_public_last_error_has_no_secret(monkeypatch, contract, store):
    monkeypatch.setenv("TEST_API_KEY", "sekret-value-1")

    def refuse(*_args):
        raise status(403)

    with pytest.raises(httpx.HTTPStatusError):
        run_dataset(contract, store, fetcher=refuse, now=at(9))
    assert "key=***" in load_state(store, contract)["last_error"]


def test_the_report_leads_with_the_worst_problem_and_keeps_the_run_link():
    report = alerts.RunReport(checked=2)
    report.failed = [alerts.Trouble("s/a", alerts.DOWN, "x answered 503", 2), alerts.Trouble("s/b", alerts.CHANGED, "y answered 410", 2)]
    report.retrying = [alerts.Trouble("s/c", alerts.DOWN, "z: ReadTimeout", 1)]
    text = report.text("https://example.test/run/1")
    assert text.startswith(alerts.HEADLINES[alerts.CHANGED])
    assert text.index("s/b") < text.index("s/a [source-down]: x answered 503 (2 runs in a row)") < text.index("trying again") < text.index("s/c")
    assert text.endswith("Run: https://example.test/run/1\n")
    report.failed = [alerts.Trouble(f"s/{i}", alerts.OURS, "e" * 300) for i in range(20)]
    long = report.text("https://example.test/run/1")
    assert len(long) <= alerts.MAX_REPORT + 1 and long.startswith("Needs a look") and long.endswith("run/1\n")


@pytest.fixture
def run(monkeypatch, contract, store, upstream, tmp_path):
    """datasites run over one dataset; returns (exit code, report)."""
    for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.delenv(name, raising=False)  # set in CI, where the report would end with a link to the run
    monkeypatch.setattr(cli, "_refs", lambda _target: [contract.ref])
    monkeypatch.setattr(cli, "load_contract", lambda _ref: contract)
    monkeypatch.setattr(cli, "open_store", lambda _target: store)

    def go(day, *flags, fetcher=upstream):
        monkeypatch.setattr(cli, "run_dataset", partial(run_dataset, fetcher=fetcher, now=at(day)))
        path = tmp_path / "report.txt"
        code = cli.main(["run", contract.ref, "--alert-after", "2", "--report", str(path), *flags])
        return code, path.read_text(encoding="utf-8")

    return go


def test_a_first_400_is_retried_and_the_second_pages_with_the_reason(run):
    def refuse(*_args):
        raise status(400)

    code, text = run(9, "--force")
    assert code == 0 and text == "OK: 1 datasets checked.\n"
    code, text = run(10, "--force", fetcher=refuse)
    assert code == 0 and text.startswith("OK: 0 datasets") and "trying again" in text
    code, text = run(11, "--force", fetcher=refuse)
    assert code == 1
    assert text.startswith("Needs a fix: a source moved") and "api.example.test answered 400 (2 runs in a row)" in text


def test_an_error_of_our_own_pages_at_once(run):
    def broken(*_args):
        raise ValueError("unexpected column")

    code, text = run(9, "--force", fetcher=broken)
    assert code == 1 and text.startswith("Needs a look") and "ValueError: unexpected column" in text


def test_a_blocked_dataset_stays_failed_until_it_is_fixed(run, upstream):
    """A retry run or an early run that skipped it would end green and mark the ingest check as recovered."""
    run(9, "--force")
    upstream.replace(MLO_URL, b"2026,9,2026.7083,426.07", b"2026,9,2026.7083,4260.70")
    code, text = run(10, "--force")
    assert code == 2 and "Needs a fix" in text and "failed our checks: value" in text
    assert run(10, "--only-missed")[0] == 2
    assert run(10)[0] == 2  # checked minutes ago, but blocked, so due


def test_due_slack_lets_a_weekly_run_follow_a_late_retry(contract, store):
    from dataclasses import replace

    weekly = replace(contract, check_every="P7D")
    save_state(store, contract, {"checked_at": "2026-10-14T14:23:00Z"})  # Wednesday's retry
    assert cli.not_due(weekly, store, at(20))  # Tuesday, six days later
    assert not cli.not_due(weekly, store, at(20), timedelta(days=2))
    assert cli.not_due(weekly, store, at(15), timedelta(days=2))
    daily = replace(contract, check_every="P1D")
    assert cli.not_due(daily, store, at(14, 20), timedelta(days=2))  # never more than half of check_every
