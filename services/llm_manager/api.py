"""FastAPI control surface and process lifecycle for the LLM manager."""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request as FastAPIRequest
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictInt

from services.llm_manager import optimization, server, state, system_one


HOST = os.getenv("LLM_MANAGER_HOST", "0.0.0.0")
PORT = int(os.getenv("LLM_MANAGER_PORT", "8090"))


class OptimizationRequest(BaseModel):
    enabled: StrictBool | None = None
    high_threshold: StrictInt | None = None
    low_threshold: StrictInt | None = None


class ResetJobsRequest(BaseModel):
    job_ids: list[str]


class SystemOneRequest(BaseModel):
    event: dict
    analysis: dict


class SubmitJobRequest(BaseModel):
    job_id: str
    event: dict
    analysis: dict


@asynccontextmanager
async def lifespan(_app: FastAPI):
    state.initialize()
    stop_event = threading.Event()
    worker = threading.Thread(
        target=server.worker_loop,
        args=(stop_event,),
        daemon=True,
        name="ollama-worker",
    )
    worker.start()
    optimizer = threading.Thread(
        target=optimization.loop,
        args=(stop_event,),
        daemon=True,
        name="same-device-optimizer",
    )
    optimizer.start()
    try:
        yield
    finally:
        stop_event.set()
        worker.join(timeout=1)
        optimizer.join(timeout=1)


app = FastAPI(title="Redfish LLM Manager", version="1.0", lifespan=lifespan)


@app.middleware("http")
async def disable_caching(request: FastAPIRequest, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/v1/status")
def status() -> dict:
    return server.snapshot()


@app.get("/v1/optimization")
def get_optimization() -> dict:
    return optimization.snapshot()


@app.put("/v1/optimization")
def put_optimization(payload: OptimizationRequest):
    try:
        return optimization.update_settings(payload.model_dump(exclude_none=True))
    except (TypeError, ValueError) as error:
        return JSONResponse(status_code=400, content={"error": str(error)})


@app.post("/v1/test/reset")
def reset_for_testing() -> dict:
    return server.reset_testing_state()


@app.post("/v1/jobs/reset")
def reset_completed_jobs(payload: ResetJobsRequest) -> dict:
    return {"jobs_removed": state.remove_completed_jobs(payload.job_ids)}


@app.post("/v1/systemone")
def system_one_score(payload: SystemOneRequest):
    if optimization.system_one_is_paused():
        return JSONResponse(
            status_code=409,
            content={
                "error": "system_one_paused",
                "optimization": optimization.snapshot(),
            },
        )
    event = payload.event
    analysis = payload.analysis
    try:
        activity = server.begin_system_one(event, analysis)
        try:
            result = system_one.score_candidate(event, analysis)
        except server.INFERENCE_ERRORS:
            server.finish_system_one(activity, "failed")
            raise
        server.finish_system_one(activity, "completed", result)
        return result
    except server.INFERENCE_ERRORS as error:
        return JSONResponse(
            status_code=502,
            content={"error": f"{type(error).__name__}: {error}"},
        )


@app.get("/v1/jobs/{job_id}")
def job_status(job_id: str):
    job = server.get_job(job_id)
    if job is None:
        return JSONResponse(status_code=404, content={"error": "job not found"})
    return job


@app.post("/v1/jobs", status_code=202)
def submit_job(payload: SubmitJobRequest):
    try:
        return server.queue_job(payload.model_dump())
    except ValueError as error:
        return JSONResponse(status_code=400, content={"error": str(error)})


def run() -> None:
    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    run()
