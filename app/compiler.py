from __future__ import annotations

import math
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

try:
    import av
except ImportError:  # pragma: no cover - dependency status is surfaced at runtime
    av = None


@dataclass(frozen=True)
class ObjectState:
    opacity: float = 1.0
    highlighted: bool = False
    region: str | None = None


class VideoFrameReader:
    def __init__(self) -> None:
        self._sources: dict[str, dict[str, Any]] = {}

    def frame_at(self, path: str, seconds: float, loop: bool = False) -> Image.Image | None:
        if av is None:
            return None
        source = self._sources.get(path)
        if source is None:
            source = self._open(path)
            self._sources[path] = source
        duration = source["duration"]
        target = max(0.0, seconds % duration if loop and duration > 0 else min(seconds, max(duration - .001, 0)))
        if target + .001 < source["time"]:
            source["container"].seek(0, stream=source["stream"])
            source["frames"] = source["container"].decode(source["stream"])
            source["time"] = 0.0
        chosen = source.get("image")
        for frame in source["frames"]:
            frame_time = float(frame.time or 0)
            chosen = frame.to_image().convert("RGBA")
            source["image"] = chosen
            source["time"] = frame_time
            if frame_time >= target:
                break
        return chosen.copy() if chosen else None

    @staticmethod
    def _open(path: str) -> dict[str, Any]:
        container = av.open(path)
        stream = container.streams.video[0]
        duration = float(stream.duration * stream.time_base) if stream.duration else 0.0
        return {
            "container": container, "stream": stream, "frames": container.decode(stream),
            "duration": max(duration, .001), "time": 0.0, "image": None,
        }


