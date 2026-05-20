"""
End-to-end verification script — runs without starting ADK web.

Checks every component in order and stops at the first failure so the problem
is easy to locate. Prints a clear PASS / FAIL for each step.

Usage:
  python verify.py
  python verify.py --refresh-groups    # force re-group before verifying
  python verify.py --refresh-agents    # force rebuild agent configs before verifying
"""

import sys
import traceback
from dotenv import load_dotenv

load_dotenv()

_PASS = "  [PASS]"
_FAIL = "  [FAIL]"
_INFO = "  [INFO]"

failures: list[str] = []


def section(title: str) -> None:
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


def ok(msg: str) -> None:
    print(f"{_PASS} {msg}")


def fail(msg: str, exc: Exception | None = None) -> None:
    print(f"{_FAIL} {msg}")
    if exc:
        print(f"         {type(exc).__name__}: {exc}")
    failures.append(msg)


def info(msg: str) -> None:
    print(f"{_INFO} {msg}")


# ── Step 1: DB connection ─────────────────────────────────────────────────────

section("Step 1 — Database connection")

try:
    from core.db_config import DB_CONFIG
    from core.schema_discovery import connect

    conn = connect()
    info(f"Host     : {DB_CONFIG['host']}:{DB_CONFIG['port']}")
    info(f"Database : {DB_CONFIG['dbname']}")
    info(f"User     : {DB_CONFIG['user']}")
    ok("Connected successfully (read-only session).")
except Exception as e:
    fail("Could not connect to the database.", e)
    print("\nVerification aborted — fix the connection before continuing.")
    sys.exit(1)


# ── Step 2: Schema discovery ──────────────────────────────────────────────────

section("Step 2 — Schema discovery")

schema = None
try:
    from core.schema_discovery import fetch_schema

    schema = fetch_schema(conn, sample_columns=True)
    tables = [n for n, t in schema.items() if t["type"] == "BASE TABLE"]
    views  = [n for n, t in schema.items() if t["type"] == "VIEW"]
    info(f"Tables : {len(tables)}")
    info(f"Views  : {len(views)}")

    total_cols = sum(len(t["columns"]) for t in schema.values())
    sampled    = sum(
        1 for t in schema.values()
        for c in t["columns"] if c["sample_value"] is not None
    )
    info(f"Columns: {total_cols}  ({sampled} with sample values)")

    if not schema:
        fail("Schema is empty — is the public schema populated?")
    else:
        ok("Schema fetched.")
except Exception as e:
    fail("Schema discovery failed.", e)
    traceback.print_exc()


# ── Step 3: Table grouping ────────────────────────────────────────────────────

section("Step 3 — Table grouping")

groups = None
if schema is not None:
    try:
        from core.table_grouper import load_or_generate_groups

        refresh_groups = "--refresh-groups" in sys.argv
        groups = load_or_generate_groups(schema, refresh_groups=refresh_groups)

        info(f"Groups : {len(groups)}")
        for g in groups:
            info(f"  [{g['group_name']}] → {', '.join(g['tables'])}")

        # Verify every table is covered
        assigned = {t for g in groups for t in g["tables"]}
        missing  = set(schema.keys()) - assigned
        if missing:
            fail(f"These tables are not assigned to any group: {missing}")
        else:
            ok(f"All {len(schema)} tables assigned across {len(groups)} group(s).")
    except Exception as e:
        fail("Table grouping failed.", e)
        traceback.print_exc()
else:
    fail("Skipped (schema not available).")


# ── Step 4: SQL executor ──────────────────────────────────────────────────────

section("Step 4 — SQL executor")

try:
    from db_tools.sql_executor import initialize, safe_execute_query, MAX_ROWS

    initialize(conn)

    cases = [
        ("SELECT is allowed",         "SELECT 1 AS n",               False),
        ("Row cap enforced",           "SELECT generate_series(1,100) AS n", False),
        ("Trailing semicolon cleaned", "SELECT 1;",                   False),
        ("INSERT rejected",            "INSERT INTO x VALUES (1)",    True),
        ("UPDATE rejected",            "UPDATE x SET a=1",            True),
        ("DROP rejected",              "DROP TABLE x",                True),
        ("Multi-statement rejected",   "SELECT 1; SELECT 2",          True),
        ("Empty query rejected",       "   ",                         True),
    ]

    for desc, sql, expect_error in cases:
        result = safe_execute_query(sql)
        got_error = "error" in result
        if got_error == expect_error:
            ok(desc)
        else:
            detail = result.get("error", f"{result.get('row_count')} rows")
            fail(f"{desc} — unexpected result: {detail}")

    # Verify row cap
    result = safe_execute_query("SELECT generate_series(1,100) AS n")
    if "error" not in result and result["row_count"] == MAX_ROWS:
        ok(f"Row cap is {MAX_ROWS} (returned {result['row_count']} from 100-row query).")
    elif "error" not in result:
        fail(f"Row cap not enforced — got {result['row_count']} rows, expected {MAX_ROWS}.")

    # Live query against a real table from the discovered schema
    if schema:
        first_table = next(iter(schema))
        result = safe_execute_query(f'SELECT * FROM "{first_table}"')
        if "error" in result:
            fail(f"Live query on '{first_table}' failed: {result['error']}")
        else:
            ok(f"Live query on '{first_table}' returned {result['row_count']} row(s).")

except Exception as e:
    fail("SQL executor check failed.", e)
    traceback.print_exc()


# ── Step 5: Agent config building ─────────────────────────────────────────────

section("Step 5 — Agent config building")

group_agents = None
if groups and schema:
    try:
        from core.agent_factory import load_or_build_agents

        refresh_agents = "--refresh-agents" in sys.argv
        group_agents = load_or_build_agents(groups, schema, refresh_agents=refresh_agents)

        if len(group_agents) != len(groups):
            fail(f"Expected {len(groups)} agents, got {len(group_agents)}.")
        else:
            ok(f"Built {len(group_agents)} group agent(s).")

        for agent in group_agents:
            if not agent.name:
                fail(f"Agent missing name: {agent}")
            elif not agent.instruction:
                fail(f"Agent '{agent.name}' has no instruction/system prompt.")
            else:
                ok(f"  {agent.name} — instruction length: {len(agent.instruction)} chars")

    except Exception as e:
        fail("Agent config building failed.", e)
        traceback.print_exc()
else:
    fail("Skipped (groups or schema not available).")


# ── Step 6: Orchestrator build ────────────────────────────────────────────────

section("Step 6 — Orchestrator build")

if group_agents and groups and schema:
    try:
        from core.orchestrator import build_orchestrator

        orchestrator = build_orchestrator(group_agents, groups, schema)

        if not orchestrator.name:
            fail("Orchestrator has no name.")
        elif not orchestrator.instruction:
            fail("Orchestrator has no instruction.")
        elif not orchestrator.tools:
            fail("Orchestrator has no tools (group agents not wired).")
        else:
            ok(f"Orchestrator built — {len(orchestrator.tools)} tool(s) registered.")
            ok(f"Instruction length: {len(orchestrator.instruction)} chars.")

    except Exception as e:
        fail("Orchestrator build failed.", e)
        traceback.print_exc()
else:
    fail("Skipped (agents not available).")


# ── Summary ───────────────────────────────────────────────────────────────────

conn.close()

section("Summary")

if not failures:
    print("\n  All checks passed. Run  python main.py  to start the ADK web interface.\n")
else:
    print(f"\n  {len(failures)} check(s) failed:\n")
    for f in failures:
        print(f"    - {f}")
    print("\n  Fix the issues above before starting the server.\n")
    sys.exit(1)
