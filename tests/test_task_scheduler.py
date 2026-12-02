"""Tests for task_scheduler.py."""
import asyncio
import pytest
from task_scheduler import TaskScheduler, TaskResult


async def dummy_success():
    return TaskResult(
        task_name="dummy",
        success=True,
        started_at="2024-01-01T00:00:00",
        finished_at="2024-01-01T00:00:01",
        details={"items": 5},
    )


async def dummy_failure():
    return TaskResult(
        task_name="dummy",
        success=False,
        started_at="2024-01-01T00:00:00",
        finished_at="2024-01-01T00:00:01",
        error="Test error",
    )


async def test_register_task():
    s = TaskScheduler()
    s.register("test", dummy_success, interval=60, enabled=False)
    tasks = s.list_tasks()
    assert len(tasks) == 1
    assert tasks[0]["name"] == "test"
    assert tasks[0]["enabled"] is False


async def test_run_now_success():
    s = TaskScheduler()
    s.register("test", dummy_success, interval=60)
    result = await s.run_now("test")
    assert result is not None
    assert result.success is True
    assert result.details == {"items": 5}


async def test_run_now_failure():
    s = TaskScheduler()
    s.register("test", dummy_failure, interval=60)
    result = await s.run_now("test")
    assert result.success is False
    assert result.error == "Test error"


async def test_run_now_not_found():
    s = TaskScheduler()
    result = await s.run_now("nonexistent")
    assert result is None


async def test_history():
    s = TaskScheduler()
    s.register("test", dummy_success, interval=60)
    await s.run_now("test")
    await s.run_now("test")
    history = s.get_history()
    assert len(history) == 2
    assert history[0]["success"] is True


async def test_enable_disable():
    s = TaskScheduler()
    s.register("test", dummy_success, interval=60, enabled=False)
    s.set_enabled("test", True)
    task = s.get_task("test")
    assert task.enabled is True
    s.set_enabled("test", False)
    assert task.enabled is False


async def test_task_counts():
    s = TaskScheduler()
    s.register("test", dummy_success, interval=60)
    await s.run_now("test")
    task = s.get_task("test")
    assert task.run_count == 1
    assert task.error_count == 0
