"""FastAPI routes for the analysis dashboard."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import FastAPI, Query, Request as FastAPIRequest
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from services.dashboard import clients, server, sources

class OptimizationRequest(BaseModel):
    enabled: bool | None = None
    high_threshold: int | None = None
    low_threshold: int | None = None


class RoutingRulesRequest(BaseModel):
    rules: list[dict]


class DeterministicPolicyRequest(BaseModel):
    policy: dict


class SourcesRequest(BaseModel):
    devices: list[dict]


class ReanalyzeRequest(BaseModel):
    history_since: str = ""


app = FastAPI(
    title="Redfish Analysis Dashboard",
    description="Redfish log ingestion, analysis, and LLM management API",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
)


@app.middleware("http")
async def security_headers(request: FastAPIRequest, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(clients.UpstreamError)
async def upstream_error_handler(_request: FastAPIRequest, error: clients.UpstreamError):
    return JSONResponse(status_code=502, content={"error": str(error)})


def query_error(prefix: str, error: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=502,
        content={"error": f"{prefix}: {type(error).__name__}: {error}"},
    )


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/analyses")
def analyses(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=10, le=100),
    sort: Literal["newest", "source"] = "newest",
    sort_direction: Literal["asc", "desc"] = "desc",
    route: str = "all",
    q: str = "",
    source_type: str = "",
    device_id: str = "",
    severity: str = "",
    llm_status: str = "",
    llm_tier: str = "",
    anomaly: str = "any",
    actionable: str = "any",
):
    try:
        filters = {
            "route": route,
            "q": q,
            "source_type": source_type,
            "device_id": device_id,
            "severity": severity,
            "llm_status": llm_status,
            "llm_tier": llm_tier,
            "anomaly": anomaly,
            "actionable": actionable,
        }
        return server.analysis_page(
            server.load_analyses(),
            filters,
            page,
            page_size,
            sort,
            sort_direction,
        )
    except Exception as error:
        return query_error("Graylog query failed", error)


@app.get("/api/llm-status")
def llm_status() -> dict:
    return clients.load_llm_status()


@app.get("/api/optimization")
def optimization() -> dict:
    return clients.load_optimization()


@app.put("/api/optimization")
def update_optimization(payload: OptimizationRequest) -> dict:
    return clients.save_optimization(payload.model_dump(exclude_none=True))


@app.get("/api/analyzer-status")
def analyzer_status() -> dict:
    return clients.load_analyzer_status()


@app.get("/api/routing-rules")
def routing_rules() -> dict:
    return clients.load_routing_rules()


@app.put("/api/routing-rules")
def update_routing_rules(payload: RoutingRulesRequest) -> dict:
    return clients.save_routing_rules(payload.model_dump())


@app.get("/api/deterministic-policy")
def deterministic_policy() -> dict:
    return clients.load_deterministic_policy()


@app.put("/api/deterministic-policy")
def update_deterministic_policy(payload: DeterministicPolicyRequest) -> dict:
    return clients.save_deterministic_policy(payload.model_dump())


@app.get("/api/flow-events")
def flow_events(
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=1000),
) -> dict:
    return clients.load_flow_events(after, limit)


@app.get("/api/live-events")
def live_events(limit: int = Query(default=30, ge=1, le=100)):
    try:
        return {"items": server.load_live_events(limit)}
    except Exception as error:
        return query_error("Live event query failed", error)


@app.get("/api/coverage")
def coverage():
    try:
        return {"items": server.load_coverage()}
    except Exception as error:
        return query_error("Coverage query failed", error)


@app.get("/api/sources")
def sources_config():
    try:
        document = sources.load_sources_config()
        return {
            **sources.redact_secrets(document),
            "config_path": str(sources.SOURCES_CONFIG_FILE),
        }
    except Exception as error:
        return JSONResponse(
            status_code=500,
            content={"error": f"Configuration load failed: {error}"},
        )


@app.put("/api/sources")
def update_sources_config(payload: SourcesRequest):
    try:
        saved = sources.save_sources_config(payload.model_dump())
        poll_triggered = False
        try:
            poll_triggered = bool(
                clients.post_json_payload(
                    f"{clients.FORWARDER_URL}/poll-now", {}
                ).get("poll_triggered")
            )
        except clients.UpstreamError:
            # The configuration is safely persisted even if the forwarder is restarting.
            pass
        return {
            **saved,
            "config_path": str(sources.SOURCES_CONFIG_FILE),
            "applies_automatically": True,
            "poll_triggered": poll_triggered,
        }
    except (ValueError, json.JSONDecodeError) as error:
        return JSONResponse(status_code=422, content={"error": str(error)})
    except OSError as error:
        return JSONResponse(
            status_code=500,
            content={"error": f"Configuration save failed: {error}"},
        )


@app.post("/api/sources/{source_id}/test")
def test_source_connection(source_id: str) -> dict:
    return clients.post_json_payload(
        f"{clients.FORWARDER_URL}/test-source", {"source_id": source_id}
    )


@app.get("/api/sources/{source_id}/activity")
def source_ingestion_activity(
    source_id: str,
    limit: int = Query(default=100, ge=1, le=100),
) -> dict:
    return clients.load_source_activity(source_id, limit)


@app.get("/api/ingestion")
def ingestion_state() -> dict:
    return clients.load_ingestion_state()


@app.post("/api/ingestion/start")
def start_ingestion() -> dict:
    return clients.post_json(f"{clients.FORWARDER_URL}/ingestion/start")


@app.post("/api/ingestion/pause")
def pause_ingestion() -> dict:
    return clients.post_json(f"{clients.FORWARDER_URL}/ingestion/pause")


@app.post("/api/sources/{source_id}/reanalyze")
def reanalyze_source_history(
    source_id: str,
    payload: ReanalyzeRequest | None = None,
) -> dict:
    return clients.post_json_payload(
        f"{clients.ANALYZER_URL}/reanalyze-source",
        {
            "source_id": source_id,
            "history_since": (payload.history_since if payload else "").strip(),
        },
    )


@app.post("/api/testing/replay")
def replay() -> dict:
    return clients.replay_test_data()
