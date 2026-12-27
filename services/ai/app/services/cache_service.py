"""Answer cache — reuse the stored answer when the same question is asked again, via Redis.

Only the identical question matches. Similar embeddings are not enough: "Why can a
transaction be reversed?" and "Why can't a transaction be reversed?" score 0.96, more than
most pairs of questions that do have the same answer.
Cache hits skip the full retrieval + rerank + LLM cycle.

Opt-out: RAG_SEMANTIC_CACHE=false  (default: enabled when REDIS_URL is set)
TTL: RAG_CACHE_TTL_SECONDS  (default 86400 = 24 h)
"""
import hashlib
import json
import logging
import os
import uuid
from typing import Any, Optional

from app.core.redis_client import PATIENT_TIMEOUT_SECONDS, TIMEOUT_SECONDS, connect

logger = logging.getLogger(__name__)

_ENABLED = os.getenv("RAG_SEMANTIC_CACHE", "true").lower() in ("true", "1", "yes")
_TTL = int(os.getenv("RAG_CACHE_TTL_SECONDS", "86400"))
_REDIS_URL = os.getenv("REDIS_URL", "")

# What the QVAC service sends as the answer when its LLM is switched off
# (workers/qvac-service/src/query.js). True only until somebody switches it on.
LLM_OFF_NOTICES = ("The AI model is switched off.", "No context available.")


def _redis_client(timeout_seconds: int = TIMEOUT_SECONDS):
    if not _REDIS_URL:
        return None
    try:
        return connect(_REDIS_URL, timeout_seconds)
    except Exception as exc:
        logger.debug("Redis unavailable for the answer cache: %s", exc)
        return None


def _cache_key(course_id: str, query: str) -> str:
    return f"rag:cache:{course_id}:{hashlib.sha256(query.encode()).hexdigest()}"


def _version_key(course_id: str) -> str:
    return f"rag:version:{course_id}"


def answer_key(query: str, course_id: str, kind: str) -> str:
    """The query under which to look for an answer, and to store it once written.

    Read it once, before the search: it holds the version of the course material, so an
    answer that was being written while the material changed is never given again.
    """
    version: Any = 0
    client = _redis_client() if _ENABLED else None
    if client is not None:
        try:
            version = client.get(_version_key(course_id)) or 0
        except Exception as exc:
            logger.debug("Course version unknown: %s", exc)
            version = uuid.uuid4().hex  # matches no other request
    return f"{version}:{kind}:{query}"


def get_cached(query: str, course_id: str) -> Optional[Any]:
    """Return the cached answer dict of this exact query, else None."""
    if not _ENABLED:
        return None
    client = _redis_client()
    if client is None:
        return None
    try:
        raw = client.get(_cache_key(course_id, query))
        if raw:
            logger.info("Answer cache HIT for course '%s'", course_id)
            return json.loads(raw)
    except Exception as exc:
        logger.debug("Cache lookup error: %s", exc)
    return None


def set_cached(query: str, course_id: str, answer: Any) -> None:
    """Store the answer of this query in Redis."""
    if not _ENABLED or answer["answer"].startswith(LLM_OFF_NOTICES):
        return
    client = _redis_client()
    if client is None:
        return
    try:
        client.set(_cache_key(course_id, query), json.dumps(answer, separators=(',', ':')), ex=_TTL)
        logger.debug("Answer cache SET for course '%s' (TTL=%ds)", course_id, _TTL)
    except Exception as exc:
        logger.debug("Cache store error: %s", exc)


def invalidate_course(course_id: str) -> int:
    """Delete every cached entry for a course. Used when its material changes.

    Returns the number of keys removed (0 if Redis is unavailable/disabled —
    never raises: the change to the course already happened, and entries expire).
    """
    if not _ENABLED:
        return 0
    # Losing this keeps answers from deleted material: worth a longer wait, off the event loop.
    client = _redis_client(PATIENT_TIMEOUT_SECONDS)
    if client is None:
        return 0
    try:
        client.incr(_version_key(course_id))
        keys = client.keys(f"rag:cache:{course_id}:*")
        if not keys:
            return 0
        client.delete(*keys)
        return len(keys)
    except Exception as exc:
        logger.warning("Cache invalidation error for course '%s': %s", course_id, exc)
        return 0
