from __future__ import annotations

from typing import Any

from app.domain import ValidationIssue, ValidationReport


ALLOWED_OBJECTS = {
    "text", "math_formula", "shape", "arrow", "image", "axes",
    "function_plot", "bar_chart", "line_chart", "table", "callout",
}
ALLOWED_ACTIONS = {
    "create", "write", "fade_in", "fade_out", "move", "scale",
    "rotate", "transform", "highlight", "indicate", "camera_move", "wait",
}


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
            if item.get("type") not in ALLOWED_OBJECTS:
                issues.append(ValidationIssue(
                    level="error", code="unsupported_object", message=f"不支持的对象类型：{item.get('type')}",
                    path=f"{path}.objects[{object_index}]",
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
