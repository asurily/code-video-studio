from __future__ import annotations

from typing import Any
import math

from app.domain import ValidationIssue, ValidationReport


ALLOWED_OBJECTS = {
    "text", "math_formula", "shape", "arrow", "image", "axes",
    "function_plot", "bar_chart", "line_chart", "table", "callout", "video", "audio",
}
ALLOWED_ACTIONS = {
    "create", "write", "fade_in", "fade_out", "move", "scale",
    "rotate", "transform", "highlight", "indicate", "camera_move", "wait",
}


def _number(value: Any, low: float, high: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and low <= value <= high


def _drawing_errors(item: dict[str, Any], duration: float) -> list[str]:
    errors = []
    if "box" in item:
        box = item["box"]
        if (not isinstance(box, list) or len(box) != 4 or not all(_number(v, 0, 1) for v in box)
                or box[2] <= 0 or box[3] <= 0 or box[0] + box[2] > 1.00001 or box[1] + box[3] > 1.00001):
            errors.append("box 必须是画布内的归一化 [x,y,width,height]")
    if item.get("type") != "function_plot":
        return errors
    if item.get("function", "sin") not in {"sin", "cos", "linear", "square", "fourier"}:
        errors.append("曲线 function 仅支持 sin/cos/linear/square/fourier，不能使用公式字符串")
    bounds = {"amplitude": (-4, 4), "frequency": (0, 50), "phase": (-1000, 1000), "terms": (1, 50)}
    for key, (low, high) in bounds.items():
        if key in item and not _number(item[key], low, high):
            errors.append(f"曲线 {key} 必须为 {low} 到 {high} 的有限数值")
    frames = item.get("keyframes", [])
    if not isinstance(frames, list) or len(frames) > 100:
        errors.append("曲线 keyframes 必须是至多100项的数组")
    else:
        previous = -1.0
        for frame in frames:
            if not isinstance(frame, dict) or not _number(frame.get("at"), 0, duration) or frame["at"] <= previous:
                errors.append("曲线关键帧 at 必须在场景内且严格递增")
                break
            previous = frame["at"]
            if not set(frame).issubset({"at", *bounds}):
                errors.append("曲线关键帧只支持 amplitude/frequency/phase/terms")
            for key, (low, high) in bounds.items():
                if key in frame and not _number(frame[key], low, high):
                    errors.append(f"曲线关键帧 {key} 必须为 {low} 到 {high} 的有限数值")
    if "reveal" in item:
        reveal = item["reveal"]
        if (not isinstance(reveal, dict) or not _number(reveal.get("at"), 0, duration)
                or not _number(reveal.get("duration"), .001, duration)
                or reveal["at"] + reveal["duration"] > duration):
            errors.append("曲线 reveal 的起点和正时长必须在场景时间内")
    return errors


def validate_animation_spec(spec: dict[str, Any]) -> ValidationReport:
    issues: list[ValidationIssue] = []
    scenes = spec.get("scenes", [])
    if not scenes:
        issues.append(ValidationIssue(level="error", code="no_scenes", message="动画至少需要一个场景"))

    total_duration = 0.0
    object_count = 0
    action_count = 0
    for scene_index, scene in enumerate(scenes):
        path = f"scenes[{scene_index}]"
        duration = float(scene.get("duration", 0))
        total_duration += duration
        if duration <= 0:
            issues.append(ValidationIssue(level="error", code="invalid_duration", message="场景时长必须大于 0", path=path))

        objects = scene.get("objects", [])
        object_count += len(objects)
        ids = [item.get("id") for item in objects]
        if len(ids) != len(set(ids)):
            issues.append(ValidationIssue(level="error", code="duplicate_object_id", message="场景内对象 ID 必须唯一", path=path))
        for object_index, item in enumerate(objects):
            for message in _drawing_errors(item, duration):
                issues.append(ValidationIssue(level="error", code="invalid_drawing", message=message,
                                              path=f"{path}.objects[{object_index}]"))
            if item.get("type") not in ALLOWED_OBJECTS:
                issues.append(ValidationIssue(
                    level="error", code="unsupported_object", message=f"不支持的对象类型：{item.get('type')}",
                    path=f"{path}.objects[{object_index}]",
                ))
            if item.get("type") in {"image", "video", "audio"} and not item.get("asset_id"):
                issues.append(ValidationIssue(
                    level="error",
                    code="missing_asset_reference",
                    message=f"{item.get('type')} 对象必须通过 asset_id 引用项目素材库",
                    path=f"{path}.objects[{object_index}]",
                ))
            if item.get("font_asset_id") and item.get("type") not in {"text", "math_formula", "callout"}:
                issues.append(ValidationIssue(
                    level="error", code="invalid_font_target",
                    message="font_asset_id 只能用于文字对象", path=f"{path}.objects[{object_index}]",
                ))
            if item.get("type") == "audio":
                start_at = float(item.get("start_at", 0))
                media_duration = float(item.get("media_duration", duration - start_at))
                if start_at < 0 or media_duration <= 0 or start_at + media_duration > duration + .001:
                    issues.append(ValidationIssue(
                        level="error", code="audio_timeline_overflow",
                        message="音频对象超出场景时间范围", path=f"{path}.objects[{object_index}]",
                    ))
                volume = float(item.get("volume", 1))
                if volume < 0 or volume > 4:
                    issues.append(ValidationIssue(
                        level="error", code="invalid_audio_volume",
                        message="音频音量必须在 0 到 4 之间", path=f"{path}.objects[{object_index}]",
                    ))

        for action_index, action in enumerate(scene.get("timeline", [])):
            action_count += 1
            action_path = f"{path}.timeline[{action_index}]"
            if action.get("action") not in ALLOWED_ACTIONS:
                issues.append(ValidationIssue(level="error", code="unsupported_action", message="动作不在白名单中", path=action_path))
            target = action.get("target")
            if target and target not in ids:
                issues.append(ValidationIssue(level="error", code="missing_target", message=f"目标对象不存在：{target}", path=action_path))
            at = float(action.get("at", 0))
            action_duration = float(action.get("duration", 0))
            if at < 0 or at + action_duration > duration + 0.001:
                issues.append(ValidationIssue(level="error", code="timeline_overflow", message="动作超出场景时间范围", path=action_path))

        if len(objects) > 8:
            issues.append(ValidationIssue(level="warning", code="dense_scene", message="单个场景对象较多，建议检查信息密度", path=path))

    errors = [issue for issue in issues if issue.level == "error"]
    return ValidationReport(
        valid=not errors,
        issues=issues,
        stats={
            "scene_count": len(scenes),
            "object_count": object_count,
            "action_count": action_count,
            "duration_seconds": total_duration,
        },
    )
