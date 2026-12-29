"""Private saved papercut PNGs, scoped to the authenticated account."""
import threading
import uuid
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from backend import config

MAX_SAVED = 20
MAX_BYTES = 5 * 1024 * 1024
lock = threading.Lock()


def _folder(user_id):
    return Path(config.DB_PATH).parent / "papercut_drafts" / str(int(user_id))


def _path(user_id, draft_id):
    try:
        if str(uuid.UUID(draft_id)) != draft_id:
            return None
    except (ValueError, TypeError, AttributeError):
        return None
    return _folder(user_id) / (draft_id + ".png")


def save(user_id, raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("成品文件过大")
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.format != "PNG" or image.size != (1024, 1024):
                raise ValueError("仅支持剪纸工坊生成的1024像素 PNG 成品")
            image.load()
            buffer = BytesIO()
            image.convert("RGBA").save(buffer, format="PNG")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取剪纸成品") from exc
    with lock:
        folder = _folder(user_id)
        folder.mkdir(parents=True, exist_ok=True)
        if len(list(folder.glob("*.png"))) >= MAX_SAVED:
            raise ValueError("已达到20件私有剪纸作品上限，请先删除不需要的作品")
        draft_id = str(uuid.uuid4())
        path = _path(user_id, draft_id)
        output = path.open("xb")
        try:
            with output:
                output.write(buffer.getvalue())
        except OSError:
            if path.exists():
                path.unlink()
            raise
        return draft_id


def list_saved(user_id):
    folder = _folder(user_id)
    items = []
    with lock:
        for path in folder.glob("*.png"):
            if _path(user_id, path.stem) != path:
                continue
            items.append({"id": path.stem, "created_at": path.stat().st_mtime,
                          "url": "/api/papercut/drafts/" + path.stem})
    return sorted(items, key=lambda item: item["created_at"], reverse=True)


def read(user_id, draft_id):
    path = _path(user_id, draft_id)
    with lock:
        if path is not None and path.is_file():
            return path.read_bytes()
    return None


def delete(user_id, draft_id):
    path = _path(user_id, draft_id)
    with lock:
        if path is None or not path.is_file():
            return False
        path.unlink()
    return True
