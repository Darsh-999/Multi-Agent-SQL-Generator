"""
FastAPI backend server.

Endpoints:
  POST /api/connect          Test DB connection, return cache status
  POST /api/setup            SSE — phase 1: connect, schema, grouping → grouping_complete
  POST /api/finalize         SSE — phase 2: agents, orchestrator → setup_complete
  GET  /api/agents           Return all agent metadata
  POST /api/chat             SSE — run a query through the orchestrator
  POST /api/chat/new         Create a new session (clear conversation history)
  DELETE /api/reset          Tear down state, close DB connection
  GET  /                     Serve frontend/index.html
"""

import asyncio
import json
import os
import time
import traceback
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

load_dotenv()

DEMO_MODE  = os.getenv("DEMO_MODE",  "false").lower() in ("true", "1", "yes")
GITHUB_URL = os.getenv("GITHUB_URL", "").strip()

# ── ADK ───────────────────────────────────────────────────────────────────────
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types as genai_types

# ── Our modules ───────────────────────────────────────────────────────────────
from core.db_config import DB_CONFIG, get_cache_key, set_config
from core.schema_discovery import connect, fetch_schema
from core.table_grouper import load_or_generate_groups
from core.agent_factory import load_or_build_agents
from core.orchestrator import build_orchestrator
from db_tools.sql_executor import initialize as init_db

# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="Dynamic DB Agents")

# ── Global state (single-user) ────────────────────────────────────────────────
class _State:
    conn            = None
    schema: dict    = {}
    groups: list    = []
    group_agents: list = []
    orchestrator    = None
    runner          = None
    session_service = None
    user_id: str    = "user"
    session_id: str = None
    agent_display_map: dict = {}

state = _State()

# ── SSE helper ────────────────────────────────────────────────────────────────
def sse(data: dict) -> str:
    return f"data: {json.dumps(data)}\n\n"


# ─────────────────────────────────────────────────────────────────────────────
# /api/config
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/config")
async def config_endpoint():
    return {"demo_mode": DEMO_MODE, "github_url": GITHUB_URL}


# ─────────────────────────────────────────────────────────────────────────────
# /api/connect
# ─────────────────────────────────────────────────────────────────────────────
class ConnectRequest(BaseModel):
    host:     str
    port:     int = 5432
    dbname:   str
    user:     str
    password: str

@app.post("/api/connect")
async def connect_endpoint(req: ConnectRequest):
    try:
        set_config(req.host, req.port, req.dbname, req.user, req.password)
        conn = await asyncio.to_thread(connect)
        conn.close()

        key = get_cache_key()
        has_groups = (Path("cache") / f"{key}_groups.json").exists()
        has_agents = (Path("cache") / f"{key}_agent_configs.json").exists()

        return {
            "connected": True,
            "cache": {"has_groups": has_groups, "has_agents": has_agents},
        }
    except Exception as exc:
        return {"connected": False, "error": str(exc)}


# ─────────────────────────────────────────────────────────────────────────────
# /api/setup  (SSE) — Phase 1: connect, schema, grouping
# ─────────────────────────────────────────────────────────────────────────────
class SetupRequest(BaseModel):
    refresh_groups: bool = False

