"""Restore a ``GET /api/admin/export`` file into an empty PostgreSQL database.

    python scripts/restore_export.py backup.json --database-url postgresql://... [--yes]
    python scripts/restore_export.py backup.json --database-url postgresql://... --verify-only

The target must be empty: every table in the file either does not exist yet or
has no rows (``schema_migrations`` is replaced by the file's rows). Missing
tables are created from this checkout's schema, up to the migrations recorded
in the file. Everything runs in one transaction, so a failure leaves the
database exactly as it was.

``--verify-only`` runs the same restore and checks, then rolls back. Use it to
prove a backup file is restorable without keeping the data.
"""
from __future__ import annotations

import argparse
import graphlib
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import psycopg2
import psycopg2.extras
from psycopg2 import sql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
from services.backup import (
    FORMAT_VERSION,
    JSON_TYPES,
    normalize_output,
    primary_keys,
    read_table,
    table_columns,
)

PASSKEY_REMINDER = (
    "Passkeys are not included in the export; register them again after restoring."
)


class RestoreError(Exception):
    """The file cannot be restored into the target; nothing was changed."""

    def __init__(self, message: str, results: list[TableResult] | None = None):
        super().__init__(message)
        self.results = results


@dataclass
class TableResult:
    table: str
    expected: int
    restored: int
    content_matches: bool

    @property
    def ok(self) -> bool:
        return self.expected == self.restored and self.content_matches


def _validate_payload(payload) -> dict[str, dict]:
    if not isinstance(payload, dict) or payload.get("format_version") != FORMAT_VERSION:
        found = payload.get("format_version") if isinstance(payload, dict) else None
        raise RestoreError(
            f"unsupported export format_version {found!r}; this script reads version {FORMAT_VERSION}"
        )
    tables = payload.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise RestoreError("the export file has no tables")
    for table, entry in tables.items():
        try:
            names = [column["name"] for column in entry["columns"]]
            if not all(isinstance(column["udt_name"], str) for column in entry["columns"]):
                raise TypeError("udt_name")
            rows, count = entry["rows"], entry["count"]
        except (KeyError, TypeError) as exc:
            raise RestoreError(f"table {table}: malformed entry in the export file") from exc
        if len(rows) != count:
            raise RestoreError(
                f"table {table}: the file says {count} rows but contains {len(rows)}"
            )
        expected = set(names)
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or set(row) != expected:
                raise RestoreError(
                    f"table {table}: row {index} does not match the table's column list"
                )
    return tables


def _migration_versions(tables: dict[str, dict]) -> set[int]:
    entry = tables.get("schema_migrations")
    return {row["version"] for row in entry["rows"]} if entry else set()


def _non_empty_tables(cur, tables: dict[str, dict], existing: dict) -> list[tuple[str, int]]:
    found = []
    for table in sorted(tables):
        if table == "schema_migrations" or table not in existing:
            continue
        cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier("public", table)))
        count = cur.fetchone()[0]
        if count:
            found.append((table, count))
    return found


def _build_schema(cur, versions: set[int]) -> None:
    """Create this checkout's schema as of the export's recorded migrations."""
    unknown = sorted(versions - {version for version, _ in database.MIGRATIONS})
    if unknown:
        raise RestoreError(
            "the export was taken at schema migration(s) "
            f"{', '.join(map(str, unknown))} that this checkout does not have; "
            "restore from a checkout that includes them"
        )
    cur.execute(database.CREATE_TABLES_SQL)
    # Same definition as database.init_db().
    cur.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
    )
    cur.execute("SELECT version FROM schema_migrations")
    applied = {row[0] for row in cur.fetchall()}
    for version, statements in database.MIGRATIONS:
        if version in versions and version not in applied:
            cur.execute(statements)


def _check_schema(tables: dict[str, dict], existing: dict) -> None:
    problems = []
    for table in sorted(tables):
        if table not in existing:
            problems.append(f"table {table} is not part of the target schema")
            continue
        target = {column["name"]: column for column in existing[table]}
        for column in tables[table]["columns"]:
            name = column["name"]
            if name not in target:
                problems.append(f"column {table}.{name} is missing from the target table")
            elif target[name]["udt_name"] != column["udt_name"]:
                problems.append(
                    f"column {table}.{name} is {column['udt_name']} in the export "
                    f"but {target[name]['udt_name']} in the target"
                )
    if problems:
        raise RestoreError(
            "the export does not fit the target schema:\n  " + "\n  ".join(problems)
        )


