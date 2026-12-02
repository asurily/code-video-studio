import ast
import shutil
import subprocess
from pathlib import Path

import pytest

from app.manim_backend import ManimBackend
from app.compiler import AnimationCompiler
from app.renderer import CodeCanvasRenderer


def test_manim_backend_generates_parseable_scene_from_dsl():
    backend = ManimBackend()
    source = backend.generate_source("安全的项目标题", {
        "scenes": [{
            "scene_id": "intro",
            "duration": 4,
            "objects": [
                {"id": "title", "type": "text", "content": "梯度下降", "region": "top"},
                {"id": "formula", "type": "math_formula", "content": "x^2", "region": "center"},
                {"id": "plot", "type": "function_plot", "region": "bottom"},
            ],
            "timeline": [
                {"at": 0, "action": "write", "target": "title", "duration": 0.8},
                {"at": 1, "action": "create", "target": "formula", "duration": 0.8},
                {"at": 2, "action": "move", "target": "formula", "to_region": "right", "duration": 0.5},
                {"at": 3, "action": "indicate", "target": "plot", "duration": 0.5},
            ],
        }],
    })

    ast.parse(source)
    assert "class GeneratedScene(Scene)" in source
    assert "Text('梯度下降'" in source
    assert "MathTex('x^2'" in source
    assert ".animate.move_to(RIGHT * 4.2)" in source
    assert "axes.plot(lambda x:" in source


def test_manim_backend_escapes_untrusted_text_as_python_literal():
    source = ManimBackend().generate_source("title", {
        "scenes": [{
            "duration": 1,
            "objects": [{"id": "unsafe-id;", "type": "text", "content": "'); __import__('os')"}],
            "timeline": [],
        }],
    })

    ast.parse(source)
    assert "__import__" in source
    assert "Text(\"'); __import__('os')\"" in source


def test_manim_backend_compiles_video_and_project_font_objects():
    source = ManimBackend().generate_source("media", {
        "scenes": [{
            "duration": 1,
            "objects": [
                {"id": "clip", "type": "video", "asset_path": "/tmp/clip.mp4", "loop": True},
                {"id": "label", "type": "text", "content": "项目字体", "font_asset_path": "/tmp/font.ttf", "font_family": "Studio Sans"},
            ],
            "timeline": [],
        }],
    })

    ast.parse(source)
    assert "class VideoMobject(ImageMobject)" in source
    assert "VideoMobject('/tmp/clip.mp4', loop=True" in source
    assert "with register_font('/tmp/font.ttf')" in source
    assert "font='Studio Sans'" in source


def test_manim_backend_renders_dynamic_video_object(tmp_path: Path):
    backend = ManimBackend()
    ffmpeg = shutil.which("ffmpeg")
    if not backend.executable or not ffmpeg:
        pytest.skip("Manim and FFmpeg are required for integration render")
    clip = tmp_path / "clip.mp4"
    subprocess.run([
        ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
        "-i", "testsrc2=size=96x54:rate=6:duration=0.5", "-pix_fmt", "yuv420p", str(clip),
    ], check=True)
    output = backend.render("video", {
        "scenes": [{
            "duration": 0.5,
            "objects": [{"id": "clip", "type": "video", "asset_path": str(clip), "loop": True}],
            "timeline": [],
        }],
    }, tmp_path / "job", 320, 180, 6, lambda: False)

    assert output.is_file()
    assert output.stat().st_size > 1000


def test_manim_backend_renders_registered_project_font(tmp_path: Path):
    backend = ManimBackend()
    font_path = AnimationCompiler()._font_path()
    if not backend.executable or not font_path:
        pytest.skip("Manim and a system font are required for integration render")
    family = CodeCanvasRenderer._font_family(Path(font_path))
    if not family:
        pytest.skip("Font has no usable family metadata")
    output = backend.render("font", {
        "scenes": [{
            "duration": 0.2,
            "objects": [{
                "id": "label", "type": "text", "content": "Project Font",
                "font_asset_path": font_path, "font_family": family,
            }],
            "timeline": [],
        }],
    }, tmp_path / "font-job", 320, 180, 6, lambda: False)

    assert output.is_file()
    assert output.stat().st_size > 1000
