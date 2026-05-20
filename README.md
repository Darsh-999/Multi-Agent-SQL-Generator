# Dynamic DB Agents

Ask questions about any PostgreSQL database in plain English. The system figures out which tables to query, runs safe read-only SQL, and gives you a clear answer — no SQL knowledge required.

![Chat interface](screenshots/chat%20interface.PNG)

---

## What makes this different

### Agents are created dynamically
There are no hard-coded agents or schemas. On first startup the system introspects your database, sends the full schema to Gemini, and Gemini autonomously decides how to group the tables into logical domains. One specialist `LlmAgent` is then **generated on the fly** for each group, with a system prompt scoped strictly to that domain's tables. Connect a completely different database and you get a completely different set of agents — no configuration required.

### Tables are grouped semantically by AI
Gemini reads your table names, column names, foreign-key relationships, and sampled column values, then clusters them into meaningful business domains (e.g. "Orders & Fulfillment", "Customer Data", "Inventory & Logistics"). You review the groupings before agents are built and can add plain-language notes for any table; those notes are baked directly into the agent's instructions.

### Domain-aware multi-agent routing
The orchestrator routes each natural-language question to the right specialist agent(s). Because each agent only knows its own domain's tables, its context window stays small and its answers stay focused and accurate.

---

## Features

- **Natural language queries** — describe what you want; the AI handles the SQL
- **Automatic schema discovery** — maps every table, view, column, FK, and one sample value per column at startup
- **Semantic table grouping** — Gemini clusters tables by business domain; you review and annotate before agents are built
- **Dynamically created agents** — one `LlmAgent` per domain, generated fresh for your schema on every first run
- **Per-table context notes** — annotate any table before building; notes are embedded in the agent's system prompt
- **Streaming responses** — answers appear word-by-word; expand any agent pill to see its raw response before synthesis
- **Conversation memory** — follow-up questions work naturally ("filter those by last month", "show me only the top 5")
- **Cached setup** — groupings and agent configs are saved to disk, so repeat startups skip the expensive Gemini calls
- **Read-only by design** — the database session is opened with `readonly=True`; a keyword scan and a subquery-wrapped row cap (25 rows) provide additional protection

---

## How it works

```
User question
    │
    ▼
Orchestrator agent  (Gemini 2.5 Flash)
    │  routes question to the right domain(s)
    ├──▶ Domain agent: Orders & Fulfillment
    ├──▶ Domain agent: Customer Data
    └──▶ Domain agent: …
              │
              └──▶ safe_execute_query()  ←  only point that touches the DB
                        │
                        ▼
                  PostgreSQL  (read-only)
```

**On first startup:**
1. Connect to PostgreSQL and introspect the full schema (tables, views, columns, PKs, FKs, one sample value per column)
2. Send the schema to Gemini — it groups tables by business domain (max 5 per group) and writes a description for each group
3. You review the groups and can add plain-language context for any table
4. One `LlmAgent` is created per group, each with a system prompt scoped strictly to its tables
5. All group agents are wired into a root orchestrator as tools via Google ADK's `AgentTool` pattern
6. The FastAPI server starts and the web UI is ready

Repeat startups skip steps 2–4 using the local cache.

---

## Tech stack

| Layer | Choice |
|---|---|
| LLM | Gemini 2.5 Flash |
| Agent framework | Google ADK |
| Database driver | psycopg2 (read-only session) |
| SQL validation | sqlparse + keyword scan |
| API server | FastAPI + uvicorn (SSE streaming) |
| Frontend | Vanilla JS + Tailwind CSS |

---

## Setup

**1. Clone and install**
```bash
git clone <repo-url>
cd dynamic-agents-db
pip install -r requirements.txt
```

**2. Configure credentials**

Copy `.env.example` to `.env` and add your Gemini key:
```
GEMINI_API_KEY=your_key_here
```

Database credentials are entered in the browser UI at runtime — no need to put them in `.env`.

**3. Run**
```bash
python main.py
```

Open `http://localhost:8000` in your browser.

---

## Docker

```bash
cp .env.example .env   # fill in your credentials
docker compose up --build
```

The `cache/` directory is mounted as a volume so groupings persist between container restarts.

---

## Deploying behind a reverse proxy

If the app runs at a path prefix (e.g. `/dynamic_agents`), configure nginx to strip the prefix before proxying:

```nginx
location /dynamic_agents/ {
    proxy_pass         http://127.0.0.1:8000/;
    proxy_set_header   Host $host;
    proxy_set_header   X-Real-IP $remote_addr;
    proxy_buffering    off;
}
```

The trailing slash in `proxy_pass` causes nginx to strip the location prefix, so the app receives clean paths without needing any base-path configuration.

---

## Useful commands

| Command | What it does |
|---|---|
| `python main.py` | Start the server |
| `python verify.py` | Health-check all components without starting the server |

Cache files live in `cache/` and are keyed by `{host}_{port}_{dbname}`. Delete them (or use the UI rebuild options) when the schema changes significantly.
