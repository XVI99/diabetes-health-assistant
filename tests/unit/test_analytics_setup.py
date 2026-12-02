"""Sample initialization must never replace an existing or uncertain snapshot."""

from datetime import date
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, delete, inspect, text
from sqlalchemy.exc import OperationalError

from diabetes_platform.infrastructure.analytics.store import (
    AnalyticsRepository,
    dataset_info,
    write_snapshot,
)
from scripts.configure_analytics_stack import existing_snapshot


def test_empty_database_is_detected_without_creating_tables(tmp_path):
    repository = AnalyticsRepository(
        "sqlite:///" + (tmp_path / "empty.sqlite").as_posix()
    )
    try:
        assert existing_snapshot(repository) is None
        assert inspect(repository.engine).get_table_names() == []
    finally:
        repository.close()


def test_reviewed_snapshot_is_preserved_and_incomplete_snapshot_is_not_empty(tmp_path):
    url = "sqlite:///" + (tmp_path / "reviewed.sqlite").as_posix()
    rows = [
        {
            "day": "2026-10-01",
            "channel": "社区",
            "age_band": "60岁及以上",
            "screenings": 31,
            "marked": 5,
            "followups": 2,
        }
    ]
    original = write_snapshot(
        url, rows, "reviewed_aggregate_import", date(2026, 10, 1), "已审核测试汇总"
    )
    repository = AnalyticsRepository(url)
    writer = create_engine(url)
    try:
        assert existing_snapshot(repository)["sha256"] == original["sha256"]
        with writer.begin() as connection:
            connection.execute(delete(dataset_info))
        with pytest.raises(SystemExit, match="未写入样例"):
            existing_snapshot(repository)
        # Losing the manifest must not erase or replace the remaining data.
        with writer.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT screenings FROM health_daily")
                ).scalar_one()
                == 31
            )
    finally:
        repository.close()
        writer.dispose()


def test_connection_failure_is_not_treated_as_empty_database():
    repository = Mock()
    repository.engine.connect.side_effect = OperationalError(
        "SELECT 1", {}, Exception("unavailable")
    )
    with pytest.raises(SystemExit, match="未写入样例"):
        existing_snapshot(repository)
    repository.info.assert_not_called()