class AnimationCompiler:
    """Compile the validated animation DSL into deterministic Pillow frames."""

    background = "#0d1f1a"
    panel = "#173129"
    ink = "#f5f2e9"
    muted = "#91aaa1"
    accent = "#ff6b3d"
    mint = "#b8dfd2"
    line = "#35574c"

    def __init__(self) -> None:
        self.video_reader = VideoFrameReader()

    def render_frame(
        self,
        project_title: str,
        spec: dict[str, Any],
        time_seconds: float,
        width: int,
        height: int,
    ) -> Image.Image:
        scenes = spec.get("scenes", [])
        if not scenes:
            raise ValueError("动画规格没有场景")
        total_duration = sum(float(scene.get("duration", 0)) for scene in scenes)
        scene_index, local_time = self._locate_scene(scenes, time_seconds)
        scene = scenes[scene_index]

        image = Image.new("RGB", (width, height), self.background)
        draw = ImageDraw.Draw(image)
        fonts = self._fonts(width)
        self._background(draw, width, height)
        margin = int(width * 0.055)
        draw.text((margin, int(height * .035)), "CODE VIDEO STUDIO  ·  DSL COMPILED", font=fonts["meta"], fill=self.muted)
        draw.text((width - margin, int(height * .035)), f"{scene_index + 1:02d} / {len(scenes):02d}", font=fonts["meta"], fill=self.muted, anchor="ra")

        objects = scene.get("objects", [])
        region_positions: dict[str, int] = {}
        region_totals: dict[str, int] = {}
        for item in objects:
            region = str(item.get("region", "center"))
            region_totals[region] = region_totals.get(region, 0) + 1
        for item in objects:
            region = str(item.get("region", "center"))
            item_index = region_positions.get(region, 0)
            region_positions[region] = item_index + 1
            state = self._object_state(item, scene.get("timeline", []), local_time)
            effective_region = state.region or region
            rect = self._region_rect(effective_region, item_index, region_totals.get(region, 1), width, height)
            if "box" in item:
                x, y, w, h = item["box"]
                rect = (int(x * width), int(y * height), int((x + w) * width), int((y + h) * height))
            self._draw_object(image, item, rect, state, fonts, local_time)

        narration = str(scene.get("narration", "")).strip()
        if narration:
            self._draw_narration(draw, narration, width, height, fonts)
        progress = max(0.0, min(1.0, time_seconds / max(total_duration, .001)))
        draw.rounded_rectangle((margin, height - 24, width - margin, height - 17), radius=4, fill="#29443b")
        draw.rounded_rectangle((margin, height - 24, margin + (width - 2 * margin) * progress, height - 17), radius=4, fill=self.accent)
        draw.text((margin, height - 49), project_title, font=fonts["meta"], fill=self.muted)
        return image

    @staticmethod
    def _locate_scene(scenes: list[dict[str, Any]], time_seconds: float) -> tuple[int, float]:
        cursor = 0.0
        clamped = max(0.0, time_seconds)
        for index, scene in enumerate(scenes):
            duration = float(scene.get("duration", 0))
            if clamped < cursor + duration or index == len(scenes) - 1:
                return index, max(0.0, min(duration, clamped - cursor))
            cursor += duration
        return len(scenes) - 1, 0.0

    def _object_state(self, item: dict[str, Any], timeline: list[dict[str, Any]], local_time: float) -> ObjectState:
        actions = sorted((action for action in timeline if action.get("target") == item.get("id")), key=lambda action: float(action.get("at", 0)))
        entry_actions = {"create", "write", "fade_in"}
        opacity = 0.0 if any(action.get("action") in entry_actions for action in actions) else 1.0
        highlighted = False
        region: str | None = None
        for action in actions:
            start = float(action.get("at", 0))
            duration = max(float(action.get("duration", 0)), .001)
            progress = max(0.0, min(1.0, (local_time - start) / duration))
            name = action.get("action")
            if name in entry_actions and local_time >= start:
                opacity = max(opacity, progress)
            elif name == "fade_out" and local_time >= start:
                opacity = min(opacity, 1.0 - progress)
            elif name in {"highlight", "indicate"} and start <= local_time <= start + duration:
                highlighted = True
            elif name == "move" and local_time >= start + duration:
                region = action.get("to_region") or action.get("region")
        return ObjectState(opacity=max(0.0, min(1.0, opacity)), highlighted=highlighted, region=region)

    @staticmethod
    def _region_rect(region: str, index: int, total: int, width: int, height: int) -> tuple[int, int, int, int]:
        margin_x = int(width * .08)
        content_top = int(height * .13)
        content_bottom = int(height * .78)
        gap = int(height * .02)
        regions = {
            "top": (margin_x, content_top, width - margin_x, int(height * .31)),
            "center": (margin_x, int(height * .31), width - margin_x, int(height * .68)),
            "bottom": (margin_x, int(height * .61), width - margin_x, content_bottom),
            "left": (margin_x, content_top, int(width * .48), content_bottom),
            "right": (int(width * .52), content_top, width - margin_x, content_bottom),
            "top_left": (margin_x, content_top, int(width * .48), int(height * .42)),
            "top_right": (int(width * .52), content_top, width - margin_x, int(height * .42)),
            "bottom_left": (margin_x, int(height * .47), int(width * .48), content_bottom),
            "bottom_right": (int(width * .52), int(height * .47), width - margin_x, content_bottom),
        }
        left, top, right, bottom = regions.get(region, regions["center"])
        if total <= 1:
            return left, top, right, bottom
        slot_height = max(1, (bottom - top - gap * (total - 1)) // total)
        slot_top = top + index * (slot_height + gap)
        return left, slot_top, right, slot_top + slot_height

    def _draw_object(
        self,
        image: Image.Image,
        item: dict[str, Any],
        rect: tuple[int, int, int, int],
        state: ObjectState,
        fonts: dict[str, ImageFont.FreeTypeFont | ImageFont.ImageFont],
        local_time: float,
    ) -> None:
        if state.opacity <= 0:
            return
        layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        kind = str(item.get("type", "text"))
        content = str(item.get("content", item.get("label", "")))
        color = str(item.get("color", self.ink))
        base_font = fonts["title"] if item.get("region") == "top" else fonts["body"]
        object_font = self._asset_font(item.get("font_asset_path"), getattr(base_font, "size", 28)) or base_font
        if kind in {"text", "math_formula"}:
            self._draw_centered_text(draw, content, rect, object_font, color)
        elif kind == "callout":
            draw.rounded_rectangle(rect, radius=18, fill=self.panel, outline=self.accent if state.highlighted else self.line, width=4 if state.highlighted else 2)
            inset = int((rect[2] - rect[0]) * .05)
            self._draw_centered_text(draw, content, (rect[0] + inset, rect[1] + inset, rect[2] - inset, rect[3] - inset), object_font, color)
        elif kind == "shape":
            self._draw_shape(draw, item, rect, state.highlighted)
        elif kind == "arrow":
            self._draw_arrow(draw, rect, str(item.get("direction", "right")), self.accent if state.highlighted else color)
        elif kind == "axes":
            self._draw_axes(draw, rect)
        elif kind == "function_plot":
            self._draw_function_plot(draw, item, rect, local_time)
        elif kind in {"bar_chart", "line_chart"}:
            self._draw_chart(draw, item, rect, kind)
        elif kind == "table":
            self._draw_table(draw, item, rect, fonts["small"])
        elif kind == "image":
            asset_path = item.get("asset_path")
            if asset_path and Path(str(asset_path)).is_file():
                try:
                    with Image.open(str(asset_path)) as source:
                        fitted = ImageOps.fit(source.convert("RGBA"), (rect[2] - rect[0], rect[3] - rect[1]), method=Image.Resampling.LANCZOS)
                    layer.alpha_composite(fitted, (rect[0], rect[1]))
                    draw.rounded_rectangle(rect, radius=12, outline=self.accent if state.highlighted else self.line, width=3)
                except Exception:
                    self._draw_image_placeholder(draw, content, rect, fonts["small"], "素材读取失败")
            else:
                self._draw_image_placeholder(draw, content, rect, fonts["small"], "图片素材")
        elif kind == "video":
            asset_path = item.get("asset_path")
            media_time = float(item.get("media_start", 0)) + local_time * float(item.get("playback_rate", 1))
            try:
                frame = self.video_reader.frame_at(str(asset_path), media_time, bool(item.get("loop", False))) if asset_path else None
                if frame:
                    fitted = ImageOps.fit(frame, (rect[2] - rect[0], rect[3] - rect[1]), method=Image.Resampling.LANCZOS)
                    layer.alpha_composite(fitted, (rect[0], rect[1]))
                    draw.rounded_rectangle(rect, radius=12, outline=self.accent if state.highlighted else self.line, width=3)
                else:
                    self._draw_image_placeholder(draw, content, rect, fonts["small"], "视频不可用")
            except Exception:
                self._draw_image_placeholder(draw, content, rect, fonts["small"], "视频读取失败")
        elif kind == "audio":
            pass
        if state.opacity < 1:
            alpha = layer.getchannel("A").point(lambda value: int(value * state.opacity))
            layer.putalpha(alpha)
        image.paste(layer.convert("RGB"), (0, 0), layer)

    def _draw_image_placeholder(self, draw: ImageDraw.ImageDraw, content: str, rect: tuple[int, int, int, int], font: ImageFont.ImageFont, label: str) -> None:
        draw.rounded_rectangle(rect, radius=12, fill=self.panel, outline=self.line, width=2)
        self._draw_centered_text(draw, f"{label}\n{content}", rect, font, self.muted)

    def _draw_centered_text(self, draw: ImageDraw.ImageDraw, content: str, rect: tuple[int, int, int, int], font: ImageFont.ImageFont, fill: str) -> None:
        left, top, right, bottom = rect
        approx_chars = max(8, int((right - left) / max(getattr(font, "size", 20) * .9, 1)))
        lines: list[str] = []
        for paragraph in content.splitlines() or [""]:
            lines.extend(textwrap.wrap(paragraph, width=approx_chars, break_long_words=True) or [""])
        text = "\n".join(lines[:6])
        box = draw.multiline_textbbox((0, 0), text, font=font, spacing=8, align="center")
        x = left + (right - left - (box[2] - box[0])) / 2
        y = top + (bottom - top - (box[3] - box[1])) / 2
        draw.multiline_text((x, y), text, font=font, fill=fill, spacing=8, align="center")

    def _draw_shape(self, draw: ImageDraw.ImageDraw, item: dict[str, Any], rect: tuple[int, int, int, int], highlighted: bool) -> None:
        shape = str(item.get("shape", "rounded_rectangle"))
        fill = str(item.get("fill", self.panel))
        outline = self.accent if highlighted else str(item.get("color", self.mint))
        if shape in {"circle", "ellipse"}:
            draw.ellipse(rect, fill=fill, outline=outline, width=4)
        elif shape == "triangle":
            left, top, right, bottom = rect
            draw.polygon(((left + right) / 2, top, right, bottom, left, bottom), fill=fill, outline=outline)
        else:
            draw.rounded_rectangle(rect, radius=18, fill=fill, outline=outline, width=4)

    @staticmethod
    def _draw_arrow(draw: ImageDraw.ImageDraw, rect: tuple[int, int, int, int], direction: str, color: str) -> None:
        left, top, right, bottom = rect
        if direction in {"up", "down"}:
            x = (left + right) / 2
            start, end = ((x, bottom), (x, top)) if direction == "up" else ((x, top), (x, bottom))
        else:
            y = (top + bottom) / 2
            start, end = ((right, y), (left, y)) if direction == "left" else ((left, y), (right, y))
        draw.line((start, end), fill=color, width=5)
        angle = math.atan2(end[1] - start[1], end[0] - start[0])
        size = 18
        points = [end]
        for offset in (2.55, -2.55):
            points.append((end[0] + size * math.cos(angle + offset), end[1] + size * math.sin(angle + offset)))
        draw.polygon(points, fill=color)

    def _draw_axes(self, draw: ImageDraw.ImageDraw, rect: tuple[int, int, int, int]) -> None:
        left, top, right, bottom = rect
        mid_y = (top + bottom) / 2
        draw.line((left, mid_y, right, mid_y), fill=self.line, width=2)
        draw.line((left, top, left, bottom), fill=self.line, width=2)
        for index in range(1, 8):
            x = left + (right - left) * index / 8
            draw.line((x, top, x, bottom), fill="#19352c", width=1)

    @staticmethod
    def _plot_parameters(item: dict[str, Any], local_time: float) -> dict[str, float]:
        values = {key: float(item.get(key, default)) for key, default in
                  (("frequency", 1), ("amplitude", 1), ("phase", 0), ("terms", 1))}
        # Sparse keyframes inherit the preceding value for each parameter.
        for key in values:
            previous_at, previous_value = 0.0, values[key]
            for frame in item.get("keyframes", []):
                if key not in frame:
                    continue
                at, value = float(frame["at"]), float(frame[key])
                if local_time < at:
                    fraction = max(0.0, min(1.0, (local_time - previous_at) / max(at - previous_at, .001)))
                    values[key] = previous_value + (value - previous_value) * fraction
                    break
                previous_at, previous_value = at, value
                values[key] = value
        return values

    @staticmethod
    def _plot_value(function: str, x: float, parameters: dict[str, float]) -> float:
        angle = parameters["frequency"] * x + parameters["phase"]
        if function == "fourier":
            terms = parameters["terms"]
            value = sum(max(0.0, min(1.0, terms - index)) * math.sin((2 * index + 1) * angle) / (2 * index + 1)
                        for index in range(math.ceil(terms))) * 4 / math.pi
        elif function == "square":
            value = 1.0 if math.sin(angle) >= 0 else -1.0
        elif function == "cos":
            value = math.cos(angle)
        elif function == "linear":
            value = (angle - math.pi) / math.pi
        else:
            value = math.sin(angle)
        return parameters["amplitude"] * value

    def _draw_function_plot(self, draw: ImageDraw.ImageDraw, item: dict[str, Any], rect: tuple[int, int, int, int], local_time: float = 0) -> None:
        if item.get("show_axes", True):
            self._draw_axes(draw, rect)
        function_name = str(item.get("function", "sin"))
        parameters = self._plot_parameters(item, local_time)
        left, top, right, bottom = rect
        middle = (top + bottom) / 2
        scale = (bottom - top) * .36
        points = []
        reveal = item.get("reveal")
        progress = max(0.0, min(1.0, (local_time - reveal["at"]) / reveal["duration"])) if reveal else 1.0
        samples = max(240, min(1200, right - left))
        for index in range(int((samples - 1) * progress) + 1):
            fraction = index / (samples - 1)
            value = self._plot_value(function_name, 2 * math.pi * fraction, parameters)
            points.append((left + (right - left) * fraction, middle - max(-1.3, min(1.3, value)) * scale))
        color = str(item.get("color", self.accent))
        if len(points) >= 2:
            draw.line(points, fill=color, width=4, joint="curve")
            if reveal and 0 < progress < 1:
                x, y = points[-1]
                draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=color)

    def _draw_chart(self, draw: ImageDraw.ImageDraw, item: dict[str, Any], rect: tuple[int, int, int, int], kind: str) -> None:
        values = [float(value) for value in item.get("values", [2, 5, 3, 7])][:12]
        if not values:
            return
        left, top, right, bottom = rect
        maximum = max(max(values), 1)
        if kind == "bar_chart":
            gap = max(4, int((right - left) * .02))
            bar_width = max(4, int((right - left - gap * (len(values) + 1)) / len(values)))
            for index, value in enumerate(values):
                x = left + gap + index * (bar_width + gap)
                y = bottom - (bottom - top) * value / maximum
                draw.rounded_rectangle((x, y, x + bar_width, bottom), radius=4, fill=self.accent)
        else:
            points = [(left + (right - left) * index / max(len(values) - 1, 1), bottom - (bottom - top) * value / maximum) for index, value in enumerate(values)]
            draw.line(points, fill=self.mint, width=4, joint="curve")
            for point in points:
                draw.ellipse((point[0] - 5, point[1] - 5, point[0] + 5, point[1] + 5), fill=self.accent)

    def _draw_table(self, draw: ImageDraw.ImageDraw, item: dict[str, Any], rect: tuple[int, int, int, int], font: ImageFont.ImageFont) -> None:
        rows = item.get("rows", [["项目", "数值"], ["A", "1"], ["B", "2"]])[:8]
        if not rows:
            return
        columns = max(len(row) for row in rows)
        left, top, right, bottom = rect
        row_height = (bottom - top) / len(rows)
        column_width = (right - left) / max(columns, 1)
        for row_index, row in enumerate(rows):
            for column_index in range(columns):
                cell = (left + column_index * column_width, top + row_index * row_height, left + (column_index + 1) * column_width, top + (row_index + 1) * row_height)
                draw.rectangle(cell, fill=self.panel if row_index else "#24483c", outline=self.line, width=1)
                text = str(row[column_index]) if column_index < len(row) else ""
                draw.text((cell[0] + 8, cell[1] + 6), text, font=font, fill=self.ink)

    def _draw_narration(self, draw: ImageDraw.ImageDraw, narration: str, width: int, height: int, fonts: dict[str, ImageFont.ImageFont]) -> None:
        left, right = int(width * .16), int(width * .84)
        top, bottom = int(height * .81), int(height * .91)
        draw.rounded_rectangle((left, top, right, bottom), radius=12, fill="#162d26", outline=self.line, width=1)
        self._draw_centered_text(draw, narration, (left + 18, top + 8, right - 18, bottom - 8), fonts["small"], self.ink)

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
        sizes = {"title": int(width * .038), "body": int(width * .023), "small": int(width * .016), "meta": int(width * .011)}
        return {name: ImageFont.truetype(path, size) if path else ImageFont.load_default() for name, size in sizes.items()}

    @staticmethod
    def _asset_font(path: object, size: int) -> ImageFont.FreeTypeFont | None:
        if not path or not Path(str(path)).is_file():
            return None
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            return None

    @staticmethod
    def _background(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
        gap = max(36, width // 28)
        for x in range(0, width, gap):
            draw.line((x, 0, x, height), fill="#132a23", width=1)
        for y in range(0, height, gap):
            draw.line((0, y, width, y), fill="#132a23", width=1)
        draw.ellipse((width - 270, -150, width + 80, 200), outline="#23483d", width=2)
