"""Prepare private credentials, initialize a dedicated MySQL DB, enable services."""

import argparse
import csv
import json
import re
import secrets
import shutil
import subprocess
from datetime import date
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values, set_key
from sqlalchemy import inspect
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.analytics.store import (
    AnalyticsRepository,
    write_snapshot,
)

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "artifacts/metadata-stack/services.env"


def existing_snapshot(repository):
    """Only a database without tables is eligible for automatic sample import."""
    try:
        with repository.engine.connect() as connection:
            if not inspect(connection).get_table_names():
                return None
        return repository.info()
    except (AppError, SQLAlchemyError):
        # A missing/corrupt snapshot or a temporary connection failure does not
        # prove that the database is empty. Never replace data on that basis.
        raise SystemExit(
            "无法确认专用库快照，未写入样例。请检查连接和已有表；"
            "已有表但没有有效快照时，按教程人工审核后显式导入。"
        ) from None


def private_values():
    PRIVATE.parent.mkdir(parents=True, exist_ok=True)
    if not PRIVATE.exists():
        PRIVATE.write_text(
            "".join(
                key + "=" + secrets.token_hex(32) + "\n"
                for key in [
                    "ANALYTICS_MYSQL_ROOT_PASSWORD",
                    "ANALYTICS_MYSQL_WRITE_PASSWORD",
                    "ANALYTICS_MYSQL_READ_PASSWORD",
                ]
            ),
            encoding="utf-8",
        )
    values = dotenv_values(PRIVATE)
    if any(
        not re.fullmatch(r"[a-f0-9]{64}", values.get(key, ""))
        for key in [
            "ANALYTICS_MYSQL_ROOT_PASSWORD",
            "ANALYTICS_MYSQL_WRITE_PASSWORD",
            "ANALYTICS_MYSQL_READ_PASSWORD",
        ]
    ):
        raise SystemExit("请使用本脚本生成的私有数据库凭据；未输出凭据。")
    return values


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument(
        "--sample-data",
        action="store_true",
        help="明确导入仓库的合成汇总样例，仅在新库没有快照时执行",
    )
    args = parser.parse_args()
    private = private_values()
    if args.prepare_only:
        print("私有凭据已准备，保存在Git忽略目录；现可启动Compose。")
        return
    # SQL goes to stdin, never shell arguments or user-facing output. Only a
    # generated hex password is interpolated, and no other DB/user is modified.
    sql = f"CREATE USER IF NOT EXISTS 'analytics_reader'@'%' IDENTIFIED BY '{private['ANALYTICS_MYSQL_READ_PASSWORD']}';\nGRANT SELECT ON diabetes_analytics.* TO 'analytics_reader'@'%';\n"
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(PRIVATE),
            "-f",
            str(ROOT / "deploy/compose.analytics.yml"),
            "exec",
            "-T",
            "mysql",
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot --default-character-set=utf8mb4',
        ],
        input=sql.encode(),
        capture_output=True,
    )
    if result.returncode:
        raise SystemExit(
            "MySQL账号初始化失败；请确认专用MySQL服务已就绪。未输出原始错误或凭据。"
        )

    def url(user, password):
        return URL.create(
            "mysql+pymysql",
            username=user,
            password=password,
            host="127.0.0.1",
            port=13306,
            database="diabetes_analytics",
            query={"charset": "utf8mb4"},
        ).render_as_string(hide_password=False)

    read_url = url("analytics_reader", private["ANALYTICS_MYSQL_READ_PASSWORD"])
    write_url = url("analytics_writer", private["ANALYTICS_MYSQL_WRITE_PASSWORD"])
    repo = AnalyticsRepository(read_url)
    try:
        source = existing_snapshot(repo)
        if source is None:
            if not args.sample_data:
                raise SystemExit(
                    "专用新库尚无快照；请显式指定--sample-data，或先导入审核后的汇总资料。"
                )
            with (ROOT / "examples/analytics_synthetic.csv").open(
                encoding="utf-8-sig", newline=""
            ) as stream:
                rows = list(csv.DictReader(stream))
            for row in rows:
                for name in ("screenings", "marked", "followups"):
                    row[name] = int(row[name])
            source = write_snapshot(
                write_url,
                rows,
                "synthetic_demo",
                date(2026, 10, 22),
                "仓库合成筛查队列，仅用于问数、检索及图表学习；无真实患者数据",
            )
        catalog = repo.catalog()
        assert repo.engine.dialect.name == "mysql" and catalog["origin"] == "mysql"
    finally:
        repo.close()
    env_file = ROOT / ".env"
    shutil.copy2(env_file, PRIVATE.parent / ("app-before-" + uuid4().hex[:10] + ".env"))
    for key, value in {
        "ANALYTICS_READ_URL": read_url,
        "ANALYTICS_WRITE_URL": write_url,
        "ELASTICSEARCH_URL": "http://127.0.0.1:19200",
        "METADATA_INDEX": "diabetes-metadata-v2",
        "TEI_BASE_URL": "http://127.0.0.1:18081",
        "TEI_LARGE_URL": "http://127.0.0.1:18082",
        "KIBANA_URL": "http://127.0.0.1:15601",
        "BGE_M3_KEEP_LOADED": "0",
    }.items():
        set_key(env_file, key, value)
    print(
        json.dumps(
            {
                "status": "configured",
                "database": "mysql",
                "source": source["source"],
                "rows": source["rows"],
                "catalog_fields": len(catalog["fields"]),
                "catalog_metrics": len(catalog["metrics"]),
            },
            ensure_ascii=True,
        )
    )


if __name__ == "__main__":
    main()
