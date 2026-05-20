import psycopg2
import psycopg2.extras
from .db_config import DB_CONFIG

_SKIP_SAMPLE_TYPES = {
    "bytea",
    "json",
    "jsonb",
    "xml",
    "tsvector",
    "tsquery",
    "pg_lsn",
    "pg_snapshot",
    "txid_snapshot",
}


def connect() -> psycopg2.extensions.connection:
    conn = psycopg2.connect(**DB_CONFIG)
    conn.set_session(readonly=True, autocommit=True)
    return conn


def fetch_schema(
    conn: psycopg2.extensions.connection, sample_columns: bool = True
) -> dict:
    """Returns the full schema dict for the public schema."""
    schema = {}
    _load_tables(conn, schema)
    _load_columns(conn, schema)
    _load_primary_keys(conn, schema)
    _load_foreign_keys(conn, schema)
    if sample_columns:
        _load_column_samples(conn, schema)
    return schema


def _load_tables(conn, schema: dict) -> None:
    sql = """
        SELECT
            t.table_name,
            t.table_type,
            obj_description(pgc.oid, 'pg_class') AS table_comment
        FROM information_schema.tables t
        JOIN pg_catalog.pg_class pgc
            ON pgc.relname = t.table_name
        JOIN pg_catalog.pg_namespace pgn
            ON pgn.oid = pgc.relnamespace
           AND pgn.nspname = 'public'
        WHERE t.table_schema = 'public'
          AND t.table_type IN ('BASE TABLE', 'VIEW')
        ORDER BY t.table_name;
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql)
        for row in cur.fetchall():
            schema[row["table_name"]] = {
                "type": row["table_type"],
                "comment": row["table_comment"],
                "columns": [],
                "primary_key": [],
                "foreign_keys": [],
            }


def _load_columns(conn, schema: dict) -> None:
    sql = """
        SELECT
            c.table_name,
            c.column_name,
            c.data_type,
            c.udt_name,
            c.ordinal_position,
            col_description(pgc.oid, c.ordinal_position::int) AS column_comment
        FROM information_schema.columns c
        JOIN pg_catalog.pg_class pgc
            ON pgc.relname = c.table_name
        JOIN pg_catalog.pg_namespace pgn
            ON pgn.oid = pgc.relnamespace
           AND pgn.nspname = 'public'
        WHERE c.table_schema = 'public'
        ORDER BY c.table_name, c.ordinal_position;
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql)
        for row in cur.fetchall():
            tname = row["table_name"]
            if tname not in schema:
                continue
            col_type = (
                row["udt_name"]
                if row["data_type"] == "USER-DEFINED"
                else row["data_type"]
            )
            schema[tname]["columns"].append(
                {
                    "name": row["column_name"],
                    "type": col_type,
                    "comment": row["column_comment"],
                    "sample_value": None,
                }
            )


def _load_primary_keys(conn, schema: dict) -> None:
    sql = """
        SELECT tc.table_name, kcu.column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
            ON tc.constraint_name = kcu.constraint_name
           AND tc.table_schema   = kcu.table_schema
        WHERE tc.table_schema   = 'public'
          AND tc.constraint_type = 'PRIMARY KEY'
        ORDER BY tc.table_name, kcu.ordinal_position;
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql)
        for row in cur.fetchall():
            tname = row["table_name"]
            if tname in schema:
                schema[tname]["primary_key"].append(row["column_name"])


def _load_foreign_keys(conn, schema: dict) -> None:
    sql = """
        SELECT
            kcu.table_name,
            kcu.column_name,
            ccu.table_name  AS references_table,
            ccu.column_name AS references_column
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
            ON tc.constraint_name = kcu.constraint_name
           AND tc.table_schema   = kcu.table_schema
        JOIN information_schema.constraint_column_usage ccu
            ON ccu.constraint_name = tc.constraint_name
           AND ccu.table_schema   = tc.table_schema
        WHERE tc.table_schema   = 'public'
          AND tc.constraint_type = 'FOREIGN KEY'
        ORDER BY kcu.table_name, kcu.column_name;
    """
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql)
        for row in cur.fetchall():
            tname = row["table_name"]
            if tname in schema:
                schema[tname]["foreign_keys"].append(
                    {
                        "column": row["column_name"],
                        "references_table": row["references_table"],
                        "references_column": row["references_column"],
                    }
                )


def _load_column_samples(conn, schema: dict) -> None:
    """Fetches one non-null sample value per column. Silently ignores errors (e.g. on views)."""
    for tname, tinfo in schema.items():
        for col in tinfo["columns"]:
            if col["type"].lower() in _SKIP_SAMPLE_TYPES:
                continue
            try:
                sql = (
                    f'SELECT "{col["name"]}" '
                    f'FROM public."{tname}" '
                    f'WHERE "{col["name"]}" IS NOT NULL '
                    f"LIMIT 1"
                )
                with conn.cursor() as cur:
                    cur.execute(sql)
                    row = cur.fetchone()
                    col["sample_value"] = str(row[0]) if row else None
            except Exception:
                col["sample_value"] = None


def print_schema_summary(schema: dict) -> None:
    tables = [n for n, t in schema.items() if t["type"] == "BASE TABLE"]
    views = [n for n, t in schema.items() if t["type"] == "VIEW"]
    print(f"\n{'='*60}")
    print(f"  Schema: {len(tables)} tables, {len(views)} views")
    print(f"{'='*60}")
    for tname, tinfo in sorted(schema.items()):
        tag = "VIEW" if tinfo["type"] == "VIEW" else "TABLE"
        comment = f"  # {tinfo['comment']}" if tinfo["comment"] else ""
        print(f"\n[{tag}] {tname}{comment}")
        pk = tinfo["primary_key"]
        if pk:
            print(f"  PK: {', '.join(pk)}")
        for fk in tinfo["foreign_keys"]:
            print(
                f"  FK: {fk['column']} → {fk['references_table']}.{fk['references_column']}"
            )
        for col in tinfo["columns"]:
            sample = f"  e.g. {col['sample_value']}" if col["sample_value"] else ""
            print(f"    {col['name']:<30} {col['type']:<20}{sample}")


if __name__ == "__main__":
    import json

    print("Connecting...")
    conn = connect()
    schema = fetch_schema(conn, sample_columns=True)
    print_schema_summary(schema)

    out_path = f"cache/schema_{DB_CONFIG['dbname']}.json"
    with open(out_path, "w") as f:
        json.dump(schema, f, indent=2, default=str)
    print(f"\nFull schema written to {out_path}")
    conn.close()
