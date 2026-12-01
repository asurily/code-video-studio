from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, DefaultDict


logger = logging.getLogger("code_video_studio.access")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)
logger.propagate = False


@dataclass
class MetricValue:
    count: int = 0
    duration_seconds: float = 0.0


class RequestMetrics:
    def __init__(self) -> None:
        self.started_at = time.time()
        self._lock = threading.Lock()
        self._requests: DefaultDict[tuple[str, str, int], MetricValue] = defaultdict(MetricValue)
        self._in_flight = 0

    def begin(self) -> None:
        with self._lock:
            self._in_flight += 1

    def finish(self, method: str, route: str, status: int, duration_seconds: float) -> None:
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)
            value = self._requests[(method, route, status)]
            value.count += 1
            value.duration_seconds += duration_seconds

    def render_prometheus(self, queue_status: dict[str, Any] | None = None) -> str:
        with self._lock:
            entries = list(self._requests.items())
            in_flight = self._in_flight
        lines = [
            "# HELP code_video_studio_uptime_seconds Process uptime in seconds.",
            "# TYPE code_video_studio_uptime_seconds gauge",
            f"code_video_studio_uptime_seconds {time.time() - self.started_at:.3f}",
            "# HELP code_video_studio_http_requests_in_flight Requests currently being handled.",
            "# TYPE code_video_studio_http_requests_in_flight gauge",
            f"code_video_studio_http_requests_in_flight {in_flight}",
            "# HELP code_video_studio_http_requests_total HTTP requests by route and status.",
            "# TYPE code_video_studio_http_requests_total counter",
        ]
        for (method, route, status), value in sorted(entries):
            labels = f'method="{method}",route="{_escape(route)}",status="{status}"'
            lines.append(f"code_video_studio_http_requests_total{{{labels}}} {value.count}")
        lines.extend([
            "# HELP code_video_studio_http_request_duration_seconds_sum Total request duration by route and status.",
            "# TYPE code_video_studio_http_request_duration_seconds_sum counter",
        ])
        for (method, route, status), value in sorted(entries):
            labels = f'method="{method}",route="{_escape(route)}",status="{status}"'
            lines.append(
                f"code_video_studio_http_request_duration_seconds_sum{{{labels}}} "
                f"{value.duration_seconds:.6f}"
            )
        if queue_status is not None:
            lines.extend([
                "# HELP code_video_studio_workers_online Render workers with a recent heartbeat.",
                "# TYPE code_video_studio_workers_online gauge",
                f"code_video_studio_workers_online {int(queue_status.get('online_worker_count', 0))}",
                "# HELP code_video_studio_render_jobs Render jobs by status.",
                "# TYPE code_video_studio_render_jobs gauge",
            ])
            jobs = queue_status.get("jobs", {})
            for status in ("queued", "rendering", "cancel_requested", "canceled", "completed", "failed"):
                lines.append(
                    f'code_video_studio_render_jobs{{status="{status}"}} {int(jobs.get(status, 0))}'
                )
        return "\n".join(lines) + "\n"


def log_access(**fields: object) -> None:
    logger.info(json.dumps(fields, ensure_ascii=False, separators=(",", ":")))


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


metrics = RequestMetrics()
