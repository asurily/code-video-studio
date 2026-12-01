from __future__ import annotations

import os
import copy
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

from PIL import Image
from fontTools.ttLib import TTFont, TTLibFileIsCollectionError

from app.compiler import AnimationCompiler
from app.domain import ProjectStatus, RenderJob, RenderStatus, Stage
from app.dsl import validate_animation_spec
from app.manim_backend import ManimBackend, ManimRenderCancelled
from app.repository import Repository
from app.services import WorkflowError, WorkflowService, now_iso
from app.speech import SpeechProvider, speech_provider_from_env
from app.storage import LocalObjectStorage, ObjectStorage
from app.tracing import inject_traceparent


class RenderCancelled(RuntimeError):
    pass


class CodeCanvasRenderer:
    """Deterministic DSL renderer backed by Pillow and FFmpeg."""

    def __init__(
        self,
        repository: Repository,
        output_root: Path,
        speech_provider: SpeechProvider | None = None,
        *,
        storage: ObjectStorage | None = None,
        asset_storage: ObjectStorage | None = None,
    ):
        self.repository = repository
        self.output_root = output_root
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.storage = storage or LocalObjectStorage(output_root)
        self.asset_storage = asset_storage or LocalObjectStorage(output_root)
        self.compiler = AnimationCompiler()
        self.manim_backend = ManimBackend()
        self.speech_provider = speech_provider or speech_provider_from_env()

    def backend_status(self) -> dict:
        return {
            "selection_mode": "per_project",
            "default": "pillow",
            "pillow": {"available": shutil.which("ffmpeg") is not None},
            "manim": self.manim_backend.status(),
        }

    def create_job(self, project_id: str) -> RenderJob:
        project = self.repository.get_project(project_id)
        if not project:
            raise WorkflowError("项目不存在")
        if project.status not in {ProjectStatus.RENDER_AUTHORIZED, ProjectStatus.DELIVERY_READY}:
            raise WorkflowError("项目尚未获得正式渲染授权")
        self._validated_spec(project_id)
        active = self.repository.latest_render_job(project_id)
        if active and active.status in {RenderStatus.QUEUED, RenderStatus.RENDERING, RenderStatus.CANCEL_REQUESTED}:
            return active
        timestamp = now_iso()
        job = RenderJob(
            id=str(uuid4()), project_id=project_id, status=RenderStatus.QUEUED,
            progress=0, message="已进入持久化渲染队列",
            max_attempts=max(1, int(os.environ.get("CVS_RENDER_MAX_ATTEMPTS", "3"))),
            created_at=timestamp, updated_at=timestamp,
            traceparent=inject_traceparent(),
        )
        self.repository.create_render_job(job)
        self.repository.update_project_status(project_id, ProjectStatus.RENDERING, timestamp)
        self.repository.audit(project_id, "render.queued", {"job_id": job.id}, timestamp)
        return job

    def cancel_job(self, project_id: str) -> RenderJob:
        job = self.repository.latest_render_job(project_id)
        if not job:
            raise WorkflowError("没有可取消的渲染任务")
        if job.status not in {RenderStatus.QUEUED, RenderStatus.RENDERING, RenderStatus.CANCEL_REQUESTED}:
            raise WorkflowError("当前任务不能取消")
        result = self.repository.request_render_cancel(job.id, now_iso())
        if not result:
            raise WorkflowError("取消任务失败")
        if result.status == RenderStatus.CANCELED:
            self.repository.update_project_status(project_id, ProjectStatus.RENDER_AUTHORIZED, now_iso())
        self.repository.audit(project_id, "render.cancel_requested", {"job_id": job.id}, now_iso())
        return result

    def retry_job(self, project_id: str) -> RenderJob:
        job = self.repository.latest_render_job(project_id)
        if not job:
            raise WorkflowError("没有可重试的渲染任务")
        result = self.repository.retry_render_job(job.id, now_iso())
        if not result:
            raise WorkflowError("只有失败或已取消的任务可以重试")
        self.repository.update_project_status(project_id, ProjectStatus.RENDERING, now_iso())
        self.repository.audit(project_id, "render.retried", {"job_id": job.id}, now_iso())
        return result

    def create_previews(self, project_id: str) -> dict:
        project = self.repository.get_project(project_id)
        if not project:
            raise WorkflowError("项目不存在")
        artifact = self._validated_spec(project_id)
        preview_dir = self.output_root / project_id / "previews" / artifact.content_hash.removeprefix("sha256:")[:16]
        preview_dir.mkdir(parents=True, exist_ok=True)
        width = int(os.environ.get("CVS_PREVIEW_WIDTH", "960"))
        height = int(os.environ.get("CVS_PREVIEW_HEIGHT", "540"))
        urls: list[dict] = []
        cursor = 0.0
        resolved_spec = self._resolve_assets(project_id, artifact.content)
        for index, scene in enumerate(artifact.content["scenes"]):
            duration = float(scene["duration"])
            time_seconds = cursor + min(max(duration * .55, .05), max(duration - .01, .05))
            frame = self.compiler.render_frame(project.title, resolved_spec, time_seconds, width, height)
            filename = f"scene-{index + 1:02d}.png"
            preview_path = preview_dir / filename
            frame.save(preview_path, "PNG", optimize=True)
            key = f"{project_id}/previews/{preview_dir.name}/{filename}"
            self.storage.put_file(preview_path, key, "image/png")
            urls.append({
                "scene_id": scene.get("scene_id", f"scene_{index + 1:02d}"),
                "time_seconds": round(time_seconds, 3),
                "url": f"/renders/{project_id}/previews/{preview_dir.name}/{filename}",
            })
            cursor += duration
        self.repository.audit(project_id, "preview.generated", {
            "animation_spec_hash": artifact.content_hash,
            "frame_count": len(urls),
        }, now_iso())
        return {"animation_spec_hash": artifact.content_hash, "previews": urls}

    def run_job(self, job_id: str) -> None:
        job = self.repository.get_render_job(job_id)
        if not job:
            return
        project = self.repository.get_project(job.project_id)
        if not project:
            self._fail(job, "项目不存在")
            return
        process: subprocess.Popen | None = None
        try:
            if job.cancel_requested:
                raise RenderCancelled("任务在执行前已取消")
            artifact = self._validated_spec(project.id)
            spec = self._resolve_assets(project.id, artifact.content)
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise RuntimeError("未找到 FFmpeg")
            width = int(os.environ.get("CVS_RENDER_WIDTH", "1280"))
            height = int(os.environ.get("CVS_RENDER_HEIGHT", "720"))
            fps = int(os.environ.get("CVS_RENDER_FPS", "24"))
            spec_duration = sum(float(scene["duration"]) for scene in spec["scenes"])
            duration = float(os.environ.get("CVS_RENDER_DURATION", str(spec_duration)))
            total_frames = max(1, int(duration * fps))
            job_dir = self.output_root / project.id / job.id
            job_dir.mkdir(parents=True, exist_ok=True)
            video_only = job_dir / "video-only.mp4"
            output = job_dir / "final.mp4"
            output_url = f"/renders/{project.id}/{job.id}/final.mp4"
            subtitle_path = job_dir / "subtitles.vtt"
            subtitle_url = f"/renders/{project.id}/{job.id}/subtitles.vtt"

            self.repository.update_project_status(project.id, ProjectStatus.RENDERING, now_iso())
            self._update(job.id, RenderStatus.RENDERING, 1, "正在编译动画 DSL")
            backend = project.render_backend
            if backend == "manim":
                self._update(job.id, RenderStatus.RENDERING, 5, "正在生成并执行 Manim 场景")
                self.manim_backend.render(
                    project.title, spec, job_dir, width, height, fps,
                    lambda: self.repository.is_render_cancel_requested(job.id),
                )
                self._update(job.id, RenderStatus.RENDERING, 94, "Manim 动画已编码")
            elif backend == "pillow":
                command = [
                    ffmpeg, "-y", "-loglevel", "error",
                    "-f", "rawvideo", "-pix_fmt", "rgb24",
                    "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
                    "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(video_only),
                ]
                process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
                assert process.stdin is not None
                for frame_index in range(total_frames):
                    time_seconds = frame_index / fps
                    frame = self.compiler.render_frame(project.title, spec, time_seconds, width, height)
                    process.stdin.write(frame.tobytes())
                    if frame_index % max(fps, 1) == 0:
                        if self.repository.is_render_cancel_requested(job.id):
                            raise RenderCancelled("用户取消了渲染任务")
                        progress = min(94, 3 + int(91 * frame_index / total_frames))
                        self._update(job.id, RenderStatus.RENDERING, progress, self._progress_message(spec, time_seconds))
                process.stdin.close()
                return_code = process.wait()
                stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
                if return_code != 0:
                    raise RuntimeError(stderr or f"FFmpeg 退出码 {return_code}")
            else:
                raise RuntimeError(f"未知渲染后端：{backend}")

            self._write_subtitles(spec, subtitle_path)
            self._update(job.id, RenderStatus.RENDERING, 96, "正在生成旁白与字幕")
            has_audio = self._finalize_media(
                ffmpeg, video_only, output, spec, job_dir, job.id,
            )

            output_uri = self.storage.put_file(
                output, f"{project.id}/{job.id}/final.mp4", "video/mp4",
            )
            self.storage.put_file(
                subtitle_path, f"{project.id}/{job.id}/subtitles.vtt", "text/vtt; charset=utf-8",
            )
            self.repository.finish_render_job(
                job.id, RenderStatus.COMPLETED, 100, "动画已生成",
                now_iso(), output_uri, output_url, subtitle_url, has_audio, None,
            )
            self.repository.update_project_status(project.id, ProjectStatus.DELIVERY_READY, now_iso())
            self.repository.audit(project.id, "render.completed", {
                "job_id": job.id,
                "output_url": output_url,
                "animation_spec_hash": artifact.content_hash,
                "subtitle_url": subtitle_url,
                "speech": self.speech_provider.status(),
            }, now_iso())
        except (RenderCancelled, ManimRenderCancelled) as exc:
            if process and process.poll() is None:
                process.kill()
                process.wait()
            self._cancel(job, str(exc))
        except Exception as exc:
            if process and process.poll() is None:
                process.kill()
                process.wait()
            self._fail(job, str(exc))

    def render_spec_frame(self, project_id: str, time_seconds: float, width: int = 960, height: int = 540) -> Image.Image:
        project = self.repository.get_project(project_id)
        if not project:
            raise WorkflowError("项目不存在")
        artifact = self._validated_spec(project_id)
        return self.compiler.render_frame(
            project.title,
            self._resolve_assets(project_id, artifact.content),
            time_seconds,
            width,
            height,
        )

    def _validated_spec(self, project_id: str):
        artifact = self.repository.latest_artifact(project_id, Stage.ANIMATION_SPEC)
        if not artifact:
            raise WorkflowError("尚未生成动画规格")
        if artifact.stale:
            raise WorkflowError("动画规格已过期，请重新生成")
        report = validate_animation_spec(artifact.content)
        if not report.valid:
            errors = "；".join(issue.message for issue in report.issues if issue.level == "error")
            raise WorkflowError(f"动画规格未通过校验：{errors}")
        project = self.repository.get_project(project_id)
        if project:
            WorkflowService._validate_backend_compatibility(project, artifact.content)
        return artifact

    def _resolve_assets(self, project_id: str, spec: dict) -> dict:
        resolved = copy.deepcopy(spec)
        for scene in resolved.get("scenes", []):
            for item in scene.get("objects", []):
                if item.get("type") in {"image", "video", "audio"} and item.get("asset_id"):
                    asset = self.repository.get_asset(project_id, str(item["asset_id"]))
                    if asset:
                        item["asset_path"] = str(self.asset_storage.materialize_uri(asset.storage_path))
                if item.get("font_asset_id"):
                    font_asset = self.repository.get_asset(project_id, str(item["font_asset_id"]))
                    if font_asset:
                        font_path = self.asset_storage.materialize_uri(font_asset.storage_path)
                        item["font_asset_path"] = str(font_path)
                        family = self._font_family(font_path)
                        if family:
                            item["font_family"] = family
        return resolved

    @staticmethod
    def _font_family(path: Path) -> str | None:
        try:
            font = TTFont(str(path), lazy=True)
        except TTLibFileIsCollectionError:
            font = TTFont(str(path), lazy=True, fontNumber=0)
        try:
            names = font["name"].names
            for name_id in (16, 1):
                for record in names:
                    if record.nameID == name_id:
                        value = record.toUnicode().strip()
                        if value:
                            return value
        finally:
            font.close()
        return None

    def _fail(self, job: RenderJob, message: str) -> None:
        result = self.repository.fail_or_requeue_render_job(job.id, message, now_iso())
        if result and result.status == RenderStatus.FAILED:
            self.repository.update_project_status(job.project_id, ProjectStatus.RENDER_AUTHORIZED, now_iso())
        self.repository.audit(job.project_id, "render.failed", {
            "job_id": job.id,
            "error": message,
            "will_retry": bool(result and result.status == RenderStatus.QUEUED),
        }, now_iso())

    def _cancel(self, job: RenderJob, message: str) -> None:
        self.repository.finish_render_job(job.id, RenderStatus.CANCELED, 0, "任务已取消", now_iso(), error=message)
        self.repository.update_project_status(job.project_id, ProjectStatus.RENDER_AUTHORIZED, now_iso())
        self.repository.audit(job.project_id, "render.canceled", {"job_id": job.id}, now_iso())

    def _write_subtitles(self, spec: dict, output_path: Path) -> None:
        lines = ["WEBVTT", ""]
        cursor = 0.0
        cue = 1
        for scene in spec.get("scenes", []):
            duration = float(scene.get("duration", 0))
            narration = str(scene.get("narration", "")).replace("-->", "→").strip()
            if narration:
                lines.extend([
                    str(cue),
                    f"{self._vtt_time(cursor)} --> {self._vtt_time(cursor + duration)}",
                    narration,
                    "",
                ])
                cue += 1
            cursor += duration
        output_path.write_text("\n".join(lines), encoding="utf-8")

    def _finalize_media(
        self,
        ffmpeg: str,
        video_only: Path,
        output: Path,
        spec: dict,
        job_dir: Path,
        job_id: str,
    ) -> bool:
        effect_tracks = self._audio_tracks(spec)
        has_voice = self.speech_provider.enabled and any(
            str(scene.get("narration", "")).strip() for scene in spec.get("scenes", [])
        )
        if not has_voice and not effect_tracks:
            video_only.replace(output)
            return False
        audio_paths: list[Path] = []
        durations: list[float] = []
        for index, scene in enumerate(spec.get("scenes", [])):
            if self.repository.is_render_cancel_requested(job_id):
                raise RenderCancelled("用户在旁白生成阶段取消了任务")
            duration = float(scene.get("duration", 0))
            narration = str(scene.get("narration", "")).strip()
            durations.append(duration)
            if narration and self.speech_provider.enabled:
                audio_path = job_dir / f"voice-{index + 1:02d}.mp3"
                self.speech_provider.synthesize(narration, audio_path)
            else:
                audio_path = job_dir / f"silence-{index + 1:02d}.wav"
                silence = subprocess.run(
                    [
                        ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
                        "-i", "anullsrc=r=48000:cl=stereo", "-t", str(duration), str(audio_path),
                    ],
                    capture_output=True,
                    text=True,
                )
                if silence.returncode != 0:
                    raise RuntimeError(silence.stderr or "生成静音旁白片段失败")
            audio_paths.append(audio_path)
        if not audio_paths:
            video_only.replace(output)
            return False
        command = [ffmpeg, "-y", "-loglevel", "error", "-i", str(video_only)]
        for audio_path in audio_paths:
            command.extend(["-i", str(audio_path)])
        for track in effect_tracks:
            if track["loop"]:
                command.extend(["-stream_loop", "-1"])
            if track["media_start"] > 0:
                command.extend(["-ss", str(track["media_start"])])
            command.extend(["-i", track["path"]])
        filters = []
        labels = []
        for index, duration in enumerate(durations):
            label = f"a{index}"
            filters.append(
                f"[{index + 1}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad,atrim=0:{duration}[{label}]"
            )
            labels.append(f"[{label}]")
        filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[narration]")
        mix_labels = ["[narration]"]
        for index, track in enumerate(effect_tracks):
            input_index = 1 + len(audio_paths) + index
            label = f"effect{index}"
            delay_ms = max(0, int(round(track["start"] * 1000)))
            filters.append(
                f"[{input_index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{track['duration']},adelay={delay_ms}|{delay_ms},"
                f"volume={track['volume']}[{label}]"
            )
            mix_labels.append(f"[{label}]")
        final_audio = "narration"
        if effect_tracks:
            filters.append(
                f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:"
                "normalize=0:dropout_transition=0[mixed]"
            )
            final_audio = "mixed"
        command.extend([
            "-filter_complex", ";".join(filters),
            "-map", "0:v:0", "-map", f"[{final_audio}]", "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(output),
        ])
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(result.stderr or "旁白与视频混合失败")
        video_only.unlink(missing_ok=True)
        return has_voice or bool(effect_tracks)

    @staticmethod
    def _audio_tracks(spec: dict) -> list[dict]:
        tracks: list[dict] = []
        scene_cursor = 0.0
        for scene in spec.get("scenes", []):
            scene_duration = float(scene.get("duration", 0))
            for item in scene.get("objects", []):
                if item.get("type") != "audio" or not item.get("asset_path"):
                    continue
                start_at = float(item.get("start_at", 0))
                tracks.append({
                    "path": str(item["asset_path"]),
                    "start": scene_cursor + start_at,
                    "media_start": max(0.0, float(item.get("media_start", 0))),
                    "duration": float(item.get("media_duration", scene_duration - start_at)),
                    "volume": max(0.0, min(4.0, float(item.get("volume", 1)))),
                    "loop": bool(item.get("loop", False)),
                })
            scene_cursor += scene_duration
        return tracks

    @staticmethod
    def _vtt_time(seconds: float) -> str:
        milliseconds = max(0, int(round(seconds * 1000)))
        hours, remainder = divmod(milliseconds, 3_600_000)
        minutes, remainder = divmod(remainder, 60_000)
        secs, millis = divmod(remainder, 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"

    def _update(self, job_id: str, status: RenderStatus, progress: int, message: str) -> None:
        self.repository.update_render_job(job_id, status, progress, message, now_iso())

    @staticmethod
    def _progress_message(spec: dict, time_seconds: float) -> str:
        cursor = 0.0
        for index, scene in enumerate(spec.get("scenes", [])):
            cursor += float(scene.get("duration", 0))
            if time_seconds < cursor:
                return f"正在渲染场景 {index + 1}/{len(spec['scenes'])} · {scene.get('scene_id', '')}"
        return "正在编码 MP4 并写入元数据"
