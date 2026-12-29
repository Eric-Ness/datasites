"""The datasites command: which datasets run, what it reports, and its exit codes."""

import json
from types import SimpleNamespace

import pytest

from datasites_core import cli, geo
from datasites_core.contracts import ContractError
from datasites_core.layout import state_key
from datasites_core.publish import RunResult, run_dataset
from datasites_core.store import put_json
from datasites_core.validate import Report

from conftest import GL_URL, at


@pytest.fixture
def run(monkeypatch, contract, store, capsys):
    """Runs the command over one dataset whose run ends with `result`, and returns (exit code, stdout, stderr)."""
    calls = []

    def go(*args, result=None, target=contract.ref):
        def run_one(c, s, **options):
            calls.append(options)
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(cli, "run_dataset", run_one)
        code = cli.main(["run", target, *args])
        return code, *capsys.readouterr()

    monkeypatch.setattr(cli, "open_store", lambda target: store)
    go.calls = calls
    return go


def result(contract, outcome, **report):
    return RunResult(contract.ref, outcome, "2026-10-21.abc", Report(**report), 3)


def test_a_site_name_means_all_its_datasets():
    refs = cli._refs("climatedata")
    assert "climatedata/co2-monthly" in refs and all(
        r.startswith("climatedata/") for r in refs
    )
    assert cli._refs("climatedata/co2-monthly") == ["climatedata/co2-monthly"]
    with pytest.raises(ContractError, match="no datasets found for site 'nope'"):
        cli._refs("nope")


def test_exit_codes_tell_published_blocked_and_broken_apart(run, contract):
    code, out, _ = run(result=result(contract, "published"))
    assert code == 0 and "RUN OK 1 datasets (published 1, unchanged 0" in out
    assert run(result=result(contract, "unchanged"))[0] == 0
    assert run(result=result(contract, "blocked", errors=["bad"]))[0] == 2
    code, _, err = run(result=ValueError("bad column"))
    assert code == 1 and json.loads(err)["error"] == "bad column"
    code, _, err = run(target="nope")
    assert code == 1 and err == "error: no datasets found for site 'nope'\n"


def test_a_run_links_to_the_github_run_that_made_it(run, contract, monkeypatch):
    for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    run(result=result(contract, "published"))
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_RUN_ID", "7")
    run(result=result(contract, "published"))
    assert [c["run_url"] for c in run.calls] == [
        None,
        "https://github.com/o/r/actions/runs/7",
    ]


def test_a_dataset_checked_recently_is_skipped_unless_forced(run, contract, store):
    put_json(
        store,
        state_key(contract.site, contract.id),
        {"checked_at": "2999-01-01T00:00:00Z"},
    )
    code, out, _ = run(result=result(contract, "published"))
    assert (
        code == 0
        and '"outcome": "not-due"' in out
        and "not due 1" in out
        and run.calls == []
    )
    run("--force", result=result(contract, "published"))
    assert len(run.calls) == 1


def test_a_retry_run_touches_only_datasets_that_missed(run, contract, store):
    code, out, _ = run("--only-missed", result=result(contract, "published"))
    assert code == 0 and '"outcome": "not-missed"' in out and run.calls == []
    put_json(
        store,
        state_key(contract.site, contract.id),
        {"checked_at": "2999-01-01T00:00:00Z", "consecutive_failures": 1},
    )
    run("--only-missed", result=result(contract, "published"))
    assert len(run.calls) == 1  # due or not


def test_a_short_answer_waits_for_the_next_run_and_is_in_the_summary(
    run, contract, tmp_path
):
    summary = tmp_path / "summary.md"
    code, out, _ = run(
        "--summary",
        str(summary),
        result=result(
            contract, "upstream-short", errors=["row count fell from 9 to 2"]
        ),
    )
    assert code == 0 and "upstream down 1" in out
    run(
        "--summary",
        str(summary),
        result=result(contract, "published", warnings=["one", "two"]),
    )
    run(
        "--summary",
        str(summary),
        result=result(contract, "blocked", errors=["bad"], warnings=["one"]),
    )
    run("--summary", str(summary), result=ValueError("broken"))
    rows = [
        line
        for line in summary.read_text(encoding="utf-8").splitlines()
        if contract.ref in line
    ]
    assert rows == [
        f"| {contract.ref} | upstream down (not alerting yet) | | | row count fell from 9 to 2 |",
        f"| {contract.ref} | published | 2026-10-21.abc | 3 | one; two |",
        f"| {contract.ref} | blocked | 2026-10-21.abc | 3 | bad |",
        f"| {contract.ref} | error | | | ValueError: broken |",
    ]


