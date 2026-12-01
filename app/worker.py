from __future__ import annotations

import argparse
import os
import signal
import socket
import threading
from pathlib import Path
from uuid import uuid4

from app.renderer import CodeCanvasRenderer
from app.repository import Repository
from app.services import now_iso
from app.tracing import extracted_context, record_error, tracer
from app.storage import storage_from_env


BASE_DIR = Path(__file__).resolve().parent.parent


class RenderWorker:
    def __init__(self, *, poll_seconds: float = 1.0, max_concurrent: int = 1):
        data_dir = Path(os.environ.get("CVS_DATA_DIR", BASE_DIR / "data"))
        renders_dir = Path(os.environ.get("CVS_RENDERS_DIR", BASE_DIR / "renders"))
        assets_dir = Path(os.environ.get("CVS_ASSETS_DIR", BASE_DIR / "assets"))
        self.repository = Repository(os.environ.get("CVS_DATABASE_URL", str(data_dir / "studio.db")))
        self.renderer = CodeCanvasRenderer(
            self.repository,
            renders_dir,
            storage=storage_from_env("renders", renders_dir),
            asset_storage=storage_from_env("assets", assets_dir),
        )
        self.poll_seconds = max(.1, poll_seconds)
        self.max_concurrent = max(1, max_concurrent)
        self.worker_id = os.environ.get(
            "CVS_WORKER_ID",
            f"{socket.gethostname()}-{os.getpid()}-{str(uuid4())[:8]}",
        )
        self.stop_event = threading.Event()

    def stop(self, *_):
        self.stop_event.set()

    def run(self, once: bool = False) -> int:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        processed = 0
        while not self.stop_event.is_set():
            self.repository.heartbeat_worker(self.worker_id, now_iso(), "idle", None)
            job = self.repository.claim_next_render_job(
                self.worker_id,
                now_iso(),
                max_concurrent=self.max_concurrent,
            )
            if job:
                self.repository.heartbeat_worker(self.worker_id, now_iso(), "rendering", job.id)
                trace_context = extracted_context(job.traceparent)
                with tracer.start_as_current_span("render.job", context=trace_context) as span:
                    span.set_attribute("render.job_id", job.id)
                    span.set_attribute("project.id", job.project_id)
                    span.set_attribute("worker.id", self.worker_id)
                    try:
                        self.renderer.run_job(job.id)
                        completed = self.repository.get_render_job(job.id)
                        if completed:
                            span.set_attribute("render.status", completed.status.value)
                            span.set_attribute("render.attempt", completed.attempt)
                    except Exception as exc:
                        record_error(span, exc)
                        raise
                processed += 1
                self.repository.heartbeat_worker(self.worker_id, now_iso(), "idle", None)
            if once:
                break
            self.stop_event.wait(self.poll_seconds)
        self.repository.heartbeat_worker(self.worker_id, now_iso(), "stopped", None)
        return processed


def main() -> None:
    parser = argparse.ArgumentParser(description="Code Video Studio durable render worker")
    parser.add_argument("--once", action="store_true", help="claim at most one job and exit")
    parser.add_argument("--poll-seconds", type=float, default=float(os.environ.get("CVS_WORKER_POLL_SECONDS", "1")))
    parser.add_argument("--max-concurrent", type=int, default=int(os.environ.get("CVS_MAX_CONCURRENT_RENDERS", "1")))
    args = parser.parse_args()
    worker = RenderWorker(poll_seconds=args.poll_seconds, max_concurrent=args.max_concurrent)
    worker.run(once=args.once)


if __name__ == "__main__":
    main()
