import os
import sys

_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from dotenv import load_dotenv

load_dotenv()

from core.db_config import DB_CONFIG
from core.schema_discovery import connect, fetch_schema, print_schema_summary
from core.table_grouper import load_or_generate_groups, print_groups_summary
from core.agent_factory import load_or_build_agents, print_agents_summary
from core.orchestrator import build_orchestrator
from db_tools.sql_executor import initialize as init_db


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes")


refresh_groups = _flag("REFRESH_GROUPS")
refresh_agents = _flag("REFRESH_AGENTS")

print(
    f"\n[dynamic_db] Connecting to '{DB_CONFIG['dbname']}' on {DB_CONFIG['host']}:{DB_CONFIG['port']} ..."
)
conn = connect()
init_db(conn)
print("[dynamic_db] Connected.")

print("[dynamic_db] Fetching schema...")
schema = fetch_schema(conn, sample_columns=True)
print_schema_summary(schema)

groups = load_or_generate_groups(schema, refresh_groups=refresh_groups)
print_groups_summary(groups)

group_agents = load_or_build_agents(groups, schema, refresh_agents=refresh_agents)
print_agents_summary(group_agents)

root_agent = build_orchestrator(group_agents, groups, schema)

print(
    f"\n[dynamic_db] Ready — {len(group_agents)} domain agent(s) wired to orchestrator.\n"
)
