from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile
from PIL import Image
from fontTools.ttLib import TTFont

from app.domain import Asset
from app.repository import Repository
from app.services import WorkflowError, now_iso
from app.storage import LocalObjectStorage, ObjectStorage


ALLOWED_EXTENSIONS = {
    "image": {".png", ".jpg", ".jpeg", ".webp"},
    "video": {".mp4", ".mov", ".webm"},
    "audio": {".mp3", ".wav", ".m4a", ".ogg"},
    "font": {".ttf", ".otf", ".woff", ".woff2"},
}
LICENSE_TYPES = {"owned", "licensed", "public_domain", "cc0", "cc_by", "unknown"}


class AssetService:
    def __init__(self, repository: Repository, storage_root: Path | ObjectStorage):
        self.repository = repository
        self.storage: ObjectStorage = (
            LocalObjectStorage(storage_root) if isinstance(storage_root, Path) else storage_root
        )
        if isinstance(self.storage, LocalObjectStorage):
            self.upload_root = self.storage.root / ".uploads"
        else:
            self.upload_root = Path(os.environ.get("CVS_UPLOAD_TMP_DIR", "/tmp/code-video-studio-uploads"))
        self.upload_root.mkdir(parents=True, exist_ok=True)
        self.max_bytes = int(os.environ.get("CVS_MAX_ASSET_BYTES", str(100 * 1024 * 1024)))

    async def upload(
        self,
        project_id: str,
        upload: UploadFile,
        license_type: str,
        source_url: str | None,
        attribution: str | None,
        actor: str,
    ) -> Asset:
        if not self.repository.get_project(project_id):
            raise WorkflowError("项目不存在")
        filename = Path(upload.filename or "asset").name
        extension = Path(filename).suffix.lower()
        category = self._category(upload.content_type or "", extension)
        if not category:
            raise WorkflowError("不支持的素材类型或文件扩展名")
        if license_type not in LICENSE_TYPES:
            raise WorkflowError("不支持的素材授权类型")
        if license_type in {"licensed", "cc_by"} and not attribution:
            raise WorkflowError("该授权类型必须填写署名信息")

        asset_id = str(uuid4())
        project_dir = self.upload_root / project_id
        project_dir.mkdir(parents=True, exist_ok=True)
        stored_name = f"{asset_id}{extension}"
        temp_path = project_dir / f".{asset_id}.upload"
        storage_uri: str | None = None
        digest = hashlib.sha256()
        size = 0
        try:
            with temp_path.open("wb") as target:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise WorkflowError(f"素材超过大小上限：{self.max_bytes // (1024 * 1024)} MB")
                    digest.update(chunk)
                    target.write(chunk)
            if size == 0:
                raise WorkflowError("不能上传空文件")
            if category == "image":
                try:
                    with Image.open(temp_path) as image:
                        image.verify()
                except Exception as exc:
                    raise WorkflowError("图片内容损坏或格式与扩展名不匹配") from exc
            elif category in {"video", "audio"}:
                self._verify_av_media(temp_path, category)
            elif category == "font":
                self._verify_font(temp_path)
            storage_uri = self.storage.put_file(
                temp_path, f"{project_id}/{stored_name}", upload.content_type,
            )
            asset = Asset(
                id=asset_id,
                project_id=project_id,
                filename=filename,
                storage_path=storage_uri,
                url=f"/assets/{project_id}/{asset_id}/{filename}",
                media_type=upload.content_type or f"{category}/unknown",
                size_bytes=size,
                checksum="sha256:" + digest.hexdigest(),
                license_type=license_type,
                source_url=source_url or None,
                attribution=attribution or None,
                created_by=actor,
                created_at=now_iso(),
            )
            self.repository.create_asset(asset)
            self.repository.audit(project_id, "asset.uploaded", {
                "asset_id": asset.id,
                "filename": asset.filename,
                "media_type": asset.media_type,
                "size_bytes": asset.size_bytes,
                "checksum": asset.checksum,
                "license_type": asset.license_type,
            }, now_iso())
            return asset
        except Exception:
            temp_path.unlink(missing_ok=True)
            if storage_uri and not self.repository.get_asset(project_id, asset_id):
                self.storage.delete_uri(storage_uri)
            raise
        finally:
            temp_path.unlink(missing_ok=True)
            await upload.close()

    @staticmethod
    def _category(media_type: str, extension: str) -> str | None:
        category = media_type.split("/", 1)[0].lower()
        if category in ALLOWED_EXTENSIONS and extension in ALLOWED_EXTENSIONS[category]:
            return category
        if media_type in {"font/ttf", "font/otf", "application/font-woff", "application/font-sfnt"} and extension in ALLOWED_EXTENSIONS["font"]:
            return "font"
        return None

    @staticmethod
    def _verify_av_media(path: Path, category: str) -> None:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise WorkflowError("服务器缺少 FFprobe，无法安全校验音视频素材")
        result = subprocess.run(
            [
                ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        try:
            payload = json.loads(result.stdout)
            duration = float(payload.get("format", {}).get("duration", 0))
            stream_types = {item.get("codec_type") for item in payload.get("streams", [])}
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise WorkflowError("音视频素材元数据损坏") from exc
        required_stream = "video" if category == "video" else "audio"
        if result.returncode != 0 or duration <= 0 or required_stream not in stream_types:
            raise WorkflowError(f"文件不是有效的{category}素材或缺少 {required_stream} 流")

    @staticmethod
    def _verify_font(path: Path) -> None:
        try:
            font = TTFont(str(path), lazy=True)
            font.close()
        except Exception as exc:
            raise WorkflowError("字体文件损坏或格式不受支持") from exc
