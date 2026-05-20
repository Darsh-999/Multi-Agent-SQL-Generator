from google.adk.agents import LlmAgent
from google.adk.tools.agent_tool import AgentTool

MODEL_NAME = "gemini-2.5-flash"


def _build_group_summary(groups: list[dict]) -> str:
    lines = []
    for g in groups:
        lines.append(f"\n[{g['group_name']}]")
        lines.append(f"  {g['description']}")
        lines.append(f"  Tables: {', '.join(g['tables'])}")
    return "\n".join(lines)


def _build_db_summary(schema: dict) -> str:
    tables = [n for n, t in schema.items() if t["type"] == "BASE TABLE"]
    views = [n for n, t in schema.items() if t["type"] == "VIEW"]
    return (
        f"{len(tables)} tables and {len(views)} views in the public schema. "
        f"Tables: {', '.join(sorted(tables))}."
    )


def build_orchestrator(
    group_agents: list[LlmAgent],
    groups: list[dict],
    schema: dict,
) -> LlmAgent:
    with open("instructions/common_instructions.txt", encoding="utf-8") as f:
        common_instructions = f.read().strip()
    with open("instructions/orchestrator_instructions.txt", encoding="utf-8") as f:
        orchestrator_instructions = f.read().strip()

    group_summary = _build_group_summary(groups)
    db_summary = _build_db_summary(schema)

    instruction = f"""You are the master query agent for a PostgreSQL database.
Users ask questions in natural language and you answer using the database.

{common_instructions}

{orchestrator_instructions}

DATABASE OVERVIEW:
{db_summary}

AVAILABLE DOMAIN AGENTS — call these as tools to query the database:
{group_summary}

Remember: you do not query the database directly. Always delegate to the appropriate domain agent(s).
"""

    agent_tools = [AgentTool(agent=a) for a in group_agents]

    return LlmAgent(
        name="orchestrator",
        description="Master agent that answers natural language questions about the database.",
        model=MODEL_NAME,
        instruction=instruction,
        tools=agent_tools,
    )
