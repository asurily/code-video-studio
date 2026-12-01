import ast

from app.manim_backend import ManimBackend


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
