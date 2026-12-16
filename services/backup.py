"""Full-data export shared by the admin backup endpoint and the restore script.

The export is schema-driven: tables and columns are read from
``information_schema`` at request time, so tables and columns added by later
migrations are included without touching this module.

Value encoding (format version 1), chosen so a restore reproduces every cell:

* JSON/JSONB keep their structure. A stored JSON ``null`` and an SQL NULL both
  appear as ``null`` in ``rows``; the cells holding a JSON ``null`` are listed
  in ``json_nulls`` as ``[row_index, column]`` so the two stay distinguishable.
* DATE/TIME/TIMESTAMP values are ISO 8601 strings; TIMESTAMPTZ is always UTC.
* REAL/DOUBLE PRECISION use the shortest text that parses back to the same
  stored value. NaN and infinities become strings because JSON has no literal
  for them.
* NUMERIC is a string and BYTEA is a ``\\x``-prefixed hex string, both of which
  PostgreSQL accepts back unchanged.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, time
from decimal import Decimal

import psycopg2.extras
from psycopg2 import sql

FORMAT_VERSION = 1

# Credentials, short-lived login challenges and usage telemetry are not site
# content; passkeys in particular must not leave the server in a backup file.
EXCLUDED_TABLES = frozenset({"admin_passkeys", "auth_challenges", "ai_usage_logs"})

JSON_TYPES = frozenset({"json", "jsonb"})

_JSON_NULL = object()


def _loads_keeping_null(text: str):
    value = json.loads(text)
    return _JSON_NULL if value is None else value


def normalize_output(cur) -> None:
    """Make value text independent of server defaults for this transaction."""
    cur.execute("SET LOCAL TIME ZONE 'UTC'")
    # Shortest round-trippable float text on every supported server version.
    cur.execute("SET LOCAL extra_float_digits = 3")


def table_columns(cur) -> dict[str, list[dict]]:
    """Return ``{table: [{name, data_type, udt_name}, ...]}`` for public base tables."""
    cur.execute(
        """
        SELECT c.table_name, c.column_name, c.data_type, c.udt_name
        FROM information_schema.columns c
        JOIN information_schema.tables t
          ON t.table_schema = c.table_schema AND t.table_name = c.table_name
        WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE'
        ORDER BY c.table_name, c.ordinal_position
        """
    )
    tables: dict[str, list[dict]] = {}
    for table, name, data_type, udt_name in cur.fetchall():
        tables.setdefault(table, []).append(
            {"name": name, "data_type": data_type, "udt_name": udt_name}
        )
    return tables


def primary_keys(cur) -> dict[str, list[str]]:
    """Return ``{table: [primary key columns in key order]}`` for public tables."""
    cur.execute(
        """
        SELECT kcu.table_name, kcu.column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON kcu.constraint_schema = tc.constraint_schema
         AND kcu.constraint_name = tc.constraint_name
         AND kcu.table_name = tc.table_name
        WHERE tc.table_schema = 'public' AND tc.constraint_type = 'PRIMARY KEY'
        ORDER BY kcu.table_name, kcu.ordinal_position
        """
    )
    keys: dict[str, list[str]] = {}
    for table, column in cur.fetchall():
        keys.setdefault(table, []).append(column)
    return keys


def _encode(value):
    if value is None or isinstance(value, (bool, int, str, list, dict)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, memoryview)):
        return "\\x" + bytes(value).hex()
    # Refuse rather than write something a restore could not reproduce.
    raise TypeError(f"cannot export a value of type {type(value).__name__}")


def read_table(conn, table: str, order_by: list[str]) -> tuple[list[dict], list[list]]:
    """Read every row of ``public.<table>`` in a stable order.

    Returns ``(rows, json_nulls)`` in the export encoding. Call
    ``normalize_output`` in the same transaction first.
    """
    with conn.cursor() as cur:
        # Cursor-scoped so pooled connections keep the default JSON decoding.
        psycopg2.extras.register_default_json(cur, loads=_loads_keeping_null)
        psycopg2.extras.register_default_jsonb(cur, loads=_loads_keeping_null)
        cur.execute(
            sql.SQL("SELECT * FROM {} ORDER BY {}").format(
                sql.Identifier("public", table),
                sql.SQL(", ").join(sql.Identifier(column) for column in order_by),
            )
        )
        names = [description[0] for description in cur.description]
        rows: list[dict] = []
        json_nulls: list[list] = []
        for index, record in enumerate(cur):
            row = {}
            for name, value in zip(names, record):
                if value is _JSON_NULL:
                    json_nulls.append([index, name])
                    value = None
                try:
                    row[name] = _encode(value)
                except TypeError as exc:
                    raise TypeError(f"{table}.{name}: {exc}") from exc
            rows.append(row)
    return rows, json_nulls


def export_database(conn, *, app_version: str, exported_at: datetime) -> dict:
    """Build the export payload from one consistent read-only snapshot.

    Must be the first use of ``conn`` in its transaction. The caller ends the
    transaction, which also discards the snapshot settings.
    """
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        normalize_output(cur)
        cur.execute("SHOW server_version")
        server_version = cur.fetchone()[0]
        columns = table_columns(cur)
        keys = primary_keys(cur)

    tables = {}
    for table in sorted(columns):
        if table in EXCLUDED_TABLES:
            continue
        order_by = keys.get(table) or [columns[table][0]["name"]]
        rows, json_nulls = read_table(conn, table, order_by)
        tables[table] = {
            "columns": columns[table],
            "rows": rows,
            "json_nulls": json_nulls,
            "count": len(rows),
        }

    return {
        "format_version": FORMAT_VERSION,
        "exported_at": exported_at.isoformat(timespec="seconds"),
        "app_version": app_version,
        "server_version": server_version,
        "tables": tables,
    }
