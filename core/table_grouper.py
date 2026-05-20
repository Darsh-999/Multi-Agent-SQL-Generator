import json
import os
import re
import sys
from pathlib import Path

from google import genai
from dotenv import load_dotenv

from .db_config import get_cache_key

load_dotenv()
_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

CACHE_DIR = Path("cache")
MODEL_NAME = "gemini-2.5-flash"
MAX_TABLES_PER_GROUP = 5


def _cache_path() -> Path:
    return CACHE_DIR / f"{get_cache_key()}_groups.json"


def _agent_cache_path() -> Path:
    return CACHE_DIR / f"{get_cache_key()}_agent_configs.json"


def _schema_to_prompt_text(schema: dict) -> str:
    lines = []
    for tname, tinfo in sorted(schema.items()):
        tag = "VIEW" if tinfo["type"] == "VIEW" else "TABLE"
        comment = f" — {tinfo['comment']}" if tinfo["comment"] else ""
        lines.append(f"\n[{tag}] {tname}{comment}")
        for col in tinfo["columns"]:
            sample = f" (e.g. {col['sample_value']})" if col["sample_value"] else ""
            lines.append(f"  {col['name']}: {col['type']}{sample}")
        for fk in tinfo["foreign_keys"]:
            lines.append(
                f"  FK: {fk['column']} → {fk['references_table']}.{fk['references_column']}"
            )
    return "\n".join(lines)


def _call_gemini(schema: dict) -> list[dict]:
    schema_text = _schema_to_prompt_text(schema)
    all_tables = sorted(schema.keys())

    prompt = f"""You are a database architect. Analyze this PostgreSQL schema and group the tables and views by business domain.

SCHEMA:
{schema_text}

RULES:
1. Maximum {MAX_TABLES_PER_GROUP} tables/views per group.
2. If a logical group would exceed {MAX_TABLES_PER_GROUP} tables, split it into two groups with a suffix like "Part 1" and "Part 2".
3. A table that doesn't fit any domain gets its own single-table group.
4. Base grouping purely on business domain / functional purpose, not on naming conventions.
5. Every table in the schema must appear in exactly one group. Here is the full list:
   {json.dumps(all_tables)}

Return ONLY a valid JSON array — no markdown fences, no explanation, nothing else.

Each element must have exactly these fields:
{{
  "group_id":    "snake_case_identifier",
  "group_name":  "Human Readable Name",
  "description": "2-3 sentences describing what this group covers, what kinds of questions it can answer, and what data it holds.",
  "tables":      ["table1", "table2"],
  "max_rows":    25
}}"""

    response = _client.models.generate_content(model=MODEL_NAME, contents=prompt)
    raw = response.text.strip()
    raw = re.sub(r"^```[a-z]*\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)
    return json.loads(raw)


def _validate_groups(groups: list[dict], schema: dict) -> list[dict]:
    """Adds any tables Gemini missed as solo groups."""
    assigned = {t for g in groups for t in g["tables"]}
    missing = sorted(set(schema.keys()) - assigned)
    for tname in missing:
        print(f"  [warn] '{tname}' was not assigned by Gemini — adding as solo group.")
        groups.append(
            {
                "group_id": f"solo_{tname}",
                "group_name": tname.replace("_", " ").title(),
                "description": f"Contains only the '{tname}' table/view.",
                "tables": [tname],
                "max_rows": 25,
            }
        )
    return groups


def load_or_generate_groups(schema: dict, refresh_groups: bool = False) -> list[dict]:
    """
    Returns group dicts from cache, or calls Gemini to generate them.
    refresh_groups=True clears both the groups cache and the derived agent configs cache.
    """
    cache_file = _cache_path()

    if refresh_groups:
        if cache_file.exists():
            cache_file.unlink()
        agent_cache = _agent_cache_path()
        if agent_cache.exists():
            agent_cache.unlink()

    if cache_file.exists():
        print(f"Loading cached groups from {cache_file}")
        with open(cache_file) as f:
            return json.load(f)

    print(f"Calling Gemini ({MODEL_NAME}) to group {len(schema)} tables...")
    groups = _call_gemini(schema)
    groups = _validate_groups(groups, schema)

    CACHE_DIR.mkdir(exist_ok=True)
    with open(cache_file, "w") as f:
        json.dump(groups, f, indent=2)

    print(f"Groups saved to {cache_file}")
    return groups


def print_groups_summary(groups: list[dict]) -> None:
    print(f"\n{'='*60}")
    print(f"  {len(groups)} domain group(s)")
    print(f"{'='*60}")
    for g in groups:
        print(f"\n[{g['group_id']}] {g['group_name']}")
        print(f"  Tables: {', '.join(g['tables'])}")
        print(f"  {g['description']}")


if __name__ == "__main__":
    from .schema_discovery import connect, fetch_schema

    refresh = "--refresh-groups" in sys.argv
    conn = connect()
    schema = fetch_schema(conn, sample_columns=True)
    conn.close()

    groups = load_or_generate_groups(schema, refresh_groups=refresh)
    print_groups_summary(groups)