def _insert_order(cur, tables: dict[str, dict]) -> list[str]:
    """Order tables so every foreign key's parent is filled before its child."""
    cur.execute(
        """
        SELECT child.relname, parent.relname
        FROM pg_constraint con
        JOIN pg_class child ON child.oid = con.conrelid
        JOIN pg_class parent ON parent.oid = con.confrelid
        WHERE con.contype = 'f'
          AND child.relnamespace = 'public'::regnamespace
          AND parent.relnamespace = 'public'::regnamespace
        """
    )
    sorter = graphlib.TopologicalSorter({table: set() for table in tables})
    for child, parent in cur.fetchall():
        if child in tables and parent in tables and child != parent:
            sorter.add(child, parent)
    try:
        sorter.prepare()
    except graphlib.CycleError as exc:
        raise RestoreError(f"foreign keys form a cycle: {exc.args[1]}") from exc
    order = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
        order.extend(ready)
        sorter.done(*ready)
    return order


def _json_dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _insert_rows(cur, table: str, entry: dict) -> None:
    if not entry["rows"]:
        return
    names = [column["name"] for column in entry["columns"]]
    json_columns = {
        column["name"] for column in entry["columns"] if column["udt_name"] in JSON_TYPES
    }
    json_nulls = {(index, column) for index, column in entry.get("json_nulls", [])}

    def adapt(index: int, name: str, value):
        # A None in a JSON column is SQL NULL unless the export marked the
        # cell as a stored JSON null.
        if name in json_columns and (value is not None or (index, name) in json_nulls):
            return psycopg2.extras.Json(value, dumps=_json_dumps)
        return value

    statement = sql.SQL("INSERT INTO {} ({}) VALUES %s").format(
        sql.Identifier("public", table),
        sql.SQL(", ").join(sql.Identifier(name) for name in names),
    )
    psycopg2.extras.execute_values(
        cur,
        statement.as_string(cur),
        [[adapt(index, name, row[name]) for name in names] for index, row in enumerate(entry["rows"])],
        page_size=500,
    )


def _reset_sequences(cur, tables: dict[str, dict]) -> dict[str, tuple[int, bool]]:
    """Point every serial/identity sequence past the restored rows.

    Returns each sequence's previous ``(last_value, is_called)`` so a
    verify-only run can put it back: setval() is not undone by ROLLBACK.
    """
    cur.execute(
        """
        SELECT c.table_name, c.column_name,
               pg_get_serial_sequence(
                   quote_ident(c.table_schema) || '.' || quote_ident(c.table_name),
                   c.column_name
               )
        FROM information_schema.columns c
        WHERE c.table_schema = 'public' AND c.table_name = ANY(%s)
        ORDER BY c.table_name, c.ordinal_position
        """,
        (list(tables),),
    )
    previous = {}
    for table, column, sequence in cur.fetchall():
        if sequence is None:
            continue
        # ``sequence`` is an already-quoted qualified name from the server.
        cur.execute(sql.SQL("SELECT last_value, is_called FROM {}").format(sql.SQL(sequence)))
        previous[sequence] = cur.fetchone()
        cur.execute(
            sql.SQL(
                "SELECT setval(%s::regclass, COALESCE(MAX({column}), 1), MAX({column}) IS NOT NULL) FROM {table}"
            ).format(column=sql.Identifier(column), table=sql.Identifier("public", table)),
            (sequence,),
        )
    return previous


def _restore_sequences(conn, previous: dict[str, tuple[int, bool]]) -> None:
    with conn.cursor() as cur:
        for sequence, (last_value, is_called) in previous.items():
            cur.execute("SELECT to_regclass(%s) IS NOT NULL", (sequence,))
            # Sequences created by the rolled-back restore are already gone.
            if cur.fetchone()[0]:
                cur.execute("SELECT setval(%s::regclass, %s, %s)", (sequence, last_value, is_called))
    conn.commit()


def _comparable(rows: list[dict], json_nulls: list, names: list[str]) -> list[str]:
    """Order-independent form of a table's rows limited to ``names``."""
    nulls = defaultdict(list)
    for index, column in json_nulls:
        if column in names:
            nulls[index].append(column)
    return sorted(
        json.dumps([{name: row[name] for name in names}, sorted(nulls[index])], sort_keys=True)
        for index, row in enumerate(rows)
    )


