"""HTTP API for the agent.

    uvicorn field_ops_agent.api:app --reload

The caller's identity comes from headers (X-User, X-Role) to keep the demo
simple. In a client deployment these would come from the client's SSO, and
the role mapping would live in configuration, not code.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .agent import Agent
from .connectors import NotFoundError, SqliteCMMS
from .seed import build_database
from .tools import ROLES, User

DB_PATH = Path(os.environ.get("FIELD_OPS_DB", "data/cmms.db"))
TRACE_DIR = os.environ.get("FIELD_OPS_TRACES", "traces")

app = FastAPI(title="Field Ops Agent", version="0.1.0", description="Ask questions about a gas network's maintenance data.")


def get_system() -> SqliteCMMS:
    if not DB_PATH.exists():
        build_database(DB_PATH)
    return SqliteCMMS(DB_PATH)


def get_user(x_user: str = Header(default="demo"), x_role: str = Header(default="viewer")) -> User:
    if x_role not in ROLES:
        raise HTTPException(400, f"X-Role must be one of {sorted(ROLES)}")
    return User(name=x_user, role=x_role)


UserDep = Annotated[User, Depends(get_user)]
SystemDep = Annotated[SqliteCMMS, Depends(get_system)]


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    planner: str = Field(default="auto", pattern="^(auto|claude|rules)$")


class AskResponse(BaseModel):
    answer: str
    planner: str
    trace_id: str
    tool_calls: list[dict]


class Decision(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")


STATIC = Path(__file__).parent / "static"


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "database": str(DB_PATH), "llm": bool(os.environ.get("ANTHROPIC_API_KEY"))}


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, user: UserDep, system: SystemDep) -> AskResponse:
    result = Agent(system, planner=req.planner, trace_dir=TRACE_DIR).run(req.question, user)
    return AskResponse(answer=result.answer, planner=result.planner, trace_id=result.trace_id, tool_calls=result.tool_calls)


@app.get("/work-orders")
def work_orders(system: SystemDep, status: str | None = None) -> list[dict]:
    return system.list_work_orders(status)


@app.post("/work-orders/{work_order_id}/decision")
def decide(work_order_id: str, body: Decision, user: UserDep, system: SystemDep) -> dict:
    """Approve or reject a pending work order. Only supervisors, and never the agent."""
    if not user.can("supervisor"):
        raise HTTPException(403, "Only supervisors can approve or reject work orders")
    try:
        return system.decide_work_order(work_order_id, body.decision, user.name)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
