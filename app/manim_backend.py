from __future__ import annotations

import os
import math
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable


REGIONS = {
    "center": "ORIGIN", "top": "UP * 2.6", "bottom": "DOWN * 2.6",
    "left": "LEFT * 4.2", "right": "RIGHT * 4.2",
    "top_left": "UP * 2.5 + LEFT * 4", "top_right": "UP * 2.5 + RIGHT * 4",
    "bottom_left": "DOWN * 2.5 + LEFT * 4", "bottom_right": "DOWN * 2.5 + RIGHT * 4",
}


class ManimRenderCancelled(RuntimeError):
    pass


class ManimBackend:
    def __init__(self) -> None:
        environment_executable = Path(sys.executable).parent / "manim"
        self.executable = shutil.which("manim") or (
            str(environment_executable) if environment_executable.is_file() else None
        )

    def status(self) -> dict:
        return {
            "backend": "manim",
            "available": self.executable is not None,
            "executable": self.executable,
        }

    def generate_source(self, project_title: str, spec: dict) -> str:
        lines = [
            "from manim import *",
            "import numpy as np",
            "import av",
            "from PIL import Image as PILImage",
            "",
            "_pillow_fromarray = PILImage.fromarray",
            "def _manim_pillow13_fromarray(array, mode=None):",
            "    if mode in {'RGB', 'RGBA'} and getattr(array, 'ndim', 0) == 2:",
            "        array = np.repeat(array[:, :, None], 3 if mode == 'RGB' else 4, axis=2)",
            "    if mode in {'RGB', 'RGBA'} and getattr(array, 'dtype', None) != np.uint8:",
            "        array = array.astype(np.uint8)",
            "    return _pillow_fromarray(array, mode=mode)",
            "PILImage.fromarray = _manim_pillow13_fromarray",
            "",
            "class VideoMobject(ImageMobject):",
            "    def __init__(self, path, loop=False, media_start=0.0, playback_rate=1.0):",
            "        self._container = av.open(path)",
            "        self._stream = self._container.streams.video[0]",
            "        self._fps = float(self._stream.average_rate or 24)",
            "        self._duration = float(self._stream.duration * self._stream.time_base) if self._stream.duration else 0.0",
            "        self._loop = loop",
            "        self._media_start = max(0.0, float(media_start))",
            "        self._playback_rate = max(0.01, float(playback_rate))",
            "        self._elapsed = 0.0",
            "        self._iterator = iter(self._container.decode(video=0))",
            "        self._last_index = -1",
            "        self._last_pixels = None",
            "        first = self._frame_for_time(self._media_start)",
            "        super().__init__(first)",
            "        self.add_updater(self._advance)",
            "    def _reset(self):",
            "        self._container.seek(0)",
            "        self._iterator = iter(self._container.decode(video=0))",
            "        self._last_index = -1",
            "        self._last_pixels = None",
            "    def _frame_for_time(self, seconds):",
            "        if self._loop and self._duration > 0:",
            "            seconds = seconds % self._duration",
            "        index = max(0, int(seconds * self._fps))",
            "        if index == self._last_index and self._last_pixels is not None:",
            "            return self._last_pixels",
            "        if index < self._last_index:",
            "            self._reset()",
            "        frame = None",
            "        while self._last_index < index:",
            "            try:",
            "                frame = next(self._iterator)",
            "                self._last_index += 1",
            "            except StopIteration:",
            "                if not self._loop:",
            "                    break",
            "                self._reset()",
            "        if frame is None:",
            "            try:",
            "                frame = next(self._iterator)",
            "                self._last_index += 1",
            "            except StopIteration:",
            "                self._reset()",
            "                frame = next(self._iterator)",
            "                self._last_index = 0",
            "        self._last_pixels = frame.to_ndarray(format='rgba')",
            "        return self._last_pixels",
            "    def _advance(self, _mobject, dt):",
            "        self._elapsed += dt",
            "        pixels = self._frame_for_time(self._media_start + self._elapsed * self._playback_rate)",
            "        self.pixel_array = pixels",
            "        self.orig_alpha_pixel_array = pixels",
            "    def close(self):",
            "        self.clear_updaters()",
            "        self._container.close()",
            "",
            "class GeneratedScene(Scene):",
            "    def construct(self):",
            "        self.camera.background_color = '#102720'",
        ]
        video_variables: list[str] = []
        for scene_index, scene in enumerate(spec.get("scenes", [])):
            if scene_index:
                lines.append("        self.play(FadeOut(*self.mobjects), run_time=0.35)")
            variables: dict[str, str] = {}
            entry_targets = {
                action.get("target") for action in scene.get("timeline", [])
                if action.get("action") in {"create", "write", "fade_in"}
            }
            for object_index, item in enumerate(scene.get("objects", [])):
                if item.get("type") == "audio":
                    continue
                object_id = str(item.get("id", f"object_{object_index}"))
                variable = f"obj_{scene_index}_{object_index}_{self._identifier(object_id)}"
                variables[object_id] = variable
                if item.get("type") == "video":
                    video_variables.append(variable)
                if item.get("font_asset_path") and item.get("font_family") and item.get("type") in {"text", "callout"}:
                    lines.append(f"        with register_font({str(item['font_asset_path'])!r}):")
                    lines.append(f"            {variable} = {self._object_expression(item)}")
                else:
                    lines.append(f"        {variable} = {self._object_expression(item)}")
                lines.append(f"        {variable}.move_to({self._region(item.get('region'))})")
                if object_id not in entry_targets:
                    lines.append(f"        self.add({variable})")

            timeline = sorted(scene.get("timeline", []), key=lambda item: float(item.get("at", 0)))
            cursor = 0.0
            for action in timeline:
                at = max(0.0, float(action.get("at", 0)))
                duration = max(0.05, float(action.get("duration", 0.5)))
                if at > cursor:
                    lines.append(f"        self.wait({at - cursor:.3f})")
                animation = self._animation_expression(action, variables)
                if animation:
                    lines.append(f"        self.play({animation}, run_time={duration:.3f})")
                else:
                    lines.append(f"        self.wait({duration:.3f})")
                cursor = max(cursor, at + duration)
            scene_duration = max(0.0, float(scene.get("duration", 0)))
            if scene_duration > cursor:
                lines.append(f"        self.wait({scene_duration - cursor:.3f})")
        for variable in video_variables:
            lines.append(f"        {variable}.close()")
        if not spec.get("scenes"):
            lines.append(f"        self.add(Text({project_title!r}))")
            lines.append("        self.wait(1)")
        return "\n".join(lines) + "\n"

    def render(
        self,
        project_title: str,
        spec: dict,
        job_dir: Path,
        width: int,
        height: int,
        fps: int,
        cancel_requested: Callable[[], bool],
    ) -> Path:
        if not self.executable:
            raise RuntimeError("已选择 Manim 后端，但当前环境未安装 manim 可执行程序")
        job_dir.mkdir(parents=True, exist_ok=True)
        source_path = job_dir / "generated_scene.py"
        source_path.write_text(self.generate_source(project_title, spec), encoding="utf-8")
        media_dir = job_dir / "manim-media"
        command = [
            self.executable, "-q", "h", "--disable_caching", "--format", "mp4",
            "--media_dir", str(media_dir), "--output_file", "video-only.mp4",
            "-r", f"{width},{height}", "--fps", str(fps),
            str(source_path), "GeneratedScene",
        ]
        log_path = job_dir / "manim.log"
        with log_path.open("w+", encoding="utf-8") as log:
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, text=True)
            deadline = time.monotonic() + max(10, int(os.environ.get("CVS_MANIM_TIMEOUT_SECONDS", "3600")))
            while process.poll() is None:
                if cancel_requested():
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    raise ManimRenderCancelled("用户取消了 Manim 渲染任务")
                if time.monotonic() >= deadline:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    raise RuntimeError("Manim 渲染超过时间上限")
                time.sleep(0.25)
            log.flush()
            log.seek(0)
            output_log = log.read()
        if process.returncode != 0:
            raise RuntimeError(output_log[-4000:] or f"Manim 退出码 {process.returncode}")
        candidates = list(media_dir.rglob("video-only.mp4"))
        if not candidates:
            raise RuntimeError("Manim 未生成预期的 MP4 文件")
        output = job_dir / "video-only.mp4"
        shutil.copy2(candidates[0], output)
        return output

    def _object_expression(self, item: dict) -> str:
        kind = str(item.get("type", "text"))
        content = str(item.get("content", item.get("label", "")))
        color = repr(str(item.get("color", "#F5F2E9")))
        if kind == "math_formula":
            return f"MathTex({content!r}, color={color}).scale(0.9)"
        if kind in {"text", "callout"}:
            font = f", font={str(item['font_family'])!r}" if item.get("font_family") else ""
            return f"Text({content!r}, color={color}, font_size=38{font})"
        if kind == "image" and item.get("asset_path"):
            return f"ImageMobject({str(item['asset_path'])!r}).scale_to_fit_height(4.5)"
        if kind == "video" and item.get("asset_path"):
            return (
                f"VideoMobject({str(item['asset_path'])!r}, loop={bool(item.get('loop', False))!r}, "
                f"media_start={float(item.get('media_start', 0))!r}, "
                f"playback_rate={float(item.get('playback_rate', 1))!r}).scale_to_fit_height(4.5)"
            )
        if kind == "arrow":
            return f"Arrow(LEFT * 1.5, RIGHT * 1.5, color={color})"
        if kind == "shape":
            shape = str(item.get("shape", "rectangle"))
            return f"Circle(radius=1.3, color={color})" if shape == "circle" else f"RoundedRectangle(width=4, height=2, corner_radius=0.2, color={color})"
        if kind == "function_plot":
            frequency = float(item.get("frequency", 1))
            amplitude = float(item.get("amplitude", 1))
            phase = float(item.get("phase", 0))
            angle = f"({frequency!r} * x + {phase!r})"
            function = item.get("function", "sin")
            if function == "fourier":
                terms = float(item.get("terms", 1))
                components = [f"{min(1.0, terms - i)!r} * np.sin({2 * i + 1} * {angle}) / {2 * i + 1}"
                              for i in range(math.ceil(terms))]
                expression = "(4 / np.pi) * (" + " + ".join(components) + ")"
            elif function == "square":
                expression = f"(1.0 if np.sin({angle}) >= 0 else -1.0)"
            elif function == "linear":
                expression = f"({angle} - np.pi) / np.pi"
            else:
                expression = f"np.{'cos' if function == 'cos' else 'sin'}({angle})"
            axes = "Axes(x_range=[0,2*np.pi,np.pi/2], y_range=[-1.5,1.5,0.5], x_length=6, y_length=3, tips=False)"
            return f"(lambda axes: VGroup(axes, axes.plot(lambda x: {amplitude!r} * ({expression}), color={color})) )({axes})"
        if kind in {"axes", "line_chart"}:
            return "Axes(x_range=[-4,4,1], y_range=[-3,3,1], x_length=6, y_length=4, tips=False)"
        if kind == "bar_chart":
            values = item.get("values") or [1, 2, 3]
            safe_values = [float(value) for value in values[:8]]
            return f"BarChart(values={safe_values!r}, y_range=[0,{max(safe_values + [1]) * 1.2:.3f},1], y_length=4, x_length=6)"
        if kind == "table":
            rows = item.get("rows") or [[content or "Data"]]
            safe_rows = [[str(cell) for cell in row[:5]] for row in rows[:6]]
            return f"Table({safe_rows!r}, include_outer_lines=True).scale(0.55)"
        return f"Text({content!r}, color={color}, font_size=36)"

    def _animation_expression(self, action: dict, variables: dict[str, str]) -> str | None:
        name = str(action.get("action", "wait"))
        target = variables.get(str(action.get("target", "")))
        if name == "wait" or name == "camera_move" or not target:
            return None
        if name == "create": return f"Create({target})"
        if name == "write": return f"Write({target})"
        if name == "fade_in": return f"FadeIn({target})"
        if name == "fade_out": return f"FadeOut({target})"
        if name == "move": return f"{target}.animate.move_to({self._region(action.get('to_region') or action.get('region'))})"
        if name == "scale": return f"{target}.animate.scale({float(action.get('factor', 1.2))!r})"
        if name == "rotate": return f"Rotate({target}, angle={float(action.get('angle', 0.5))!r})"
        if name in {"highlight", "indicate", "transform"}: return f"Indicate({target})"
        return None

    @staticmethod
    def _identifier(value: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_]", "_", value)[:40] or "item"

    @staticmethod
    def _region(value: object) -> str:
        return REGIONS.get(str(value or "center"), "ORIGIN")
