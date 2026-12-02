"""Build approved warehouse and metadata from an existing aggregate snapshot."""

import argparse
import json
from datetime import date

from sqlalchemy import create_engine, select

from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.analytics.meta_builder import (
    DEFAULT_CONFIG,
    MetaBase,
    build_meta,
)
from diabetes_platform.infrastructure.analytics.store import (
    dataset_info,
    health_daily,
    metadata,
    validate_rows,
    warehouse_tables,
)
from diabetes_platform.infrastructure.analytics.warehouse import write_warehouse


def build(url, config=DEFAULT_CONFIG):
    engine = create_engine(url, hide_parameters=True)
    try:
        # No sample initialization and no replacement of existing health_daily.
        metadata.create_all(engine)
        MetaBase.metadata.create_all(engine)
        with engine.begin() as connection:
            source = (
                connection.execute(select(dataset_info).where(dataset_info.c.id == 1))
                .mappings()
                .first()
            )
            rows = [
                dict(row) for row in connection.execute(select(health_daily)).mappings()
            ]
            if not source or len(rows) != source["rows"]:
                raise AppError("缺少完整业务快照，未写入样例或发布元数据", 409)
            validate_rows(rows, date.fromisoformat(source["data_as_of"]))
            write_warehouse(connection, warehouse_tables, rows, source["data_as_of"])
            result = build_meta(connection, source["sha256"], config)
        return {
            "status": "published",
            "tables": len(result["tables"]),
            "columns": len(result["columns"]),
            "metrics": len(result["metrics"]),
            "relations": len(result["relations"]),
            "snapshot_sha": result["snapshot_sha"],
            "catalog_sha": result["sha256"],
        }
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = parser.parse_args()
    print(
        json.dumps(
            build(Settings().analytics_write_url, args.config), ensure_ascii=False
        )
    )
