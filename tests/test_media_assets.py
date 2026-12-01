import asyncio
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

import pytest
from PIL import ImageChops
from starlette.datastructures import Headers, UploadFile

from app.assets import AssetService
from app.compiler import AnimationCompiler
from app.domain import Asset, ProjectCreate
from app.dsl import validate_animation_spec
from app.renderer import CodeCanvasRenderer
from app.repository import Repository
from app.services import WorkflowError, WorkflowService


@pytest.fixture
def ffmpeg() -> str:
    executable = shutil.which("ffmpeg")
    if not executable:
        pytest.skip("FFmpeg is required for media integration tests")
    return executable


def test_video_asset_decodes_different_timeline_frames(tmp_path: Path, ffmpeg: str):
    video = tmp_path / "motion.mp4"
    result = subprocess.run([
        ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
        "-i", "testsrc2=size=160x90:rate=10:duration=1", "-pix_fmt", "yuv420p", str(video),
    ], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

    reader = AnimationCompiler().video_reader
    early = reader.frame_at(str(video), 0.05)
    late = reader.frame_at(str(video), 0.85)

    assert early is not None and late is not None
    assert ImageChops.difference(early.convert("RGB"), late.convert("RGB")).getbbox() is not None


def test_audio_asset_is_delayed_and_mixed_into_output(tmp_path: Path, ffmpeg: str):
    repository = Repository(tmp_path / "media.db")
    renderer = CodeCanvasRenderer(repository, tmp_path / "renders")
    video_only = tmp_path / "video-only.mp4"
    effect = tmp_path / "effect.wav"
    output = tmp_path / "final.mp4"
    subprocess.run([
        ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
        "-i", "color=c=#102720:s=320x180:r=12:d=1.5", "-an", "-pix_fmt", "yuv420p", str(video_only),
    ], check=True)
    subprocess.run([
        ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
        "-i", "sine=frequency=660:duration=0.4", str(effect),
    ], check=True)
    spec = {"scenes": [{
        "duration": 1.5, "narration": "", "objects": [{
            "id": "effect", "type": "audio", "asset_path": str(effect),
            "start_at": 0.5, "media_duration": 0.4, "volume": 0.7,
        }],
    }]}

    has_audio = renderer._finalize_media(
        ffmpeg, video_only, output, spec, tmp_path, "nonexistent-job",
    )
    probe = subprocess.run([
        ffmpeg.replace("ffmpeg", "ffprobe"), "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_type", "-of", "default=nw=1", str(output),
    ], capture_output=True, text=True)

    assert has_audio is True
    assert output.is_file() and output.stat().st_size > 0
    assert "codec_type=audio" in probe.stdout


def test_custom_font_asset_can_be_loaded():
    compiler = AnimationCompiler()
    font_path = compiler._font_path()
    if not font_path:
        pytest.skip("No system font is available")

    font = compiler._asset_font(font_path, 30)

    assert font is not None
    assert font.size == 30


def test_media_dsl_validates_audio_timeline_and_asset_reference():
    report = validate_animation_spec({"scenes": [{
        "scene_id": "media", "duration": 2, "objects": [{
            "id": "music", "type": "audio", "asset_id": "audio-id",
            "start_at": 1.8, "media_duration": 1,
        }], "timeline": [],
    }]})

    assert report.valid is False
    assert any(issue.code == "audio_timeline_overflow" for issue in report.issues)


def test_asset_media_type_mismatch_blocks_authorization(tmp_path: Path):
    repository = Repository(tmp_path / "types.db")
    service = WorkflowService(repository)
    project = service.create_project(ProjectCreate(
        title="类型检查", topic="媒体类型",
    ))
    asset = Asset(
        id="image-as-audio", project_id=project.id, filename="image.png",
        storage_path=str(tmp_path / "image.png"), url="/assets/image.png",
        media_type="image/png", size_bytes=1, checksum="sha256:test",
        license_type="owned", created_at="2026-01-01T00:00:00+00:00",
    )
    repository.create_asset(asset)

    with pytest.raises(WorkflowError, match="素材类型不匹配"):
        service._validate_asset_references(project.id, {
            "scenes": [{"objects": [{"id": "sound", "type": "audio", "asset_id": asset.id}]}],
        })


def test_corrupt_video_upload_is_rejected_before_storage(tmp_path: Path):
    repository = Repository(tmp_path / "upload.db")
    workflow = WorkflowService(repository)
    project = workflow.create_project(ProjectCreate(title="上传校验", topic="伪造视频"))
    upload = UploadFile(
        BytesIO(b"this is not an mp4"), filename="fake.mp4",
        headers=Headers({"content-type": "video/mp4"}),
    )

    with pytest.raises(WorkflowError, match="有效的video素材"):
        asyncio.run(AssetService(repository, tmp_path / "assets").upload(
            project.id, upload, "owned", None, None, "tester",
        ))

    assert repository.list_assets(project.id) == []
