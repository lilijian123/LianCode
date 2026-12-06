import asyncio
from uuid import uuid4

from .active import WorkStopped
from .records import Records, stamp


class BackgroundJobs:
    """A session owns its workers. Their results and delivery state survive a restart."""

    def __init__(self, store, scope):
        self.records = Records(store, scope, "jobs")
        self.workers = {}

    def start(self, label, runner):
        key = uuid4().hex
        record = {"id": key, "label": label, "status": "queued", "result": "", "created": stamp(), "notified": False}
        with self.records.change() as jobs:
            jobs[key] = record
        self.workers[key] = asyncio.create_task(self._run(key, runner))
        return record

    async def _run(self, key, runner):
        with self.records.change() as jobs:
            jobs[key]["status"] = "running"
        try:
            result = await runner()
        except asyncio.CancelledError:
            self._finish(key, "cancelled", "已取消")
            raise
        except WorkStopped:
            self._finish(key, "cancelled", "已取消")
        except Exception as error:
            self._finish(key, "failed", str(error))
        else:
            self._finish(key, "completed", str(result))
        finally:
            self.workers.pop(key, None)

    def _finish(self, key, status, result):
        with self.records.change() as jobs:
            sequence = len(self._ordered_results(jobs)) + 1
            jobs[key].update(status=status, result=result, finished=stamp(), result_sequence=sequence)

    @staticmethod
    def _ordered_results(jobs):
        results = sorted((job for job in jobs.values() if "finished" in job),
                         key=lambda job: (job.get("result_sequence", 0), job["finished"], job["id"]))
        # Legacy results predate every stored sequence. Their finish times give them a stable prefix.
        for sequence, job in enumerate(results, 1):
            job.setdefault("result_sequence", sequence)
        return results

    def replay(self, after=0):
        """Return terminal results strictly after the last seen result_sequence."""
        return [job for job in self._ordered_results(self.records.load()) if job["result_sequence"] > after]

    def list(self):
        return list(self.records.load().values())

    def drain(self):
        with self.records.change() as jobs:
            completed = [job for job in jobs.values()
                         if job["status"] not in ("queued", "running") and not job["notified"]]
            for job in completed:
                job["notified"] = True
            return completed

    def recover(self):
        with self.records.change() as jobs:
            sequence = len(self._ordered_results(jobs))
            recovered = 0
            for key, job in jobs.items():
                if key not in self.workers and job["status"] in ("queued", "running"):
                    sequence += 1
                    recovered += 1
                    job.update(status="interrupted", result="应用退出时任务仍未完成", finished=stamp(),
                               result_sequence=sequence)
        return recovered

    async def cancel(self, key):
        worker = self.workers.pop(key, None)
        if worker is None:
            return False
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        if next(job for job in self.list() if job["id"] == key)["status"] == "queued":
            self._finish(key, "cancelled", "已取消")
        return True

    async def close(self):
        for key in tuple(self.workers):
            await self.cancel(key)
