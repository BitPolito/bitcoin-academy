"""One way to connect to Redis from the synchronous code."""
import redis

# These calls can run on the event loop: a Redis that does not answer must fail fast.
REDIS_TIMEOUTS = {"socket_connect_timeout": 1, "socket_timeout": 1}


def connect(url: str) -> redis.Redis:
    return redis.Redis.from_url(url, decode_responses=True, **REDIS_TIMEOUTS)
