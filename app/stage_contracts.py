from __future__ import annotations

from typing import Any

from app.domain import Stage
from app.dsl import validate_animation_spec


PROMPT_VERSION = "stage-json-v2-visual"


REQUIRED_FIELDS: dict[Stage, tuple[str, ...]] = {
    Stage.REQUIREMENTS: ("goal", "audience", "duration_seconds", "visual_style", "output"),
    Stage.OUTLINE: ("learning_objective", "sections"),
    Stage.STORYBOARD: ("scenes",),
    Stage.PRODUCTION_PLAN: ("renderer", "components", "render_profiles", "execution"),
    Stage.ANIMATION_SPEC: ("schema_version", "theme", "scenes"),
    Stage.FINAL_REVIEW: ("project", "goal", "duration_seconds", "scene_count", "output", "animation_spec_hash", "validation"),
}


def validate_stage_content(stage: Stage, content: dict[str, Any]) -> list[str]:
    if not isinstance(content, dict):
        return ["产物必须是 JSON 对象"]
    errors = [f"缺少必填字段：{field}" for field in REQUIRED_FIELDS[stage] if field not in content]
    if errors:
        return errors
    if stage == Stage.REQUIREMENTS:
        if not str(content.get("goal", "")).strip():
            errors.append("goal 不能为空")
        if not isinstance(content.get("duration_seconds"), (int, float)) or content["duration_seconds"] <= 0:
            errors.append("duration_seconds 必须为正数")
        if not isinstance(content.get("output"), dict):
            errors.append("output 必须是对象")
    elif stage == Stage.OUTLINE:
        sections = content.get("sections")
        if not isinstance(sections, list) or not sections:
            errors.append("sections 至少需要一项")
        elif any(not isinstance(item, dict) or not item.get("title") for item in sections):
            errors.append("每个大纲章节必须包含 title")
    elif stage == Stage.STORYBOARD:
        scenes = content.get("scenes")
        if not isinstance(scenes, list) or not scenes:
            errors.append("scenes 至少需要一幕")
        else:
            for index, scene in enumerate(scenes):
                if not isinstance(scene, dict):
                    errors.append(f"scenes[{index}] 必须是对象")
                    continue
                for field in ("id", "duration", "purpose", "visual", "narration"):
                    if field not in scene:
                        errors.append(f"scenes[{index}] 缺少 {field}")
                if not isinstance(scene.get("duration"), (int, float)) or scene.get("duration", 0) <= 0:
                    errors.append(f"scenes[{index}].duration 必须为正数")
    elif stage == Stage.PRODUCTION_PLAN:
        if not isinstance(content.get("components"), list):
            errors.append("components 必须是数组")
        if not isinstance(content.get("execution"), dict):
            errors.append("execution 必须是对象")
    elif stage == Stage.ANIMATION_SPEC:
        report = validate_animation_spec(content)
        errors.extend(issue.message for issue in report.issues if issue.level == "error")
    elif stage == Stage.FINAL_REVIEW:
        validation = content.get("validation")
        if not isinstance(validation, dict) or validation.get("valid") is not True:
            errors.append("最终验收引用的动画规格必须通过校验")
    return errors