def _verify(conn, cur, tables: dict[str, dict], existing: dict) -> list[TableResult]:
    """Read every restored table back and compare it with the file."""
    keys = primary_keys(cur)
    results = []
    for table in sorted(tables):
        entry = tables[table]
        names = [column["name"] for column in entry["columns"]]
        order_by = keys.get(table) or [existing[table][0]["name"]]
        rows, json_nulls = read_table(conn, table, order_by)
        matches = _comparable(rows, json_nulls, names) == _comparable(
            entry["rows"], entry.get("json_nulls", []), names
        )
        results.append(TableResult(table, entry["count"], len(rows), matches))
    return results


def restore(payload, database_url: str, *, verify_only: bool = False, confirm=None) -> list[TableResult]:
    """Restore ``payload`` into the database at ``database_url``.

    ``confirm`` is called with the connection once the target is known to be
    empty and before anything is written; returning False aborts. Raises
    RestoreError, leaving the database unchanged, when the restore is refused
    or the restored data does not match the file.
    """
    tables = _validate_payload(payload)
    conn = psycopg2.connect(database_url, connect_timeout=10)
    try:
        with conn.cursor() as cur:
            normalize_output(cur)
            existing = table_columns(cur)
            non_empty = _non_empty_tables(cur, tables, existing)
            if non_empty:
                raise RestoreError(
                    "the target database is not empty: "
                    + ", ".join(f"{table} ({count} rows)" for table, count in non_empty)
                )
            if confirm is not None and not confirm(conn):
                raise RestoreError("aborted; nothing was changed")

            if any(table not in existing for table in tables):
                _build_schema(cur, _migration_versions(tables))
                existing = table_columns(cur)
            _check_schema(tables, existing)

            if "schema_migrations" in tables:
                cur.execute("DELETE FROM public.schema_migrations")
            for table in _insert_order(cur, tables):
                _insert_rows(cur, table, tables[table])
            previous_sequences = _reset_sequences(cur, tables)
            results = _verify(conn, cur, tables, existing)

        if not all(result.ok for result in results):
            conn.rollback()
            _restore_sequences(conn, previous_sequences)
            failed = ", ".join(result.table for result in results if not result.ok)
            raise RestoreError(
                f"restored data does not match the file ({failed}); rolled back", results
            )
        if verify_only:
            conn.rollback()
            _restore_sequences(conn, previous_sequences)
        else:
            conn.commit()
        return results
    finally:
        conn.close()


def _print_results(results: list[TableResult]) -> None:
    width = max(len(result.table) for result in results)
    print(f"{'table':<{width}}  {'in file':>8}  {'restored':>8}  check")
    for result in results:
        check = "ok" if result.ok else "MISMATCH"
        print(f"{result.table:<{width}}  {result.expected:>8}  {result.restored:>8}  {check}")
    if all(result.ok for result in results):
        total = sum(result.restored for result in results)
        print(f"{len(results)} tables, {total} rows; counts and contents match the file.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Restore a CineRooms export file into an empty PostgreSQL database."
    )
    parser.add_argument("file", help="JSON file downloaded from GET /api/admin/export")
    parser.add_argument("--database-url", required=True, help="connection string of the empty target database")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="restore and check inside a transaction, then roll back",
    )
    args = parser.parse_args(argv)

    try:
        with open(args.file, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {args.file}: {exc}", file=sys.stderr)
        return 1

    def confirm(conn) -> bool:
        info = conn.info
        print(f"Target: database {info.dbname!r} on {info.host or 'local socket'} as {info.user!r}")
        if args.yes or args.verify_only:
            return True
        try:
            answer = input("Restore into this database? [y/N] ")
        except EOFError:
            return False
        return answer.strip().lower() in {"y", "yes"}

    if isinstance(payload, dict):
        print(
            f"Export: taken {payload.get('exported_at')}, app {payload.get('app_version')}, "
            f"PostgreSQL {payload.get('server_version')}"
        )
    try:
        results = restore(payload, args.database_url, verify_only=args.verify_only, confirm=confirm)
    except RestoreError as exc:
        if exc.results:
            _print_results(exc.results)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except psycopg2.Error as exc:
        print(f"error: database error, nothing was changed: {exc}", file=sys.stderr)
        return 1

    _print_results(results)
    if args.verify_only:
        print("Verify only: the restore was rolled back and the database is unchanged.")
    else:
        print("Restore committed.")
    print(PASSKEY_REMINDER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