def test_rollback_and_promote_move_the_current_version(
    monkeypatch, contract, store, upstream, capsys
):
    monkeypatch.setattr(cli, "open_store", lambda target: store)
    first = run_dataset(contract, store, fetcher=upstream, now=at(10)).version
    upstream.replace(
        GL_URL, b"2026,7,2026.542,426.10,0.10", b"2026,7,2026.542,426.11,0.10"
    )
    assert run_dataset(contract, store, fetcher=upstream, now=at(11)).version != first
    assert cli.main(["rollback", contract.ref, first]) == 0
    assert json.loads(capsys.readouterr().out)["current"] == first
    upstream.replace(
        GL_URL, b"2026,7,2026.542,426.11,0.10", b"2026,7,2026.542,9999.0,0.10"
    )
    bad = run_dataset(contract, store, fetcher=upstream, now=at(12))
    assert bad.outcome == "blocked"
    assert (
        cli.main(["rollback", contract.ref, bad.version]) == 1
    )  # only promote may choose a quarantined version
    assert "is not a previous, snapshot version" in capsys.readouterr().err
    assert cli.main(["promote", contract.ref, bad.version]) == 0
    assert json.loads(capsys.readouterr().out)["current"] == bad.version


def test_geo_check_fails_until_build_has_written_the_registry(
    monkeypatch, tmp_path, capsys
):
    doc = {
        "sources": [],
        "locations": [{"id": "world", "level": "world", "name": "World"}],
    }
    monkeypatch.setattr(geo, "build", lambda: doc)
    monkeypatch.setattr(geo, "cldr_license", lambda: "license text")
    monkeypatch.setattr(geo, "package_dir", lambda: tmp_path)
    (tmp_path / "src").mkdir()
    geo.load.cache_clear()
    try:
        assert cli.main(["geo", "check"]) == 1
        assert (
            "out of date (1 world, 0 country, 0 us-state, 0 us-county)"
            in capsys.readouterr().err
        )
        assert cli.main(["geo", "build"]) == 0
        assert (
            geo.location("world") == doc["locations"][0]
            and geo.location("atlantis") is None
        )
        assert (tmp_path / "LICENSE-CLDR.txt").read_text() == "license text"
        assert cli.main(["geo", "check"]) == 0
    finally:
        geo.load.cache_clear()  # the real registry is read again by the next test


@pytest.mark.parametrize(
    "flags, expired, deleted",
    [([], "expired", "deleted"), (["--dry-run"], "would expire", "would delete")],
)
def test_gc_lists_what_it_removed(monkeypatch, store, capsys, flags, expired, deleted):
    from datasites_core import retention

    asked = []

    def collect(s, *, dry_run):
        asked.append(dry_run)
        return retention.GcReport(
            versions_kept=1, versions_deleted=["a/b@v"], objects_deleted=["blobs/x"]
        )

    monkeypatch.setattr(cli, "open_store", lambda target: store)
    monkeypatch.setattr(retention, "collect_garbage", collect)
    assert cli.main(["gc", *flags]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == [f"{expired}  a/b@v", f"{deleted}  blobs/x"]
    assert lines[2].startswith(
        "DRY RUN GC OK"
        if flags
        else "GC OK (1 versions kept, 1 expired; 1 unreferenced"
    )
    assert asked == [bool(flags)]


def test_lint_imports_every_pipeline_a_contract_names(monkeypatch, contract, capsys):
    assert cli.main(["lint", "--site", "climatedata"]) == 0
    out = capsys.readouterr().out
    assert (
        "ok  climatedata/co2-monthly  [series] (LicenseRef-US-Government-Work, commercial_ok=True)"
        in out
    )
    assert out.splitlines()[-1].endswith("contracts valid")
    assert cli.main(["lint", "--site", "nope"]) == 1
    broken = SimpleNamespace(pipeline="datasites_core.no_such_module")
    monkeypatch.setattr(cli, "all_contracts", lambda: [broken])
    with pytest.raises(ModuleNotFoundError):
        cli.main(["lint"])
