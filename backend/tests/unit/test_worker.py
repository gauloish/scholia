import asyncio
import os
import signal

from scholia.core.config import Settings
from scholia.worker import run_worker


async def test_worker_starts_and_shuts_down_gracefully_on_sigterm() -> None:
    settings = Settings(app_env="test")
    task = asyncio.create_task(run_worker(settings))
    await asyncio.sleep(0.05)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(task, timeout=2.0)
