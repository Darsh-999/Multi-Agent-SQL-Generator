import psycopg2
import psycopg2.extras
import sqlparse
import sqlparse.tokens as T
from typing import Any

MAX_ROWS = 25

_conn: psycopg2.extensions.connection | None = None

_DANGEROUS_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "TRUNCATE",
    "CREATE",
    "REPLACE",
    "MERGE",
    "EXEC",
    "EXECUTE",
    "COPY",
    "GRANT",
    "REVOKE",
    "VACUUM",
    "ANALYZE",
}


def initialize(conn: psycopg2.extensions.connection) -> None:
    """Injects the shared read-only DB connection. Call once at startup."""
    global _conn
    _conn = conn


def safe_execute_query(sql: str, limit: int = MAX_ROWS) -> dict[str, Any]:
    """
    Executes a read-only SELECT query against the connected PostgreSQL database.

    Use this tool to retrieve data from any table in your assigned group.
    Always pass your group's configured max_rows as the limit argument.
    Do not include a semicolon at the end of the query.

    Args:
        sql:   A valid PostgreSQL SELECT statement (CTEs with WITH are also allowed).
        limit: Maximum rows to return. Cannot exceed 25.

    Returns:
        On success: {"columns": [...], "rows": [[...], ...], "row_count": int}
        On failure: {"error": "<reason>"}
    """
    if _conn is None:
        return {
            "error": "Database connection not initialised. Call initialize(conn) at startup."
        }

    limit = min(int(limit), MAX_ROWS)
    sql_clean = sql.strip().rstrip(";").strip()

    if not sql_clean:
        return {"error": "Empty query."}

    # Layer 1: statement type
    statements = sqlparse.parse(sql_clean)
    if not statements:
        return {"error": "Could not parse the query."}
    if len(statements) > 1:
        return {"error": "Only a single SQL statement is allowed per call."}

    stmt = statements[0]
    stmt_type = stmt.get_type()
    is_cte = sql_clean.upper().lstrip().startswith("WITH")

    if stmt_type != "SELECT" and not is_cte:
        return {
            "error": f"Only SELECT queries are allowed. Detected type: '{stmt_type or 'unknown'}'."
        }

    # Layer 2: keyword scan
    token_values = {
        tok.normalized.upper()
        for tok in stmt.flatten()
        if tok.ttype in (T.Keyword, T.Keyword.DML, T.Keyword.DDL)
    }
    blocked = _DANGEROUS_KEYWORDS & token_values
    if blocked:
        return {
            "error": f"Query contains disallowed keyword(s): {', '.join(sorted(blocked))}."
        }

    # Layer 3: subquery wrap to enforce row cap
    safe_sql = f"SELECT * FROM ({sql_clean}) AS _safe_result LIMIT {limit}"

    try:
        with _conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(safe_sql)
            rows = cur.fetchall()

        if not rows:
            return {"columns": [], "rows": [], "row_count": 0}

        columns = list(rows[0].keys())
        return {
            "columns": columns,
            "rows": [
                [str(row[c]) if row[c] is not None else None for c in columns]
                for row in rows
            ],
            "row_count": len(rows),
        }

    except psycopg2.Error as e:
        return {"error": str(e).strip()}