@app.post("/api/setup")
async def setup_endpoint(req: SetupRequest):
    return StreamingResponse(
        _schema_stream(req.refresh_groups),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

async def _schema_stream(refresh_groups: bool):
    try:
        # ── Stage: connect ────────────────────────────────────────────────────
        yield sse({"type": "stage_start", "stage": "connect",
                   "label": "Connecting to database",
                   "description": "Establishing a secure read-only connection to your PostgreSQL database."})

        state.conn = await asyncio.to_thread(connect)
        await asyncio.to_thread(init_db, state.conn)
        yield sse({"type": "stage_done", "stage": "connect",
                   "detail": f"{DB_CONFIG['dbname']} @ {DB_CONFIG['host']}:{DB_CONFIG['port']}"})

        # ── Stage: schema ─────────────────────────────────────────────────────
        yield sse({"type": "stage_start", "stage": "schema",
                   "label": "Discovering schema",
                   "description": "Fetching all tables, views, columns, foreign keys, and sample values from the public schema."})

        state.schema = await asyncio.to_thread(fetch_schema, state.conn, True)
        n_tables = sum(1 for t in state.schema.values() if t["type"] == "BASE TABLE")
        n_views  = sum(1 for t in state.schema.values() if t["type"] == "VIEW")
        yield sse({"type": "stage_done", "stage": "schema",
                   "detail": f"{n_tables} tables · {n_views} views discovered"})

        # ── Stage: grouping ───────────────────────────────────────────────────
        key           = get_cache_key()
        groups_cached = not refresh_groups and (Path("cache") / f"{key}_groups.json").exists()
        yield sse({"type": "stage_start", "stage": "grouping",
                   "label": "Grouping tables by domain",
                   "description": ("Using Gemini to intelligently cluster tables into logical business domains (max 5 per group)."
                                   if not groups_cached else
                                   "Loading previously generated table groupings from cache."),
                   "from_cache": groups_cached})

        state.groups = await asyncio.to_thread(load_or_generate_groups, state.schema, refresh_groups)
        yield sse({"type": "stage_done", "stage": "grouping",
                   "detail": f"{len(state.groups)} domain groups {'loaded from cache' if groups_cached else 'created by Gemini'}",
                   "from_cache": groups_cached})

        yield sse({"type": "grouping_complete", "groups": state.groups})

    except Exception as exc:
        yield sse({"type": "error", "message": str(exc), "detail": traceback.format_exc()})


# ─────────────────────────────────────────────────────────────────────────────
# /api/finalize  (SSE) — Phase 2: agents, orchestrator
# ─────────────────────────────────────────────────────────────────────────────
class FinalizeRequest(BaseModel):
    refresh_agents: bool = False
    table_comments: dict = {}

@app.post("/api/finalize")
async def finalize_endpoint(req: FinalizeRequest):
    return StreamingResponse(
        _agents_stream(req.refresh_agents, req.table_comments),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

async def _agents_stream(refresh_agents: bool, table_comments: dict):
    if not state.groups or not state.schema:
        yield sse({"type": "error", "message": "Schema not loaded — run /api/setup first."})
        return
    try:
        # ── Stage: agents ─────────────────────────────────────────────────────
        key = get_cache_key()
        has_comments  = bool(table_comments and any(v.strip() for v in table_comments.values()))
        agents_cached = (not refresh_agents and not has_comments
                         and (Path("cache") / f"{key}_agent_configs.json").exists())
        yield sse({"type": "stage_start", "stage": "agents",
                   "label": "Building specialized agents",
                   "description": ("Creating one AI agent per domain group, each with a tailored system prompt."
                                   if not agents_cached else
                                   "Loading agent configurations from cache."),
                   "from_cache": agents_cached})

        state.group_agents = await asyncio.to_thread(
            load_or_build_agents, state.groups, state.schema, refresh_agents, table_comments
        )
        state.agent_display_map = {
            agent.name: group["group_name"]
            for agent, group in zip(state.group_agents, state.groups)
        }
        yield sse({"type": "stage_done", "stage": "agents",
                   "detail": f"{len(state.group_agents)} agents {'loaded from cache' if agents_cached else 'built'}",
                   "from_cache": agents_cached})

        # ── Stage: orchestrator ───────────────────────────────────────────────
        yield sse({"type": "stage_start", "stage": "orchestrator",
                   "label": "Initialising orchestrator",
                   "description": "Wiring all domain agents into the master orchestrator and opening the conversation session."})

        state.orchestrator    = build_orchestrator(state.group_agents, state.groups, state.schema)
        state.session_service = InMemorySessionService()
        state.runner = Runner(
            agent=state.orchestrator,
            app_name="dynamic_db",
            session_service=state.session_service,
        )
        session = await state.session_service.create_session(
            app_name="dynamic_db", user_id=state.user_id
        )
        state.session_id = session.id
        yield sse({"type": "stage_done", "stage": "orchestrator",
                   "detail": f"Orchestrator ready · session {state.session_id[:8]}…"})

        yield sse({"type": "setup_complete", "agent_count": len(state.group_agents)})

    except Exception as exc:
        yield sse({"type": "error", "message": str(exc), "detail": traceback.format_exc()})


# ─────────────────────────────────────────────────────────────────────────────
# /api/agents
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/agents")
async def agents_endpoint():
    if not state.group_agents:
        return {"agents": []}
    return {
        "agents": [
            {
                "name":         agent.name,
                "display_name": group["group_name"],
                "description":  group["description"],
                "tables":       group["tables"],
                "max_rows":     group.get("max_rows", 25),
                "instruction":  agent.instruction,
            }
            for agent, group in zip(state.group_agents, state.groups)
        ]
    }


# ─────────────────────────────────────────────────────────────────────────────
# /api/chat  (SSE)
# ─────────────────────────────────────────────────────────────────────────────
class ChatRequest(BaseModel):
    message: str

@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    if not state.runner:
        return StreamingResponse(
            iter([sse({"type": "error", "message": "System not initialised. Please run setup first."})]),
            media_type="text/event-stream",
        )
    return StreamingResponse(
        _chat_stream(req.message),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

async def _chat_stream(message: str):
    start_time   = time.time()
    seen_agents  = set()
    has_streamed = False

    try:
        content = genai_types.Content(
            role="user",
            parts=[genai_types.Part.from_text(text=message)],
        )

        async for event in state.runner.run_async(
            user_id=state.user_id,
            session_id=state.session_id,
            new_message=content,
        ):
            # ── Detect sub-agent tool calls ───────────────────────────────────
            func_calls = event.get_function_calls()
            if func_calls:
                for fc in func_calls:
                    if fc.name in state.agent_display_map and fc.name not in seen_agents:
                        seen_agents.add(fc.name)
                        yield sse({
                            "type":         "agent_call",
                            "agent_name":   fc.name,
                            "display_name": state.agent_display_map[fc.name],
                        })

            # ── Capture sub-agent text (shown only on pill click) ─────────────
            if (event.content and event.content.parts
                    and event.author in state.agent_display_map):
                for part in event.content.parts:
                    text = getattr(part, "text", None)
                    if text and text.strip():
                        yield sse({
                            "type":         "agent_text",
                            "agent_name":   event.author,
                            "display_name": state.agent_display_map[event.author],
                            "text":         text,
                            "partial":      bool(getattr(event, "partial", False)),
                        })

            # ── Stream final orchestrator text ────────────────────────────────
            if event.content and event.content.parts and event.author == "orchestrator":
                for part in event.content.parts:
                    text = getattr(part, "text", None)
                    if not text:
                        continue
                    if event.partial:
                        has_streamed = True
                        yield sse({"type": "text_chunk", "text": text, "partial": True})
                    elif not has_streamed:
                        yield sse({"type": "text_chunk", "text": text, "partial": False})

        elapsed_ms = int((time.time() - start_time) * 1000)
        yield sse({"type": "done", "elapsed_ms": elapsed_ms})

    except Exception as exc:
        yield sse({"type": "error", "message": str(exc)})


# ─────────────────────────────────────────────────────────────────────────────
# /api/chat/new
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/api/chat/new")
async def new_chat_endpoint():
    if not state.runner:
        return {"error": "System not initialised"}
    session = await state.session_service.create_session(
        app_name="dynamic_db", user_id=state.user_id
    )
    state.session_id = session.id
    return {"session_id": state.session_id[:8]}


# ─────────────────────────────────────────────────────────────────────────────
# /api/reset
# ─────────────────────────────────────────────────────────────────────────────
@app.delete("/api/reset")
async def reset_endpoint():
    if state.conn:
        try:
            state.conn.close()
        except Exception:
            pass
    state.conn             = None
    state.schema           = {}
    state.groups           = []
    state.group_agents     = []
    state.orchestrator     = None
    state.runner           = None
    state.session_service  = None
    state.session_id       = None
    state.agent_display_map = {}
    return {"reset": True}


# ─────────────────────────────────────────────────────────────────────────────
# Frontend + static assets
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/")
async def serve_frontend():
    return FileResponse("frontend/index.html")

@app.get("/icon.png")
async def serve_icon():
    return FileResponse("icon.png", media_type="image/png")

