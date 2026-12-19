"""
The custody ledger is the product's core promise: any edit, deletion or reordering of history must be
detectable. These tests run the real write_custody / verify_chain code against an in-memory stand-in for
the database session, then tamper with the stored rows.
"""
import asyncio
import copy
import uuid

import pytest

from app.core import custody
from app.core.custody import GENESIS, verify_chain, write_custody

CASE = uuid.UUID("11111111-1111-1111-1111-111111111111")
OFFICER = uuid.UUID("22222222-2222-2222-2222-222222222222")


class _Result:
    def __init__(self, scalar=None, rows=None):
        self._scalar, self._rows = scalar, rows or []

    def scalar_one_or_none(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        return self._rows


class FakeDB:
    """Just enough of an AsyncSession for the ledger: an ordered list of rows plus a record of statements."""

    def __init__(self):
        self.rows = []
        self.statements = []

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params))
        if "pg_advisory_xact_lock" in sql:
            return _Result()
        if "LIMIT" in sql.upper():  # "latest entry hash" lookup
            return _Result(scalar=self.rows[-1].entry_hash if self.rows else None)
        return _Result(rows=list(self.rows))  # full chain read

    def add(self, row):
        self.rows.append(row)


def run(coro):
    return asyncio.run(coro)


def build_chain(n=4):
    db = FakeDB()
    for i in range(n):
        run(write_custody(db, CASE, OFFICER, f"action-{i}", "evidence", uuid.uuid4(), {"step": i}))
    return db


def test_first_entry_chains_to_genesis_and_each_entry_to_the_previous_one():
    db = build_chain(3)
    assert db.rows[0].prev_hash == GENESIS == "0" * 64
    assert db.rows[1].prev_hash == db.rows[0].entry_hash
    assert db.rows[2].prev_hash == db.rows[1].entry_hash
    assert len({r.entry_hash for r in db.rows}) == 3


def test_untouched_chain_verifies_and_reports_head():
    db = build_chain(4)
    result = run(verify_chain(db, CASE))
    assert result["intact"] is True
    assert result["entries"] == 4
    assert result["head"] == db.rows[-1].entry_hash


def test_empty_chain_is_intact():
    result = run(verify_chain(FakeDB(), CASE))
    assert result["intact"] is True and result["entries"] == 0


def test_writer_takes_a_per_case_lock_before_reading_the_previous_hash():
    """Without it two concurrent writers fork the chain and verification raises a false tamper alarm."""
    db = build_chain(1)
    first_sql, params = db.statements[0]
    assert "pg_advisory_xact_lock" in first_sql
    assert params == {"key": str(CASE)}


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda r: setattr(r, "action", "something-else"), id="action-edited"),
        pytest.param(lambda r: setattr(r, "detail", {"step": 999}), id="detail-edited"),
        pytest.param(lambda r: setattr(r, "actor_id", uuid.uuid4()), id="actor-swapped"),
        pytest.param(lambda r: setattr(r, "entry_hash", "f" * 64), id="hash-overwritten"),
    ],
)
def test_editing_any_field_of_an_entry_is_detected_at_that_entry(mutate):
    db = build_chain(4)
    mutate(db.rows[2])
    result = run(verify_chain(db, CASE))
    assert result["intact"] is False
    assert result["broken_at"] == 2


def test_deleting_an_entry_breaks_the_link_after_it():
    db = build_chain(4)
    del db.rows[1]
    result = run(verify_chain(db, CASE))
    assert result["intact"] is False
    assert result["broken_at"] == 1
    assert "previous-hash mismatch" in result["reason"]


def test_reordering_entries_is_detected():
    db = build_chain(4)
    db.rows[1], db.rows[2] = db.rows[2], db.rows[1]
    assert run(verify_chain(db, CASE))["intact"] is False


def test_dropping_the_first_entry_is_detected():
    db = build_chain(3)
    del db.rows[0]
    result = run(verify_chain(db, CASE))
    assert result["intact"] is False and result["broken_at"] == 0


def test_truncating_the_tail_is_not_detectable_from_the_chain_alone():
    """Documented limit: the chain proves history was not altered, not that the latest entries still exist.
    Anchoring the head hash elsewhere (e.g. the sealed certificate) is what covers this."""
    db = build_chain(4)
    del db.rows[-1]
    assert run(verify_chain(db, CASE))["intact"] is True


def test_payload_is_deterministic_and_sensitive_to_every_field():
    from datetime import datetime, timezone

    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    base = ("p" * 64, CASE, OFFICER, "a", "evidence", None, {"k": 1, "j": 2}, at)
    assert custody._payload(*base) == custody._payload(*base)
    reordered = ("p" * 64, CASE, OFFICER, "a", "evidence", None, {"j": 2, "k": 1}, at)
    assert custody._payload(*base) == custody._payload(*reordered), "key order must not change the hash"
    for index, changed in enumerate(["q" * 64, uuid.uuid4(), uuid.uuid4(), "b", "x", uuid.uuid4(), {"k": 2}, at.replace(year=2027)]):
        variant = list(copy.copy(base))
        variant[index] = changed
        assert custody._payload(*variant) != custody._payload(*base), f"field {index} not covered by the hash"


def test_non_latin_detail_survives_the_round_trip():
    db = FakeDB()
    run(write_custody(db, CASE, OFFICER, "statement", "evidence", None, {"note": "வணக்கம் 🙏"}))
    assert run(verify_chain(db, CASE))["intact"] is True
