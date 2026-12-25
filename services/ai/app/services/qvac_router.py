"""Routes each inference task to a rung on the inference ladder
(docs/agent-memory-plan.md § Principio guida: inference ladder).

Only one QVAC worker is deployed today — a single Qwen3-4B model behind
QVAC_SERVICE_URL (see workers/qvac-service/src/models.js) — so
QVAC_LOCAL_URL and QVAC_SERVER_URL both default to it and every task_type
below resolves to the same endpoint. The table exists so call sites already
tag requests by task_type now; once a distinct local/server deploy exists,
only this module's defaults change, not the callers.

gradino 0/1 (DB / semantic cache) never reach this module — those are served
straight from the DB/cache by the caller before any QVAC call is made.
"""
import asyncio
import logging
from dataclasses import dataclass
from typing import Dict, Tuple

import httpx

from app.core.config import settings
from app.services.hardware_tier import detect_tier

logger = logging.getLogger(__name__)

# While a generation is queued or running, the worker sends a sign of life every
# 15 s (HEARTBEAT_MS in server.js) and decides itself when the model hangs. The
# read timeout is therefore only for a dead worker, and must exceed 15 s.
GENERATION_TIMEOUT = httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=5.0)


def generation_client(base_url: str) -> httpx.AsyncClient:
    """A client that waits for as long as the model is working.

    The header asks for signs of life on the JSON routes too. Callers with a
    short limit of their own, such as query expansion, do not send it.
    """
    return httpx.AsyncClient(
        base_url=base_url, timeout=GENERATION_TIMEOUT, headers={"X-Wait-For-Model": "true"}
    )

# hardware tier -> model used for "local" task_types. Tier D has no usable
# local model (thin client): local task_types fall back to the server.
TIER_MODEL: Dict[str, str] = {
    "A": "qwen3-14b",
    "B": "qwen3-8b",
    "C": "qwen3-4b-instruct-2507",
    "D": "",
}

SERVER_MODEL = "qwen3-30b-a3b-instruct-2507"

# task_type -> (target, model). model is "" for "local" entries because the
# actual model depends on the caller's hardware tier, resolved in resolve().
LADDER_ROUTING: Dict[str, Tuple[str, str]] = {
    "chat_fast": ("local", ""),
    "chat_agent": ("local", ""),
    # Dense/embedding search and index writes (unified_retrieval's /retrieve,
    # pipeline.py's /ingest, document_service's vector cleanup). These never
    # need the heavier server model, so they stay on the local rung.
    "retrieval": ("local", ""),
    "distill": ("server", SERVER_MODEL),
    "map": ("server", SERVER_MODEL),
    "reduce": ("server", SERVER_MODEL),
    "content_gen": ("server", SERVER_MODEL),
    "judge": ("server", SERVER_MODEL),
    "precompute": ("server", SERVER_MODEL),
    "quiz_plan": ("server", SERVER_MODEL),
    "quiz_critique": ("server", SERVER_MODEL),
}


@dataclass(frozen=True)
class Route:
    task_type: str
    target: str  # "local" | "server"
    base_url: str
    model: str


def _server_route(task_type: str, model: str = SERVER_MODEL) -> Route:
    return Route(task_type=task_type, target="server", base_url=settings.QVAC_SERVER_URL, model=model)


def resolve(task_type: str) -> Route:
    """Resolve *task_type* to a concrete endpoint + model.

    Unknown task_types and tier-D "local" task_types both fall back to the
    server route — fail toward the more capable, always-available tier
    rather than guessing a local model that isn't there.
    """
    entry = LADDER_ROUTING.get(task_type)
    if entry is None:
        return _server_route(task_type)

    target, model = entry
    if target != "local":
        return _server_route(task_type, model)

    tier_model = TIER_MODEL[detect_tier()]
    if not tier_model:
        return _server_route(task_type)
    return Route(task_type=task_type, target="local", base_url=settings.QVAC_LOCAL_URL, model=tier_model)


async def resolve_async(task_type: str) -> Route:
    """Async wrapper around resolve() for callers on the event loop.

    detect_tier() can shell out synchronously (e.g. nvidia-smi) on a
    cache-miss; offloading to a thread keeps that probe from blocking other
    in-flight requests.
    """
    return await asyncio.to_thread(resolve, task_type)


def models_not_ready(exc: Exception) -> bool:
    """True when the worker answered but its models are loading or failed to load.

    server.js returns 503 for that until the model a route needs is ready.
    """
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 503


def log_startup_routes() -> None:
    """Log the detected hardware tier and the resolved endpoint for every
    task_type on the ladder, so the active configuration is visible at boot
    instead of only being inferable from behaviour at request time.
    """
    tier = detect_tier()
    logger.info("QVAC inference ladder — detected hardware tier: %s", tier)
    for task_type in LADDER_ROUTING:
        route = resolve(task_type)
        logger.info(
            "QVAC route — task_type=%s target=%s endpoint=%s model=%s",
            route.task_type, route.target, route.base_url, route.model or "(worker default)",
        )
