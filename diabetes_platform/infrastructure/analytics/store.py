# 第5阶段实现；对应讲解见 doc/05 阶段教程。
"""Dedicated aggregate store; no access to user/questionnaire tables."""

import hashlib
import json
import logging
from datetime import date

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    event,
    func,
    insert,
    select,
    text,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.analytics.catalog_store import (
    define_catalog_tables,
    read_catalog,
    write_catalog,
)
from diabetes_platform.infrastructure.analytics.meta_builder import (
    MetaBase,
    QueryPublication,
    build_meta,
    verify_publication,
)
from diabetes_platform.infrastructure.analytics.warehouse import (
    define_warehouse,
    write_warehouse,
)

metadata = MetaData()
health_daily = Table(
    "health_daily",
    metadata,
    Column("day", String(10), primary_key=True),
    Column("channel", String(40), primary_key=True),
    Column("age_band", String(40), primary_key=True),
    Column("screenings", Integer, nullable=False),
    Column("marked", Integer, nullable=False),
    Column("followups", Integer, nullable=False),
)
dataset_info = Table(
    "dataset_info",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source", String(32), nullable=False),
    Column("data_as_of", String(10), nullable=False),
    Column("provenance", String(500), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("rows", Integer, nullable=False),
)

catalog_tables = define_catalog_tables(metadata)
warehouse_tables = define_warehouse(metadata)

# MySQL EXPLAIN emits an optimizer note containing expanded SQL parameter values.
# asyncmy logs server notes at WARNING; suppress that driver channel, while real
# database failures still propagate as exceptions to our bounded public errors.
logging.getLogger("asyncmy").setLevel(logging.ERROR)


def validate_rows(rows, data_as_of):
    if not 1 <= len(rows) <= 100000:
        raise AppError("导入须包含1至100000条汇总行", 422)
    keys = set()
    for row in rows:
        if set(row) != set(health_daily.c.keys()):
            raise AppError("CSV列与汇总表不一致", 422)
        try:
            day = date.fromisoformat(row["day"])
        except (ValueError, TypeError) as error:
            raise AppError("day必须是YYYY-MM-DD", 422) from error
        if day.isoformat() != row["day"] or day > data_as_of:
            raise AppError("日期非法或晚于统一统计截止日", 422)
        for name in ("channel", "age_band"):
            if (
                not isinstance(row[name], str)
                or not row[name].strip()
                or len(row[name]) > 40
            ):
                raise AppError("维度标签不能为空且最多40字符", 422)
            if row[name] != row[name].strip():
                raise AppError("维度标签不能含首尾空格", 422)
        for name in ("screenings", "marked", "followups"):
            value = row[name]
            if type(value) is not int or not 0 <= value <= 10**9:
                raise AppError("人次必须是0至10亿的整数", 422)
        if not row["followups"] <= row["marked"] <= row["screenings"]:
            raise AppError("队列随访、标记与筛查人次关系不成立", 422)
        key = (row["day"], row["channel"], row["age_band"])
        if key in keys:
            raise AppError("同一日期、渠道、年龄组出现重复行，不能直接相加", 422)
        keys.add(key)
    if (
        len({row["channel"] for row in rows}) > 50
        or len({row["age_band"] for row in rows}) > 25
    ):
        raise AppError("本章最多50渠道与25年龄组，请先审核维度口径", 422)


def write_snapshot(url, rows, source, data_as_of, provenance):
    if (
        source not in {"synthetic_demo", "reviewed_aggregate_import"}
        or not 1 <= len(provenance) <= 500
    ):
        raise AppError("必须明确数据来源和审核记录", 422)
    validate_rows(rows, data_as_of)
    engine = create_engine(url, hide_parameters=True)
    try:
        metadata.create_all(engine)
        MetaBase.metadata.create_all(engine)
        digest = hashlib.sha256(
            json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        with engine.begin() as connection:
            connection.execute(delete(health_daily))
            connection.execute(delete(dataset_info))
            connection.execute(insert(health_daily), rows)
            connection.execute(
                insert(dataset_info).values(
                    id=1,
                    source=source,
                    data_as_of=data_as_of.isoformat(),
                    provenance=provenance,
                    sha256=digest,
                    rows=len(rows),
                )
            )
            write_catalog(connection, catalog_tables, rows, digest)
            write_warehouse(connection, warehouse_tables, rows, data_as_of)
            build_meta(connection, digest)
        return {"source": source, "rows": len(rows), "sha256": digest}
    finally:
        engine.dispose()


class AnalyticsRepository:
    def __init__(self, url):
        self.engine = create_engine(url, hide_parameters=True, pool_pre_ping=True)
        self.async_engine = None
        self.session_factory = None
        self._async_url = make_url(url).set(
            drivername="mysql+asyncmy"
            if self.engine.dialect.name == "mysql"
            else "sqlite+aiosqlite"
        )
        if self.engine.dialect.name == "sqlite":

            @event.listens_for(self.engine, "connect")
            def readonly(connection, record):
                connection.execute("PRAGMA query_only=ON")

    def info(self):
        try:
            with self.engine.connect() as connection:
                row = (
                    connection.execute(
                        select(dataset_info).where(dataset_info.c.id == 1)
                    )
                    .mappings()
                    .first()
                )
            if not row:
                raise AppError("尚未导入授权汇总数据", 503)
            return dict(row)
        except SQLAlchemyError as error:
            raise AppError("业务汇总库未就绪，请先按教程导入数据", 503) from error

    def values(self):
        self.info()
        with self.engine.connect() as connection:
            return {
                name: list(
                    connection.execute(
                        select(health_daily.c[name])
                        .distinct()
                        .order_by(health_daily.c[name])
                        .limit(100)
                    ).scalars()
                )
                for name in ("channel", "age_band")
            }

    def catalog(self):
        source = self.info()
        try:
            return read_catalog(self.engine, catalog_tables, source["sha256"])
        except SQLAlchemyError as error:
            raise AppError(
                "元数据目录未就绪，请按当前版本重新审核导入汇总快照", 503
            ) from error

    def execute(self, sql, parameters):
        try:
            with self.engine.connect() as connection:
                if self.engine.dialect.name == "mysql":
                    connection.exec_driver_sql("SET SESSION MAX_EXECUTION_TIME=3000")
                rows = (
                    connection.execute(text(sql), parameters).mappings().fetchmany(201)
                )
            if len(rows) > 200:
                raise AppError("查询超过本章结果行上限", 413)
            return [dict(row) for row in rows]
        except SQLAlchemyError as error:
            raise AppError("汇总只读查询失败，未返回数据库连接细节", 503) from error

    def coverage(self, channel=None, age_band=None):
        statement = select(func.min(health_daily.c.day), func.max(health_daily.c.day))
        if channel is not None:
            statement = statement.where(health_daily.c.channel == channel)
        if age_band is not None:
            statement = statement.where(health_daily.c.age_band == age_band)
        with self.engine.connect() as connection:
            first, last = connection.execute(statement).one()
        return {"start": first, "end": last}

    def close(self):
        self.engine.dispose()

    def _sessions(self):
        if self.async_engine is None:
            self.async_engine = create_async_engine(
                self._async_url, hide_parameters=True, pool_pre_ping=True
            )
            if self.async_engine.dialect.name == "sqlite":

                @event.listens_for(self.async_engine.sync_engine, "connect")
                def readonly_async(connection, record):
                    connection.execute("PRAGMA query_only=ON")

            self.session_factory = async_sessionmaker(
                self.async_engine, expire_on_commit=False, autoflush=False
            )
        return self.session_factory

    async def ainfo(self):
        try:
            async with self._sessions()() as session:
                row = (
                    (
                        await session.execute(
                            select(dataset_info).where(dataset_info.c.id == 1)
                        )
                    )
                    .mappings()
                    .first()
                )
                if not row:
                    raise AppError("尚未导入授权汇总数据", 503)
                return dict(row)
        except SQLAlchemyError:
            raise AppError("业务汇总库未就绪，请先按教程导入数据", 503) from None

    async def avalues(self):
        await self.ainfo()
        async with self._sessions()() as session:
            return {
                name: list(
                    (
                        await session.execute(
                            select(health_daily.c[name])
                            .distinct()
                            .order_by(health_daily.c[name])
                            .limit(100)
                        )
                    ).scalars()
                )
                for name in ("channel", "age_band")
            }

    async def acatalog(self):
        source = await self.ainfo()
        try:
            async with self._sessions()() as session:
                return await session.run_sync(
                    lambda sync: read_catalog(
                        sync.connection(), catalog_tables, source["sha256"]
                    )
                )
        except SQLAlchemyError:
            raise AppError("元数据目录未就绪，请重新审核导入汇总快照", 503) from None

    async def aquery_catalog(self):
        source = await self.ainfo()
        try:
            async with self._sessions()() as session:
                record = await session.get(QueryPublication, "active")
                if record is None:
                    raise AppError("多表元数据尚未构建，请运行build_metadata.py", 503)
                return verify_publication(
                    record.payload,
                    record.catalog_sha,
                    record.snapshot_sha,
                    source["sha256"],
                )
        except SQLAlchemyError:
            raise AppError("多表元数据尚未构建，请运行build_metadata.py", 503) from None

    async def aexecute(self, sql, parameters):
        try:
            # Each invocation owns its session, including parallel attribution jobs.
            async with self._sessions()() as session:
                if self.async_engine.dialect.name == "mysql":
                    await session.execute(text("SET SESSION MAX_EXECUTION_TIME=3000"))
                rows = (
                    (await session.execute(text(sql), parameters))
                    .mappings()
                    .fetchmany(201)
                )
                if len(rows) > 200:
                    raise AppError("查询超过结果行上限", 413)
                return [dict(row) for row in rows]
        except SQLAlchemyError:
            raise AppError("汇总只读查询失败，未返回数据库连接细节", 503) from None

    async def aexplain(self, sql, parameters):
        try:
            async with self._sessions()() as session:
                mysql = self.async_engine.dialect.name == "mysql"
                prefix = "EXPLAIN FORMAT=JSON " if mysql else "EXPLAIN QUERY PLAN "
                if mysql:
                    await session.execute(text("SET SESSION MAX_EXECUTION_TIME=3000"))
                rows = (
                    await session.execute(text(prefix + sql), parameters)
                ).fetchmany(40)
                return {
                    "dialect": self.async_engine.dialect.name,
                    "checked": True,
                    "plan_rows": len(rows),
                }
        except SQLAlchemyError:
            raise AppError(
                "数据库执行计划校验失败，请核对已发布表字段与关联关系", 422
            ) from None

    async def adb_info(self):
        async with self._sessions()() as session:
            dialect = self.async_engine.dialect.name
            expression = (
                "SELECT VERSION()" if dialect == "mysql" else "SELECT sqlite_version()"
            )
            return {
                "dialect": dialect,
                "version": str((await session.execute(text(expression))).scalar_one()),
            }

    async def acoverage(self, channel=None, age_band=None):
        statement = select(func.min(health_daily.c.day), func.max(health_daily.c.day))
        for name, value in (("channel", channel), ("age_band", age_band)):
            if value is not None:
                statement = statement.where(health_daily.c[name] == value)
        async with self._sessions()() as session:
            first, last = (await session.execute(statement)).one()
            return {"start": first, "end": last}

    async def aclose(self):
        if self.async_engine is not None:
            await self.async_engine.dispose()
        self.close()
