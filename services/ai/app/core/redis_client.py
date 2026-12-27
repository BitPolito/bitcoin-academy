"""One way to connect to Redis from the synchronous code."""
import redis

# These calls can run on the event loop: a Redis that does not answer must fail fast.
TIMEOUT_SECONDS = 1
# At startup and in a worker thread nobody waits, and giving up costs more.
PATIENT_TIMEOUT_SECONDS = 10


def timeouts(seconds: int = TIMEOUT_SECONDS) -> dict[str, int]:
    return {"socket_connect_timeout": seconds, "socket_timeout": seconds}


def connect(url: str, timeout_seconds: int = TIMEOUT_SECONDS) -> redis.Redis:
    return redis.Redis.from_url(url, decode_responses=True, **timeouts(timeout_seconds))


def connect_at_startup(url: str) -> redis.Redis:
    """A client of a Redis that answers now, even slowly. Raises when it does not."""
    connect(url, PATIENT_TIMEOUT_SECONDS).ping()
    return connect(url)
