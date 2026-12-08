"""FastAPI control surface and lifecycle management for the analyzer."""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Query, Request as FastAPIRequest
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from services.analyzer import analyzer, state


CONTROL_HOST = os.getenv("ANALYZER_CONTROL_HOST", "0.0.0.0")
CONTROL_PORT = int(os.getenv("ANALYZER_CONTROL_PORT", "8091"))


class RoutingRulesRequest(BaseModel):
    rules: list[dict]


class DeterministicPolicyRequest(BaseModel):
    policy: dict


class ReanalyzeRequest(BaseModel):
    source_id: str
    history_since: str = ""


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Run analysis beside the API and stop it with the ASGI application."""
    stop_event = threading.Event()
    worker = threading.Thread(
        target=analyzer.run_analysis,
        args=(stop_event,),
        daemon=True,
        name="analyzer-worker",
    )
    worker.start()
    try:
        yield
    finally:
        stop_event.set()
        worker.join(timeout=max(5.0, analyzer.POLL_SECONDS + 1.0))


app = FastAPI(
    title="Analyzer Control",
    docs_url="/docs",
    redoc_url=None,
    lifespan=lifespan,
)


@app.middleware("http")
async def disable_control_api_caching(request: FastAPIRequest, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/status")
def status() -> dict:
    return analyzer.state_snapshot()


@app.get("/routing-rules")
def routing_rules() -> dict:
    with analyzer.ROUTING_RULES_LOCK:
        return {"rules": [dict(rule) for rule in analyzer.ROUTING_RULES]}


@app.put("/routing-rules")
def update_routing_rules(payload: RoutingRulesRequest):
    try:
        return {"rules": analyzer.save_routing_rules(payload.rules)}
    except ValueError as error:
        return JSONResponse(status_code=422, content={"error": str(error)})
    except Exception as error:
        return JSONResponse(
            status_code=500,
            content={"error": f"{type(error).__name__}: {error}"},
        )


@app.get("/deterministic-policy")
def deterministic_policy() -> dict:
    return {"policy": analyzer.deterministic_policy_snapshot()}


@app.put("/deterministic-policy")
def update_deterministic_policy(payload: DeterministicPolicyRequest):
    try:
        return {"policy": analyzer.save_deterministic_policy(payload.policy)}
    except ValueError as error:
        return JSONResponse(status_code=422, content={"error": str(error)})
    except Exception as error:
        return JSONResponse(
            status_code=500,
            content={"error": f"{type(error).__name__}: {error}"},
        )


@app.get("/flow-events")
def get_flow_events(
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=1000),
) -> dict:
    return state.flow_transitions(after, limit)


@app.post("/reanalyze-source")
def reanalyze_source(payload: ReanalyzeRequest):
    try:
        source_id = payload.source_id.strip()
        if not source_id:
            raise ValueError("source_id is required")
        return analyzer.requeue_source_history(
            source_id,
            payload.history_since.strip(),
        )
    except ValueError as error:
        return JSONResponse(status_code=422, content={"error": str(error)})
    except Exception as error:
        return JSONResponse(
            status_code=500,
            content={"error": f"{type(error).__name__}: {error}"},
        )


@app.post("/test/replay")
def replay() -> dict:
    return {"reset": True, "events_forgotten": analyzer.reset_testing_state()}


def run() -> None:
    uvicorn.run(app, host=CONTROL_HOST, port=CONTROL_PORT)


if __name__ == "__main__":
    run()
