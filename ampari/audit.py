"""Audit and access logging.

Events are enqueued and drained by a background task that (1) persists each to
the ``audit_log`` table and (2) emits it as a single JSON line on stdout. The
data path never waits on logging, and a logging failure is reported to stderr
without affecting the triggering request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ampari.config import Settings
from ampari.models import AuditLogEntry

log = logging.getLogger("ampari.audit")

_SENTINEL = object()


class AuditService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.settings = settings
        self._queue: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._worker())

    async def stop(self) -> None:
        if self._task is not None:
            await self._queue.put(_SENTINEL)
            await self._task
            self._task = None

    async def drain(self) -> None:
        """Wait until the queue is fully processed (used by tests)."""
        await self._queue.join()

    # -- public recording API -------------------------------------------------

    def audit_admin(
        self,
        actor: str,
        action: str,
        *,
        target: str | None = None,
        bucket: str | None = None,
        outcome: str = "success",
        details: dict | None = None,
    ) -> None:
        """Record a state-changing admin action (no-op unless AMPARI_AUDIT_LOG)."""
        if not self.settings.audit_log:
            return
        self._enqueue(
            {
                "kind": "admin",
                "actor": actor,
                "action": action,
                "target": target,
                "bucket": bucket,
                "outcome": outcome,
                "details": details or {},
            }
        )

    def access(
        self,
        *,
        access_key_id: str | None,
        operation: str,
        bucket: str | None,
        object_key: str | None,
        status: int,
    ) -> None:
        """Record an S3 access event. Caller decides whether the bucket opts in."""
        self._enqueue(
            {
                "kind": "access",
                "access_key_id": access_key_id,
                "operation": operation,
                "bucket": bucket,
                "object_key": object_key,
                "status": status,
            }
        )

    # -- internals ------------------------------------------------------------

    def _enqueue(self, event: dict) -> None:
        event.setdefault("ts", datetime.now(UTC))
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:  # pragma: no cover - unbounded queue
            print("ampari: audit queue full, dropping event", file=sys.stderr)

    async def _worker(self) -> None:
        while True:
            item = await self._queue.get()
            if item is _SENTINEL:
                self._queue.task_done()
                break
            try:
                await self._handle(item)
            except Exception as exc:  # noqa: BLE001 - logging must never crash
                print(f"ampari: audit write failed: {exc!r}", file=sys.stderr)
            finally:
                self._queue.task_done()

    async def _handle(self, event: dict) -> None:
        ts = event.get("ts") or datetime.now(UTC)
        entry = AuditLogEntry(
            ts=ts,
            kind=event["kind"],
            actor=event.get("actor"),
            action=event.get("action"),
            target=event.get("target"),
            bucket=event.get("bucket"),
            object_key=event.get("object_key"),
            access_key_id=event.get("access_key_id"),
            operation=event.get("operation"),
            status=event.get("status"),
            outcome=event.get("outcome"),
            details=event.get("details") or {},
        )
        # Emit to stdout first so a DB failure still surfaces the event.
        self._emit_stdout(entry)
        async with self.sessionmaker() as session:
            session.add(entry)
            await session.commit()

    def _emit_stdout(self, entry: AuditLogEntry) -> None:
        event = entry.to_event()
        event.pop("id", None)
        if isinstance(event.get("ts"), datetime):  # pragma: no cover
            event["ts"] = event["ts"].isoformat()
        elif entry.ts is not None:
            event["ts"] = entry.ts.isoformat()
        print(json.dumps(event, separators=(",", ":"), default=str), flush=True)
