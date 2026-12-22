"""The API's shared Redis client.

arq's ``create_pool`` sets only a connect timeout, so a Redis that accepts a connection and
then goes silent would hold a caller for good. This client bounds every wait instead.
"""

from __future__ import annotations

import asyncio
from typing import Any

from arq.connections import ArqRedis, RedisSettings
from redis.asyncio import ConnectionPool
from redis.asyncio.client import Pipeline
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.config import Settings
from app.job_serialization import deserialize_job, serialize_job

# Longest wait for a connection, and then for each reply. The pub/sub pump passes its own
# timeout to each read, which wins over this one.
_TIMEOUT_S = 2.0


class _Pool(ConnectionPool):
    """Bounds the whole wait for a connection. redis-py connects under one pool-wide lock, so
    with only a socket timeout, callers queued behind a stalled handshake wait one timeout each."""

    async def get_connection(self, *args: Any, **kwargs: Any) -> Any:
        try:
            async with asyncio.timeout(_TIMEOUT_S):
                return await super().get_connection(*args, **kwargs)
        except TimeoutError:
            raise RedisTimeoutError("Timeout waiting for a Redis connection") from None


class _Pipeline(Pipeline):
    async def reset(self) -> None:
        # redis-py sends UNWATCH here, and a timeout on that leaks the connection's pool slot.
        # Dropping the socket ends the WATCH without waiting for an answer.
        if self.watching and self.connection:
            await self.connection.disconnect(nowait=True)
            self.watching = False
        await super().reset()  # type: ignore[no-untyped-call]

    # redis-py turns a connection lost while WATCHing into WatchError, which arq answers as
    # "already queued". Forgetting the WATCH first lets the real error reach the caller.
    async def _disconnect_reset_raise(self, conn: Any, error: Exception) -> None:
        self.watching = False
        await super()._disconnect_reset_raise(conn, error)  # type: ignore[no-untyped-call]

    async def _disconnect_raise_reset(self, conn: Any, error: Exception) -> None:
        self.watching = False
        await super()._disconnect_raise_reset(conn, error)


class _Client(ArqRedis):
    def pipeline(self, transaction: bool = True, shard_hint: str | None = None) -> Pipeline:
        return _Pipeline(self.connection_pool, self.response_callbacks, transaction, shard_hint)


async def open_redis(settings: Settings, *, conn_retries: int | None = None) -> ArqRedis:
    """A client for ``settings.redis_url``; raises when Redis is unreachable or silent."""
    dsn = RedisSettings.from_dsn(settings.redis_url)
    client = _Client(
        host=dsn.host,
        port=dsn.port,
        unix_socket_path=dsn.unix_socket_path,
        db=dsn.database,
        username=dsn.username,
        password=dsn.password,
        encoding="utf8",
        ssl=dsn.ssl,
        ssl_cert_reqs=dsn.ssl_cert_reqs,
        ssl_check_hostname=dsn.ssl_check_hostname,
        socket_connect_timeout=dsn.conn_timeout,
        socket_timeout=_TIMEOUT_S,
        job_serializer=serialize_job,
        job_deserializer=deserialize_job,
    )
    built = client.connection_pool
    # Cap the shared connection pool so runaway growth surfaces as a clear error
    # here instead of silently eating Redis `maxclients`. Generous: SSE fan-out
    # shares ONE pub/sub connection per process (app/realtime.py), so steady-state
    # usage is a handful of connections. (`redis_max_connections` is read via
    # getattr until app/config.Settings grows the field.)
    client.connection_pool = _Pool(
        built.connection_class,
        max_connections=getattr(settings, "redis_max_connections", 50),
        **built.connection_kwargs,
    )
    retries = dsn.conn_retries if conn_retries is None else conn_retries
    while True:
        try:
            await client.ping()
            return client
        except (RedisError, OSError):
            if retries <= 0:
                raise
            retries -= 1
            await asyncio.sleep(dsn.conn_retry_delay)
