"""Local, content-free dashboard counters and calendar boundaries."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from collie_core.db import CollieDB
from collie_core.db_domains import providers
from collie_core.ipc.server import CollieIPCServer


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("COLLIE_TIMEZONE", "Asia/Kathmandu")
    database = CollieDB(tmp_path / "usage.db")
    database.upsert_provider("private-id", name="private-name", auth_type="api_key")
    try:
        yield database
    finally:
        database.close()


def at(monkeypatch: pytest.MonkeyPatch, utc: str) -> None:
    instant = datetime.fromisoformat(utc).replace(tzinfo=UTC)
    monkeypatch.setattr(providers, "_usage_now", lambda: instant)


def test_local_midnight_monday_new_year(db, monkeypatch):
    # Kathmandu is 5h45 ahead. Both turns are on the same UTC day.
    at(monkeypatch, "2023-12-31T18:14:59")
    db.record_usage("private-id", tokens=12)
    at(monkeypatch, "2023-12-31T18:15:00")
    db.record_usage("private-id", tokens=34)
    data = db.usage_dashboard()
    for key, count in (("hourly", 24), ("daily", 7), ("weekly", 8), ("monthly", 12)):
        assert len(data[key]) == count
        assert data[key][-1]["start"] == "2024-01-01T00:00:00+05:45"
        assert [bucket["tokens"] for bucket in data[key]] == [0] * (count - 2) + [12, 34]
    assert db.usage_this_month() == {"messages": 1, "tokens": 34}
    assert not data["has_legacy"]


@pytest.mark.parametrize(
    "before, after, labels",
    [
        ("2025-11-02T05:59", "2025-11-02T06:00", ["01:00:00-04:00", "01:00:00-05:00"]),
        ("2025-03-09T06:59", "2025-03-09T07:00", ["01:00:00-05:00", "03:00:00-04:00"]),
    ],
)
def test_elapsed_hours_across_dst(db, monkeypatch, before, after, labels):
    monkeypatch.setenv("COLLIE_TIMEZONE", "America/New_York")
    at(monkeypatch, before)
    db.record_usage("private-id", tokens=1)
    at(monkeypatch, after)
    db.record_usage("private-id", tokens=2)
    data = db.usage_dashboard()
    assert [b["start"].split("T")[1] for b in data["hourly"][-2:]] == labels
    assert [b["tokens"] for b in data["hourly"][-2:]] == [1, 2]
    assert data["daily"][-1]["tokens"] == 3


def test_legacy_daily_and_new_counts_are_disjoint(db, monkeypatch):
    at(monkeypatch, "2024-02-29T12:15")
    with db._write() as conn:
        conn.execute("INSERT INTO usage VALUES ('old', 'private-id', '2024-02-29', 8, 99)")
    data = db.usage_dashboard()
    assert data["has_legacy"]
    assert all(bucket["messages"] == bucket["tokens"] == 0 for bucket in data["hourly"])
    assert not data["hourly"][0]["legacy"]
    assert data["hourly"][-1]["legacy"]

    db.record_usage("private-id", tokens=15)
    data = db.usage_dashboard()
    assert sum(b["tokens"] for b in data["hourly"]) == 15
    assert data["hourly"][-1]["legacy"]
    for period in ("daily", "weekly", "monthly"):
        current = data[period][-1]
        assert current["legacy"] and current["incomplete"]
        assert (current["messages"], current["tokens"]) == (9, 114)
    assert db.usage_this_month("private-id") == {"messages": 9, "tokens": 114}
    db.delete_provider("private-id")
    assert not db.usage_dashboard()["has_legacy"]
    assert db.usage_this_month() == {"messages": 0, "tokens": 0}


async def test_ipc_only_reveals_totals_and_token_gaps(db, monkeypatch):
    at(monkeypatch, "2025-01-01T14:00")
    db.upsert_provider("second", name="other-provider", auth_type="api_key")
    db.record_usage("private-id", tokens=0)
    assert not db.usage_dashboard()["hourly"][-1]["incomplete"]
    db.record_usage("private-id", tokens=None)
    db.record_usage("private-id", tokens=3)
    db.record_usage("second", tokens=5, incomplete=True)
    assert db.usage_this_month("second") == {"messages": 1, "tokens": 5}
    server = CollieIPCServer(db, port=0)
    dashboard = await server._cmd_get_usage_dashboard(None, {})
    assert "private" not in json.dumps(dashboard)
    assert "other-provider" not in json.dumps(dashboard)
    for key in ("hourly", "daily", "weekly", "monthly"):
        bucket = dashboard[key][-1]
        assert bucket["messages"] == 4
        assert bucket["tokens"] == 8
        assert bucket["incomplete"] and not bucket["legacy"]
    assert "usage_hourly" not in db.export_all()
    db.clear_all()
    assert db.usage_dashboard()["monthly"][-1]["messages"] == 0


def test_legacy_utc_date_ahead_of_local_year(db, monkeypatch):
    monkeypatch.setenv("COLLIE_TIMEZONE", "America/New_York")
    at(monkeypatch, "2024-01-01T01:00")
    with db._write() as conn:
        conn.execute("INSERT INTO usage VALUES ('old', 'private-id', '2024-01-01', 8, 99)")
    db.record_usage("private-id", tokens=3)
    data = db.usage_dashboard()
    assert data["hourly"][-1]["legacy"]
    assert db.usage_this_month()["tokens"] == 3
    for key in ("daily", "weekly", "monthly"):
        assert data[key][-1]["start"] == "2024-01-01T00:00:00-05:00"
        assert [b["tokens"] for b in data[key][-2:]] == [3, 99]


def test_timezone_change_keeps_counts_by_hour_start(db, monkeypatch):
    at(monkeypatch, "2025-03-01T23:25")
    db.record_usage("private-id", tokens=3)
    monkeypatch.setenv("COLLIE_TIMEZONE", "UTC")
    data = db.usage_dashboard()
    assert data["hourly"][-1]["start"] == "2025-03-01T23:00:00+00:00"
    assert data["hourly"][-1]["tokens"] == 3
    assert data["daily"][-1]["tokens"] == 3
