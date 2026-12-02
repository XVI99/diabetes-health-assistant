"""Reviewed cohort warehouse; every fact has exactly one row per cohort grain.

The two facts describe the SAME screening cohort. Follow-ups are cumulative at
dataset_info.data_as_of, not events grouped by their completion date.
"""

from sqlalchemy import Column, ForeignKey, Integer, String, Table, delete, insert

DIMENSIONS = ("day", "channel", "age_band")
TABLE_NAMES = {
    "wh_date",
    "wh_channel",
    "wh_age_band",
    "wh_screening",
    "wh_followup",
}


def define_warehouse(metadata):
    tables = {}
    for field in DIMENSIONS:
        name = {"day": "wh_date", "channel": "wh_channel", "age_band": "wh_age_band"}[
            field
        ]
        tables[name] = Table(
            name, metadata, Column(field, String(40), primary_key=True)
        )
    for name in ("wh_screening", "wh_followup"):
        columns = [
            Column(field, String(40), ForeignKey(f"{table}.{field}"), primary_key=True)
            for field, table in zip(
                DIMENSIONS, ("wh_date", "wh_channel", "wh_age_band")
            )
        ]
        measures = [
            Column("screenings", Integer, nullable=False),
            Column("marked", Integer, nullable=False),
        ]
        if name == "wh_followup":
            measures = [
                Column("followups", Integer, nullable=False),
                Column("data_as_of", String(10), nullable=False),
            ]
        tables[name] = Table(name, metadata, *columns, *measures)
    return tables


def write_warehouse(connection, tables, rows, data_as_of):
    # Delete only derived tables in this dedicated, operator-owned aggregate DB.
    for name in ("wh_followup", "wh_screening", "wh_age_band", "wh_channel", "wh_date"):
        connection.execute(delete(tables[name]))
    for field, name in zip(DIMENSIONS, ("wh_date", "wh_channel", "wh_age_band")):
        connection.execute(
            insert(tables[name]),
            [{field: value} for value in sorted({r[field] for r in rows})],
        )
    connection.execute(
        insert(tables["wh_screening"]),
        [
            {key: row[key] for key in (*DIMENSIONS, "screenings", "marked")}
            for row in rows
        ],
    )
    connection.execute(
        insert(tables["wh_followup"]),
        [
            {
                **{key: row[key] for key in (*DIMENSIONS, "followups")},
                "data_as_of": str(data_as_of),
            }
            for row in rows
        ],
    )


def warehouse_sql(query):
    """Compile the confirmed plan into a reviewed JOIN shape, never raw model SQL."""
    expressions = {
        "screenings": "SUM(s.screenings)",
        "marked": "SUM(s.marked)",
        "followups": "SUM(f.followups)",
        "mark_rate": "1.0 * SUM(s.marked) / NULLIF(SUM(s.screenings), 0)",
        "followup_rate": "1.0 * SUM(f.followups) / NULLIF(SUM(s.marked), 0)",
    }
    group = {
        "none": "",
        "day": "d.day",
        "channel": "c.channel",
        "age_band": "a.age_band",
    }[query.group_by]
    selected = f"{group} AS label, " if group else ""
    sql = (
        f"SELECT {selected}{expressions[query.metric]} AS value FROM wh_screening AS s"
    )
    needed = {"wh_screening"}
    if query.metric in {"followups", "followup_rate"}:
        sql += " JOIN wh_followup AS f ON s.day = f.day AND s.channel = f.channel AND s.age_band = f.age_band"
        needed.add("wh_followup")
    sql += " JOIN wh_date AS d ON s.day = d.day"
    needed.add("wh_date")
    for field, table, alias in (
        ("channel", "wh_channel", "c"),
        ("age_band", "wh_age_band", "a"),
    ):
        if query.group_by == field or getattr(query, field) is not None:
            sql += f" JOIN {table} AS {alias} ON s.{field} = {alias}.{field}"
            needed.add(table)
    sql += " WHERE d.day >= :start AND d.day <= :end"
    parameters = {"start": query.start.isoformat(), "end": query.end.isoformat()}
    for field, alias in (("channel", "c"), ("age_band", "a")):
        value = getattr(query, field)
        if value is not None:
            sql += f" AND {alias}.{field} = :{field}"
            parameters[field] = value
    if group:
        sql += f" GROUP BY {group}"
        sql += (
            " ORDER BY value DESC, label ASC"
            if query.order == "value_desc"
            else " ORDER BY label ASC"
        )
    return sql + " LIMIT 200", parameters, sorted(needed)
