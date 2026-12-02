import math
from copy import deepcopy

import pytest
from PIL import ImageChops

from app.compiler import AnimationCompiler
from app.domain import ApprovalMode, ProjectCreate, Stage
from app.dsl import validate_animation_spec
from app.model_provider import LocalFallbackProvider
from app.repository import Repository
from app.services import WorkflowService


def plot_spec():
    return {"schema_version": "0.1", "theme": "dark", "scenes": [{
        "scene_id": "waves", "duration": 10, "narration": "",
        "objects": [{"id": "sum", "type": "function_plot", "function": "fourier",
                     "box": [.1, .3, .8, .4], "terms": 1,
                     "keyframes": [{"at": 1, "terms": 1}, {"at": 8, "terms": 8}]}],
        "timeline": [],
    }]}


def test_fourier_curve_changes_after_entrance_without_text_or_progress_bar():
    compiler = AnimationCompiler()
    spec = plot_spec()
    first = compiler.render_frame("", spec, 2, 640, 360).crop((64, 108, 576, 252))
    last = compiler.render_frame("", spec, 8, 640, 360).crop((64, 108, 576, 252))
    assert ImageChops.difference(first, last).getbbox() is not None
    p = compiler._plot_parameters(spec["scenes"][0]["objects"][0], 8)
    # The midpoint of the high plateau approaches the unit square wave.
    assert abs(compiler._plot_value("fourier", math.pi / 2, p) - 1) < .05


@pytest.mark.parametrize("change", [
    {"function": "sin(x)"}, {"terms": float("nan")}, {"terms": 100000},
    {"box": [.9, 0, .5, .5]}, {"keyframes": [{"at": 11, "terms": 3}]},
    {"keyframes": [{"at": 0, "terms": -1}]}, {"reveal": {"at": 0, "duration": 0}},
])
def test_invalid_plot_parameters_are_rejected(change):
    spec = plot_spec()
    spec["scenes"][0]["objects"][0].update(change)
    assert not validate_animation_spec(spec).valid


def test_visual_compilation_receives_storyboard_and_repairs_text_only(tmp_path):
    service = WorkflowService(Repository(tmp_path / "studio.db"), LocalFallbackProvider())
    project = service.create_project(ProjectCreate(title="波形", topic="波形叠加", approval_mode=ApprovalMode.AUTO_PREP))
    for stage in (Stage.REQUIREMENTS, Stage.OUTLINE, Stage.STORYBOARD, Stage.PRODUCTION_PLAN):
        service.generate_stage(project.id, stage)

    class Provider:
        enabled = True
        calls = []

        def status(self):
            return {"provider": "test", "model": "test"}

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            if kwargs.get("feedback"):
                return plot_spec()
            spec = deepcopy(plot_spec())
            spec["scenes"][0]["objects"] = [{"id": "description", "type": "callout", "content": "绘制波形"}]
            return spec

    provider = Provider()
    service.provider = provider
    artifact = service.generate_stage(project.id, Stage.ANIMATION_SPEC)
    assert len(provider.calls) == 2
    assert "storyboard" in provider.calls[0]["project_context"]["upstream_artifacts"]
    assert "只有文字" in provider.calls[1]["feedback"]
    assert artifact.content["scenes"][0]["objects"][0]["type"] == "function_plot"
