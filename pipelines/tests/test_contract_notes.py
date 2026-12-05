"""Contract notes: the "Read with care" list carried into the registry, the API and the dataset pages."""

from __future__ import annotations

import pytest

from datasites_core.contracts import ContractError, all_contracts, parse_contract

BASE = {
    "id": "example",
    "version": 1,
    "kind": "table",
    "title": "Example",
    "description": "An example.",
    "pipeline": "datasites_example.example",
    "check_every": "P1D",
    "cadence": "P1D",
    "sla": "P2D",
    "source": {
        "id": "example",
        "name": "Example",
        "url": "https://example.org",
        "license": "CC0-1.0",
        "commercial_ok": True,
        "attribution": "Example.",
    },
    "schema": [{"name": "id", "type": "str"}],
    "key": ["id"],
}


def test_no_notes_is_an_empty_tuple():
    assert parse_contract("site", BASE, "test").notes == ()


def test_notes_keep_their_order_and_collapse_whitespace():
    c = parse_contract("site", {**BASE, "notes": ["First,  with\n  a wrapped line.", "Second."]}, "test")
    assert c.notes == ("First, with a wrapped line.", "Second.")


@pytest.mark.parametrize("bad", ["one string", [""], ["  "], [3], [None], {"a": "b"}])
def test_bad_notes_are_rejected(bad):
    with pytest.raises(ContractError, match="note"):
        parse_contract("site", {**BASE, "notes": bad}, "test")


def test_every_contract_loads_and_notes_are_sentences():
    contracts = all_contracts()
    with_notes = [c for c in contracts if c.notes]
    assert with_notes, "no contract has notes"
    for c in with_notes:
        for note in c.notes:  # whole sentences, not fragments left by a bad wrap
            assert note.endswith((".", ")", '"')), f"{c.ref}: {note!r}"
