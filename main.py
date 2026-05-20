"""
Entry point — Dynamic Agents with Postgres Database

Run from the project root:
  python main.py

Then open http://localhost:8000 in your browser.
Cache management (groups and agents) is handled through the UI.
"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "server:app",
        host="0.0.0.0",
        port=8000,
        log_level="info",
        reload=False,
    )
