import json
from pathlib import Path

from google.adk.agents import LlmAgent

from .db_config import get_cache_key
from db_tools.sql_executor import safe_execute_query

CACHE_DIR = Path("cache")
MODEL_NAME = "gemini-2.5-flash"


def _agent_cache_path() -> Path:
    return CACHE_DIR / f"{get_cache_key()}_agent_configs.json"


def _build_schema_block(
    tables: list[str],
    schema: dict,
    table_comments: dict | None = None,
) -> str:
    """Compact schema text injected into each agent's system prompt."""
    lines = []
    for tname in tables:
        if tname not in schema:
            continue
        tinfo = schema[tname]
        tag = "VIEW" if tinfo["type"] == "VIEW" else "TABLE"
        comment = f" — {tinfo['comment']}" if tinfo["comment"] else ""
        lines.append(f"\n[{tag}] {tname}{comment}")

        user_note = (table_comments or {}).get(tname, "").strip()
        if user_note:
            lines.append(f"  USER CONTEXT: {user_note}")

        pk = tinfo["primary_key"]
        if pk:
            lines.append(f"  Primary key : {', '.join(pk)}")

        for fk in tinfo["foreign_keys"]:
            lines.append(
                f"  Foreign key : {fk['column']} → "
                f"{fk['references_table']}.{fk['references_column']}"
            )

        for col in tinfo["columns"]:
            sample = f'  e.g. "{col["sample_value"]}"' if col["sample_value"] else ""
            comment_str = f"  # {col['comment']}" if col["comment"] else ""
            lines.append(f"  {col['name']:<30} {col['type']:<20}{sample}{comment_str}")

    return "\n".join(lines)


def _build_instruction(
    group: dict,
    schema: dict,
    common_instructions: str,
    table_comments: dict | None = None,
) -> str:
    schema_block = _build_schema_block(group["tables"], schema, table_comments)
    max_rows = group.get("max_rows", 25)

    return f"""You are a specialized database query agent for the "{group['group_name']}" domain.

{common_instructions}

YOUR SCOPE:
{group['description']}

TABLES YOU MAY QUERY (do not reference any other table):
{schema_block}

LIMIT RULE:
Always call safe_execute_query with limit={max_rows}.

SCOPE BOUNDARY:
If a question cannot be answered using only the tables above, respond with exactly:
"This query is outside my scope."
Do not attempt to query tables outside your list under any circumstances.
"""


def _load_agent_configs() -> list[dict] | None:
    path = _agent_cache_path()
    if not path.exists():
        return None
    with open(path) as f:
        return json.load(f)


def _save_agent_configs(configs: list[dict]) -> None:
    CACHE_DIR.mkdir(exist_ok=True)
    with open(_agent_cache_path(), "w") as f:
        json.dump(configs, f, indent=2)


def _configs_from_groups(
    groups: list[dict],
    schema: dict,
    common_instructions: str,
    table_comments: dict | None = None,
) -> list[dict]:
    return [
        {
            "group_id": group["group_id"],
            "agent_name": f"agent_{group['group_id']}",
            "description": group["description"],
            "instruction": _build_instruction(
                group, schema, common_instructions, table_comments
            ),
            "max_rows": group.get("max_rows", 25),
        }
        for group in groups
    ]


def _agents_from_configs(configs: list[dict]) -> list[LlmAgent]:
    return [
        LlmAgent(
            name=cfg["agent_name"],
            description=cfg["description"],
            model=MODEL_NAME,
            instruction=cfg["instruction"],
            tools=[safe_execute_query],
        )
        for cfg in configs
    ]


def load_or_build_agents(
    groups: list[dict],
    schema: dict,
    refresh_agents: bool = False,
    table_comments: dict | None = None,
) -> list[LlmAgent]:
    """
    Returns one LlmAgent per group. Loads from cache on repeat runs.
    refresh_agents=True forces a rebuild. Providing table_comments also
    forces a rebuild and skips caching (comments are per-session).
    """
    with open("instructions/common_instructions.txt", encoding="utf-8") as f:
        common_instructions = f.read().strip()

    has_comments = bool(
        table_comments and any(v.strip() for v in table_comments.values())
    )
    if has_comments:
        refresh_agents = True

    cache_path = _agent_cache_path()
    if refresh_agents and cache_path.exists():
        cache_path.unlink()

    configs = None if refresh_agents else _load_agent_configs()

    if configs is None:
        print(f"Building agent configs for {len(groups)} groups...")
        configs = _configs_from_groups(
            groups, schema, common_instructions, table_comments
        )
        if not has_comments:
            _save_agent_configs(configs)
            print(f"Agent configs saved to {cache_path}")
        else:
            print("Table comments provided — skipping cache write.")
    else:
        print(f"Loaded {len(configs)} agent configs from cache.")

    agents = _agents_from_configs(configs)
    print(f"Created {len(agents)} group agents.")
    return agents


def print_agents_summary(agents: list[LlmAgent]) -> None:
    print(f"\n{'='*60}")
    print(f"  Group Agents ({len(agents)})")
    print(f"{'='*60}")
    for agent in agents:
        desc = (agent.description or "")[:120]
        ellipsis = "..." if len(agent.description or "") > 120 else ""
        print(f"\n  [{agent.name}] {desc}{ellipsis}")
