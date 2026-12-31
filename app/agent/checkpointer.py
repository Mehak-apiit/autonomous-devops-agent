import asyncio
import logging
import os
from collections.abc import AsyncIterator, Iterator, Sequence
from threading import Lock
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.memory import MemorySaver

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class AsyncSafePostgresSaver(BaseCheckpointSaver):
    """
    Windows 10 ProactorEventLoop-safe wrapper around sync PostgresSaver.
    MCP stdio subprocesses require ProactorEventLoop on Windows, while
    AsyncPostgresSaver requires SelectorEventLoop. Offloading sync psycopg
    operations to worker threads gives us durable PostgreSQL checkpoints
    with zero event-loop conflicts.
    """

    def __init__(self, conn_string: str):
        super().__init__()
        import psycopg
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row

        self._lock = Lock()
        self._conn = psycopg.connect(
            conn_string,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
        )
        self._saver = PostgresSaver(self._conn)
        self._saver.setup()

    # ---------- Sync API ----------
    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        with self._lock:
            return self._saver.get_tuple(config)

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        with self._lock:
            items = list(
                self._saver.list(config, filter=filter, before=before, limit=limit)
            )
        yield from items

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        with self._lock:
            return self._saver.put(config, checkpoint, metadata, new_versions)

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        with self._lock:
            self._saver.put_writes(config, writes, task_id, task_path=task_path)

    def delete_thread(self, thread_id: str) -> None:
        with self._lock:
            self._saver.delete_thread(thread_id)

    # ---------- Async API (delegated via asyncio.to_thread) ----------
    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(
            self.put, config, checkpoint, metadata, new_versions
        )

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(
            self.put_writes, config, writes, task_id, task_path
        )

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)


def _normalize_psycopg_url(db_url: str) -> str:
    """SQLAlchemy URL (postgresql+psycopg://...) ko plain psycopg URL mein convert karta hai."""
    if db_url.startswith("postgresql+psycopg://"):
        return db_url.replace("postgresql+psycopg://", "postgresql://", 1)
    if db_url.startswith("postgresql+asyncpg://"):
        return db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return db_url


_CACHED_CHECKPOINTER: BaseCheckpointSaver | None = None
_CHECKPOINTER_BACKEND: str = "uninitialized"


def get_checkpointer_backend() -> str:
    return _CHECKPOINTER_BACKEND


def get_shared_checkpointer() -> BaseCheckpointSaver:
    """
    PostgreSQL checkpoint saver return karta hai (if available & enabled).
    Fallback: MemorySaver (e.g. offline test ya missing package).
    """
    global _CACHED_CHECKPOINTER, _CHECKPOINTER_BACKEND
    if _CACHED_CHECKPOINTER is not None:
        return _CACHED_CHECKPOINTER

    enabled = os.getenv("ENABLE_POSTGRES_CHECKPOINT", "true").lower() not in {
        "0",
        "false",
        "no",
    }
    if not enabled:
        _CACHED_CHECKPOINTER = MemorySaver()
        _CHECKPOINTER_BACKEND = "memory"
        return _CACHED_CHECKPOINTER

    settings = get_settings()
    raw_url = getattr(settings, "database_url", None) or os.getenv("DATABASE_URL")
    if not raw_url:
        _CACHED_CHECKPOINTER = MemorySaver()
        _CHECKPOINTER_BACKEND = "memory"
        return _CACHED_CHECKPOINTER

    conn_str = _normalize_psycopg_url(str(raw_url))
    try:
        _CACHED_CHECKPOINTER = AsyncSafePostgresSaver(conn_str)
        _CHECKPOINTER_BACKEND = "postgres"
        logger.info("LangGraph durable PostgreSQL checkpointer initialized.")
    except Exception as exc:
        logger.warning(
            "Falling back to MemorySaver because Postgres checkpointer failed: %s",
            exc,
        )
        _CACHED_CHECKPOINTER = MemorySaver()
        _CHECKPOINTER_BACKEND = "memory"

    return _CACHED_CHECKPOINTER
