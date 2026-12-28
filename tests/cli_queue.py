"""The Redis an operator command hands work to, and the worker that takes it over."""

from tests.test_file_scan import FakeRedis


class CliQueue(FakeRedis):
    def __init__(self):
        super().__init__()
        self.jobs: list[tuple] = []

    async def set(self, key, value, **kwargs):
        self.store[key] = value

    async def get(self, key):
        return self.store.get(key)

    async def enqueue_job(self, name, *args, **kwargs):
        self.jobs.append((name, *args))

    async def aclose(self):
        pass

    async def run_scans(self) -> None:
        """Run the queued scans as the worker does: in another process, which holds only what
        Redis was given."""
        from app.security import worker_ticket
        from app.worker import main as worker

        worker_ticket._LOCAL_SCAN_TICKETS.clear()
        for _name, *args in [job for job in self.jobs if job[0] == "scan_file_job"]:
            await worker.scan_file_job({"redis": self, "job_try": 1}, *args)


def use_cli_queue(monkeypatch) -> CliQueue:
    from app.services import redis_pool

    queue = CliQueue()

    async def open_redis(settings, *, conn_retries=None):
        return queue

    monkeypatch.setattr(redis_pool, "open_redis", open_redis)
    return queue
