"""Local CPU inference using a pinned U²-Net light salient-object model."""
import hashlib
import threading
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image

from prototype.papercut import imaging
from prototype.papercut.errors import ImageUnusable
from backend.services.papercut_segmentation import (
    _interior_patterns, _low_contrast_note, _subject_background_contrast,
)

MODEL = Path(__file__).resolve().parents[1] / "assets" / "papercut" / "u2netp.onnx"
MODEL_SHA256 = "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8"
_lock = threading.Lock()
_session = None


def available():
    return MODEL.is_file()


def _get_session():
    global _session
    with _lock:
        if _session is None:
            if not available() or hashlib.sha256(MODEL.read_bytes()).hexdigest() != MODEL_SHA256:
                raise ImageUnusable("本地 AI 模型文件缺失或校验失败，请使用复杂背景分割",
                                    reason="local_model_unavailable")
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            _session = ort.InferenceSession(str(MODEL), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        return _session


def saliency_subject(normalized, crop=None, threshold_offset=0, manual_seed=None):
    original = normalized["image"]
    if normalized["has_alpha"] and original.convert("RGBA").getchannel("A").getextrema()[0] < 240:
        return imaging.extract_subject(normalized, crop=crop, threshold_offset=threshold_offset,
                                       manual_seed=manual_seed)
    image = original.convert("RGB")
    if crop:
        image = image.crop(tuple(map(int, crop)))
    if min(image.size) < imaging.MIN_UPLOAD_SIDE:
        raise ImageUnusable("主体选区过小，请扩大选区", reason="crop_error")
    image.thumbnail((800, 800), Image.Resampling.LANCZOS)
    rgb = np.asarray(image)
    if max(int(channel.max()) - int(channel.min()) for channel in rgb.transpose(2, 0, 1)) < 10:
        raise ImageUnusable("图片内容过于单一，无法可靠识别主体", reason="uniform_image")
    scaled = np.asarray(image.resize((320, 320), Image.Resampling.LANCZOS)).astype(np.float32)
    scaled /= max(1.0, float(scaled.max()))
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    tensor = ((scaled - mean) / std).transpose(2, 0, 1)[None]
    try:
        session = _get_session()
        predicted = session.run([session.get_outputs()[0].name],
                                {session.get_inputs()[0].name: tensor})[0][0, 0]
    except ImageUnusable:
        raise
    except Exception:
        raise ImageUnusable("本地 AI 处理失败，请尝试复杂背景分割",
                            reason="local_model_failed") from None
    if not np.isfinite(predicted).all() or float(predicted.max() - predicted.min()) < 0.12:
        raise ImageUnusable("本地 AI 无法可靠区分主体，请拖动框选主体后重试",
                            reason="segmentation_failed")
    cutoff = max(0.25, min(.8, .5 + threshold_offset / 160))
    normalized_map = (predicted - predicted.min()) / (predicted.max() - predicted.min())
    resized = Image.fromarray((normalized_map * 255).astype(np.uint8)).resize(
        image.size, Image.Resampling.BILINEAR)
    foreground = (np.asarray(resized) >= cutoff * 255).astype(np.uint8)
    if not .008 <= float(foreground.mean()) <= .88:
        raise ImageUnusable("本地 AI 未获得可靠的主体范围，请调整选区",
                            reason="segmentation_failed")
    foreground, patterns = _interior_patterns(rgb, foreground)
    contrast = _subject_background_contrast(rgb, foreground)
    contrast_note = _low_contrast_note(contrast)
    alpha_image = image.convert("RGBA")
    alpha_image.putalpha(Image.fromarray(foreground * 255))
    extracted = imaging.extract_subject({**normalized, "image": alpha_image, "has_alpha": True},
                                        threshold_offset=threshold_offset, manual_seed=manual_seed)
    extracted["quality"]["extraction"] = "u2netp_saliency"
    extracted["quality"]["interior_pattern_candidates"] = patterns
    if contrast is not None:
        extracted["quality"]["subject_background_contrast"] = contrast
    extracted["warnings"] = [
        "已使用本地 U²-Net AI 模型识别显著主体，请核对主体及核心纹样。",
        *([contrast_note] if contrast_note else []),
        *[warning for warning in extracted["warnings"] if "透明背景 PNG" not in warning]
    ]
    return extracted
