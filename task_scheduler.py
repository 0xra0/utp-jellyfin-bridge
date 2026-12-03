"""
Async task scheduler for automated background tasks.

All automation is disabled by default. Users must explicitly enable
automatic actions via configuration.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Awaitable

logger = logging.getLogger(__name__)


@dataclass
class TaskResult:
    task_name: str
    success: bool
    started_at: str
    finished_at: str
    details: dict = field(default_factory=dict)
    error: str | None = None


@dataclass
class TaskDefinition:
    name: str
    func: Callable[[], Awaitable[TaskResult]]
    interval: float  # seconds
    enabled: bool = False
    last_run: datetime | None = None
    last_result: TaskResult | None = None
    run_count: int = 0
    error_count: int = 0


class TaskScheduler:
    """Runs background tasks on configurable intervals."""

    def __init__(self):
        self._tasks: dict[str, TaskDefinition] = {}
        self._runners: dict[str, asyncio.Task] = {}
        self._running = False
        self._history: list[TaskResult] = []
        self._max_history = 100
        # Track currently-executing tasks to prevent overlap
        self._executing: set[str] = set()

    def register(
        self,
        name: str,
        func: Callable[[], Awaitable[TaskResult]],
        interval: float,
        enabled: bool = False,
    ):
        """Register a new scheduled task."""
        self._tasks[name] = TaskDefinition(
            name=name, func=func, interval=interval, enabled=enabled
        )
        logger.info(
            "Registered task '%s' (interval=%ss, enabled=%s)",
            name, interval, enabled,
        )

    def set_enabled(self, name: str, enabled: bool):
        """Enable or disable a task."""
        if name in self._tasks:
            self._tasks[name].enabled = enabled
            logger.info("Task '%s' %s", name, "enabled" if enabled else "disabled")

    async def toggle_task(self, name: str, enabled: bool) -> bool:
        """Enable or disable a task and manage its runner.

        Returns True if the task was found, False otherwise.
        """
        task = self._tasks.get(name)
        if not task:
            return False
        task.enabled = enabled
        logger.info("Task '%s' %s", name, "enabled" if enabled else "disabled")

        if enabled and name not in self._runners and self._running:
            self._runners[name] = asyncio.create_task(self._run_loop(task))
        elif not enabled and name in self._runners:
            self._runners[name].cancel()
            try:
                await self._runners[name]
            except asyncio.CancelledError:
                pass
            del self._runners[name]
        return True

    def get_task(self, name: str) -> TaskDefinition | None:
        return self._tasks.get(name)

    def list_tasks(self) -> list[dict]:
        return [
            {
                "name": t.name,
                "enabled": t.enabled,
                "interval": t.interval,
                "last_run": t.last_run.isoformat() if t.last_run else None,
                "run_count": t.run_count,
                "error_count": t.error_count,
                "last_success": t.last_result.success if t.last_result else None,
            }
            for t in self._tasks.values()
        ]

    def get_history(self, limit: int = 20) -> list[dict]:
        return [
            {
                "task_name": r.task_name,
                "success": r.success,
                "started_at": r.started_at,
                "finished_at": r.finished_at,
                "details": r.details,
                "error": r.error,
            }
            for r in self._history[-limit:]
        ]

    async def start(self):
        """Start the scheduler — launches all enabled tasks."""
        if self._running:
            return
        self._running = True
        for name, task in self._tasks.items():
            if task.enabled:
                self._runners[name] = asyncio.create_task(self._run_loop(task))
        logger.info("Task scheduler started with %d active tasks", len(self._runners))

    async def stop(self):
        """Stop all running tasks."""
        self._running = False
        for runner in self._runners.values():
            runner.cancel()
        await asyncio.gather(*self._runners.values(), return_exceptions=True)
        self._runners.clear()
        logger.info("Task scheduler stopped")

    async def run_now(self, name: str) -> TaskResult | None:
        """Manually trigger a task immediately.

        Returns None if the task is not found or already running (overlap prevention).
        """
        task = self._tasks.get(name)
        if not task:
            return None
        if name in self._executing:
            logger.info("Task '%s' is already running, skipping manual trigger", name)
            return TaskResult(
                task_name=name,
                success=False,
                started_at=datetime.now(timezone.utc).isoformat(),
                finished_at=datetime.now(timezone.utc).isoformat(),
                error="Task is already running",
            )
        return await self._execute(task)

    async def _run_loop(self, task: TaskDefinition):
        """Main loop for a single task."""
        while self._running and task.enabled:
            try:
                await self._execute(task)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Unexpected error in task '%s': %s", task.name, e)
            await asyncio.sleep(task.interval)

    async def _execute(self, task: TaskDefinition) -> TaskResult:
        """Execute a single task run.

        Prevents overlapping executions of the same task.
        """
        # Overlap prevention
        if task.name in self._executing:
            logger.info("Task '%s' is already running, skipping", task.name)
            return TaskResult(
                task_name=task.name,
                success=False,
                started_at=datetime.now(timezone.utc).isoformat(),
                finished_at=datetime.now(timezone.utc).isoformat(),
                error="Task is already running (overlap prevention)",
            )

        self._executing.add(task.name)
        task.last_run = datetime.now(timezone.utc)
        started = datetime.now(timezone.utc)
        result: TaskResult
        try:
            result = await task.func()
            task.run_count += 1
            if not result.success:
                task.error_count += 1
        except asyncio.CancelledError:
            logger.info("Task '%s' was cancelled", task.name)
            result = TaskResult(
                task_name=task.name,
                success=False,
                started_at=started.isoformat(),
                finished_at=datetime.now(timezone.utc).isoformat(),
                error="Task cancelled",
            )
            task.run_count += 1
            task.error_count += 1
            raise  # Re-raise so the runner loop can break
        except Exception as e:
            task.run_count += 1
            task.error_count += 1
            result = TaskResult(
                task_name=task.name,
                success=False,
                started_at=started.isoformat(),
                finished_at=datetime.now(timezone.utc).isoformat(),
                error=str(e),
            )
            logger.error("Task '%s' failed: %s", task.name, e)
        finally:
            self._executing.discard(task.name)

        task.last_result = result
        self._history.append(result)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history:]

        logger.info(
            "Task '%s' %s (%.1fs)",
            task.name,
            "succeeded" if result.success else "failed",
            (
                datetime.fromisoformat(result.finished_at)
                - datetime.fromisoformat(result.started_at)
            ).total_seconds(),
        )
        return result
