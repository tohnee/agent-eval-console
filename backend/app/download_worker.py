import asyncio
import json
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from .catalog import benchmark_by_id
from .db import SessionLocal
from .models import DownloadJob
from .services.datasets import DatasetManager
from .settings import Settings

logger = logging.getLogger(__name__)


class DownloadWorker:
    def __init__(self, settings: Settings):
        self.datasets = DatasetManager(settings)
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._loop(), name="download-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task

    async def _loop(self) -> None:
        while not self._stop.is_set():
            job_id = self._claim_next()
            if job_id:
                await self._execute(job_id)
                continue
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=1)
            except TimeoutError:
                pass

    def _claim_next(self) -> str | None:
        with SessionLocal() as session:
            job = session.scalar(
                select(DownloadJob).where(DownloadJob.status == "queued").order_by(DownloadJob.created_at).limit(1)
            )
            if not job:
                return None
            job.status = "running"
            job.started_at = datetime.now(UTC)
            session.commit()
            return job.id

    async def _execute(self, job_id: str) -> None:
        with SessionLocal() as session:
            job = session.get(DownloadJob, job_id)
            if not job:
                return
            request = json.loads(job.request_json)
        results: list[dict[str, object]] = []
        try:
            for index, component in enumerate(request["components"]):
                with SessionLocal() as session:
                    job = session.get(DownloadJob, job_id)
                    if not job or job.status == "cancelling":
                        if job:
                            job.status = "cancelled"
                            job.finished_at = datetime.now(UTC)
                            session.commit()
                        return
                    job.current_item = component["id"]
                    session.commit()
                benchmark = benchmark_by_id(component["id"])
                result = await asyncio.to_thread(
                    self.datasets.prepare_selection,
                    benchmark,
                    int(component["tasks"]),
                    int(component["seed"]),
                    request["mode"] == "full",
                )
                results.append({"benchmark_id": component["id"], **result})
                with SessionLocal() as session:
                    job = session.get(DownloadJob, job_id)
                    if job:
                        job.completed_items = index + 1
                        job.bytes_on_disk = sum(int(item.get("bytes_on_disk", 0)) for item in results)
                        job.result_json = json.dumps({"datasets": results}, ensure_ascii=False)
                        session.commit()
            with SessionLocal() as session:
                job = session.get(DownloadJob, job_id)
                if job:
                    job.status = "completed"
                    job.current_item = ""
                    job.finished_at = datetime.now(UTC)
                    session.commit()
        except Exception as exc:
            logger.exception("download job %s failed", job_id)
            with SessionLocal() as session:
                job = session.get(DownloadJob, job_id)
                if job:
                    job.status = "failed"
                    job.error_message = str(exc)[-5000:]
                    job.finished_at = datetime.now(UTC)
                    session.commit()
