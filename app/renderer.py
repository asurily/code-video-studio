from __future__ import annotations

import math
import os
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from app.domain import ProjectStatus, RenderJob, RenderStatus
from app.repository import Repository
from app.services import WorkflowError, now_iso


class CodeCanvasRenderer:
    """Deterministic raster renderer backed by Pillow and FFmpeg.

    The interface is intentionally renderer-agnostic so a Manim compiler can be
    added later without changing the workflow, job API, or player UI.
    """

    def __init__(self, repository: Repository, output_root: Path):
        self.repository = repository
        self.output_root = output_root
        self.output_root.mkdir(parents=True, exist_ok=True)

    def create_job(self, project_id: str) -> RenderJob:
        project = self.repository.get_project(project_id)
        if not project:
            raise WorkflowError("项目不存在")
        if project.status not in {ProjectStatus.RENDER_AUTHORIZED, ProjectStatus.DELIVERY_READY}:
            raise WorkflowError("项目尚未获得正式渲染授权")
        active = self.repository.latest_render_job(project_id)
        if active and active.status in {RenderStatus.QUEUED, RenderStatus.RENDERING}:
            return active
        timestamp = now_iso()
        job = RenderJob(
            id=str(uuid4()),
            project_id=project_id,
            status=RenderStatus.QUEUED,
            progress=0,
            message="等待渲染 Worker",
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.repository.create_render_job(job)
        self.repository.audit(project_id, "render.queued", {"job_id": job.id}, timestamp)
        return job

    def run_job(self, job_id: str) -> None:
        job = self.repository.get_render_job(job_id)
        if not job:
            return
        project = self.repository.get_project(job.project_id)
        if not project:
            self._fail(job, "项目不存在")
            return
        try:
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise RuntimeError("未找到 FFmpeg")

            width = int(os.environ.get("CVS_RENDER_WIDTH", "1280"))
            height = int(os.environ.get("CVS_RENDER_HEIGHT", "720"))
            fps = int(os.environ.get("CVS_RENDER_FPS", "24"))
            duration = int(os.environ.get("CVS_RENDER_DURATION", str(project.duration_seconds)))
            total_frames = duration * fps
            job_dir = self.output_root / project.id / job.id
            job_dir.mkdir(parents=True, exist_ok=True)
            output = job_dir / "final.mp4"
            output_url = f"/renders/{project.id}/{job.id}/final.mp4"

            self.repository.update_project_status(project.id, ProjectStatus.RENDERING, now_iso())
            self._update(job.id, RenderStatus.RENDERING, 1, "正在初始化确定性渲染器")
            command = [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
                "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output),
            ]
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            assert process.stdin is not None
            for frame_index in range(total_frames):
                t = frame_index / fps
                frame = self._render_frame(project.title, project.topic, t, duration, width, height)
                process.stdin.write(frame.tobytes())
                if frame_index % max(fps, 1) == 0:
                    progress = min(94, 3 + int(91 * frame_index / max(total_frames, 1)))
                    self._update(job.id, RenderStatus.RENDERING, progress, self._progress_message(t, duration))
            process.stdin.close()
            return_code = process.wait()
            stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
            if return_code != 0:
                raise RuntimeError(stderr or f"FFmpeg 退出码 {return_code}")

            self.repository.update_render_job(
                job.id, RenderStatus.COMPLETED, 100, "动画已生成",
                now_iso(), str(output), output_url, None,
            )
            self.repository.update_project_status(project.id, ProjectStatus.DELIVERY_READY, now_iso())
            self.repository.audit(project.id, "render.completed", {"job_id": job.id, "output_url": output_url}, now_iso())
        except Exception as exc:  # renderer errors must be persisted for the UI
            self._fail(job, str(exc))

    def _fail(self, job: RenderJob, message: str) -> None:
        self.repository.update_render_job(job.id, RenderStatus.FAILED, job.progress, "渲染失败", now_iso(), error=message)
        self.repository.update_project_status(job.project_id, ProjectStatus.RENDER_AUTHORIZED, now_iso())
        self.repository.audit(job.project_id, "render.failed", {"job_id": job.id, "error": message}, now_iso())

    def _update(self, job_id: str, status: RenderStatus, progress: int, message: str) -> None:
        self.repository.update_render_job(job_id, status, progress, message, now_iso())

    @staticmethod
    def _progress_message(t: float, duration: int) -> str:
        ratio = t / max(duration, 1)
        if ratio < 0.25:
            return "绘制复杂波形与问题引入"
        if ratio < 0.63:
            return "绘制正弦谐波分量"
        if ratio < 0.92:
            return "合成傅里叶级数逼近动画"
        return "编码 MP4 并写入元数据"

    def _render_frame(self, title: str, topic: str, t: float, duration: int, width: int, height: int) -> Image.Image:
        image = Image.new("RGB", (width, height), "#0d1f1a")
        draw = ImageDraw.Draw(image)
        fonts = self._fonts(width)
        margin = int(width * 0.055)
        self._background(draw, width, height)
        draw.text((margin, 30), "CODE VIDEO STUDIO  ·  DETERMINISTIC RENDER", font=fonts["meta"], fill="#83a89c")
        progress = max(0.0, min(1.0, t / max(duration, 1)))
        draw.rounded_rectangle((margin, height - 42, width - margin, height - 34), radius=4, fill="#29443b")
        draw.rounded_rectangle((margin, height - 42, margin + (width - 2 * margin) * progress, height - 34), radius=4, fill="#ff6b3d")

        first = duration * 0.25
        second = duration * 0.63
        third = duration * 0.92
        if t < first:
            local = t / max(first, 1)
            self._scene_intro(draw, fonts, title, topic, local, width, height, margin)
        elif t < second:
            local = (t - first) / max(second - first, 1)
            self._scene_components(draw, fonts, local, width, height, margin)
        elif t < third:
            local = (t - second) / max(third - second, 1)
            self._scene_synthesis(draw, fonts, local, width, height, margin)
        else:
            local = (t - third) / max(duration - third, 1)
            self._scene_summary(draw, fonts, local, width, height, margin)
        return image

    @staticmethod
    def _font_path() -> str | None:
        candidates = [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        return next((path for path in candidates if Path(path).exists()), None)

    def _fonts(self, width: int) -> dict[str, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
        path = self._font_path()
        sizes = {"title": int(width * .044), "h2": int(width * .028), "body": int(width * .019), "meta": int(width * .011), "small": int(width * .014)}
        return {name: ImageFont.truetype(path, size) if path else ImageFont.load_default() for name, size in sizes.items()}

    @staticmethod
    def _background(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
        gap = max(36, width // 28)
        for x in range(0, width, gap):
            draw.line((x, 0, x, height), fill="#132a23", width=1)
        for y in range(0, height, gap):
            draw.line((0, y, width, y), fill="#132a23", width=1)
        draw.ellipse((width - 270, -150, width + 80, 200), outline="#23483d", width=2)

    def _scene_intro(self, draw: ImageDraw.ImageDraw, fonts: dict, title: str, topic: str, p: float, width: int, height: int, margin: int) -> None:
        draw.text((margin, 88), "01  从复杂开始", font=fonts["h2"], fill="#ff6b3d")
        draw.text((margin, 145), title, font=fonts["title"], fill="#f5f2e9")
        graph = (margin, int(height * .38), width - margin, int(height * .77))
        self._axes(draw, graph)
        reveal = max(.03, min(1, p * 1.35))
        self._plot(draw, graph, lambda x: self._square_sum(x, 11), "#f4c95d", 4, reveal)
        if p > .55:
            text = "看似复杂的周期波形，能否由简单的正弦波组成？"
            draw.text((margin, height - 120), text, font=fonts["body"], fill="#d9e8e2")

    def _scene_components(self, draw: ImageDraw.ImageDraw, fonts: dict, p: float, width: int, height: int, margin: int) -> None:
        draw.text((margin, 88), "02  拆成简单分量", font=fonts["h2"], fill="#ff6b3d")
        draw.text((margin, 140), "每个正弦波拥有不同的频率与振幅", font=fonts["body"], fill="#f5f2e9")
        colors = ["#58c4dd", "#b8dfd2", "#f4c95d"]
        harmonics = [1, 3, 5]
        top = int(height * .30)
        graph_height = int(height * .16)
        for index, (n, color) in enumerate(zip(harmonics, colors)):
            y = top + index * int(height * .18)
            graph = (int(width * .28), y, width - margin, y + graph_height)
            draw.text((margin, y + graph_height // 3), f"{n} 次谐波", font=fonts["small"], fill=color)
            self._axes(draw, graph, subtle=True)
            reveal = max(0, min(1, p * 1.8 - index * .22))
            self._plot(draw, graph, lambda x, n=n: math.sin(n * x) / n, color, 3, reveal)
        if p > .72:
            draw.text((margin, height - 90), "振幅逐渐减小，频率逐渐升高", font=fonts["body"], fill="#d9e8e2")

    def _scene_synthesis(self, draw: ImageDraw.ImageDraw, fonts: dict, p: float, width: int, height: int, margin: int) -> None:
        count = max(1, min(11, 1 + int(p * 10)))
        odd_count = count if count % 2 else count - 1
        draw.text((margin, 88), "03  叠加并逼近", font=fonts["h2"], fill="#ff6b3d")
        draw.text((margin, 140), f"加入到第 {odd_count} 次奇次谐波", font=fonts["body"], fill="#f5f2e9")
        badge = (width - margin - 210, 92, width - margin, 146)
        draw.rounded_rectangle(badge, radius=25, fill="#193c32", outline="#356a5a")
        draw.text((badge[0] + 24, badge[1] + 13), f"N = {odd_count}", font=fonts["small"], fill="#b8dfd2")
        graph = (margin, int(height * .31), width - margin, int(height * .76))
        self._axes(draw, graph)
        self._plot(draw, graph, lambda x: 1 if math.sin(x) >= 0 else -1, "#536f66", 2, 1)
        self._plot(draw, graph, lambda x: self._square_sum(x, odd_count), "#ff6b3d", 5, 1)
        draw.text((margin, height - 105), "灰色：目标波形    橙色：傅里叶级数近似", font=fonts["body"], fill="#d9e8e2")

    @staticmethod
    def _scene_summary(draw: ImageDraw.ImageDraw, fonts: dict, p: float, width: int, height: int, margin: int) -> None:
        draw.text((margin, 88), "04  核心结论", font=fonts["h2"], fill="#ff6b3d")
        draw.text((margin, 152), "复杂，可以由简单组成。", font=fonts["title"], fill="#f5f2e9")
        items = ["不同频率的正弦波提供形状细节", "奇次谐波逐项叠加，近似不断改善", "频域让复杂信号拥有清晰的结构"]
        for index, text in enumerate(items):
            if p < index * .18:
                continue
            y = 285 + index * 92
            draw.ellipse((margin, y + 8, margin + 20, y + 28), fill="#ff6b3d")
            draw.text((margin + 45, y), text, font=fonts["body"], fill="#d9e8e2")
        draw.text((margin, height - 92), "FOURIER SERIES  ·  CODE-RENDERED", font=fonts["meta"], fill="#83a89c")

    @staticmethod
    def _axes(draw: ImageDraw.ImageDraw, graph: tuple[int, int, int, int], subtle: bool = False) -> None:
        left, top, right, bottom = graph
        color = "#29483e" if subtle else "#3c5c52"
        mid = (top + bottom) // 2
        draw.line((left, mid, right, mid), fill=color, width=2)
        draw.line((left, top, left, bottom), fill=color, width=2)
        for i in range(1, 9):
            x = left + (right - left) * i / 8
            draw.line((x, top, x, bottom), fill="#183229", width=1)

    def _plot(self, draw: ImageDraw.ImageDraw, graph: tuple[int, int, int, int], fn, color: str, width: int, reveal: float) -> None:
        left, top, right, bottom = graph
        samples = 420
        visible = max(2, int(samples * reveal))
        amplitude = (bottom - top) * .38
        middle = (top + bottom) / 2
        points = []
        for i in range(visible):
            x_value = 4 * math.pi * i / (samples - 1)
            px = left + (right - left) * i / (samples - 1)
            value = max(-1.25, min(1.25, fn(x_value)))
            points.append((px, middle - value * amplitude))
        if len(points) > 1:
            draw.line(points, fill=color, width=width, joint="curve")

    @staticmethod
    def _square_sum(x: float, max_harmonic: int) -> float:
        return (4 / math.pi) * sum(math.sin(n * x) / n for n in range(1, max_harmonic + 1, 2))
