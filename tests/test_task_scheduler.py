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


async def test_overlap_prevention():
    """Running a task that's already executing should be prevented."""
    import asyncio
    s = TaskScheduler()

    started = asyncio.Event()
    can_finish = asyncio.Event()

    async def slow_task():
        started.set()
        await can_finish.wait()
        return TaskResult(
            task_name="slow", success=True,
            started_at="2024-01-01T00:00:00",
            finished_at="2024-01-01T00:00:02",
        )

    s.register("slow", slow_task, interval=60)

    # Start the slow task
    task1 = asyncio.create_task(s.run_now("slow"))
    await started.wait()

    # Try to run it again — should be rejected
    result2 = await s.run_now("slow")
    assert result2 is not None
    assert result2.success is False
    assert "already running" in (result2.error or "").lower()

    # Let the first task finish
    can_finish.set()
    result1 = await task1
    assert result1.success is True


async def test_cancellation_during_execution():
    """Cancellation during task execution should be handled safely."""
    import asyncio
    s = TaskScheduler()

    async def cancellable_task():
        await asyncio.sleep(10)  # Long-running
        return TaskResult(
            task_name="cancellable", success=True,
            started_at="2024-01-01T00:00:00",
            finished_at="2024-01-01T00:00:10",
        )

    s.register("cancellable", cancellable_task, interval=60)

    # Start the task
    task = asyncio.create_task(s.run_now("cancellable"))
    await asyncio.sleep(0.1)  # Let it start

    # Cancel it
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    # The executing set should be cleaned up
    assert "cancellable" not in s._executing


async def test_toggle_task():
    """Test the toggle_task method that manages runners."""
    s = TaskScheduler()
    s.register("test", dummy_success, interval=60, enabled=False)

    # Toggle on (scheduler not running, so no runner created)
    result = await s.toggle_task("test", True)
    assert result is True
    assert s.get_task("test").enabled is True

    # Toggle off
    result = await s.toggle_task("test", False)
    assert result is True
    assert s.get_task("test").enabled is False

    # Toggle nonexistent
    result = await s.toggle_task("nonexistent", True)
    assert result is False


async def test_partial_failure_reporting():
    """Task results should be recorded even when tasks report partial failure."""
    s = TaskScheduler()

    async def partial_failure_task():
        return TaskResult(
            task_name="partial", success=True,  # Partial = success=True but with error
            started_at="2024-01-01T00:00:00",
            finished_at="2024-01-01T00:00:01",
            details={"errors": 2, "partial_failure": True},
            error="2 item(s) failed",
        )

    s.register("partial", partial_failure_task, interval=60)
    result = await s.run_now("partial")
    assert result.success is True
    assert result.details["partial_failure"] is True
    assert result.error is not None

    history = s.get_history()
    assert len(history) == 1
    assert history[0]["error"] is not None
