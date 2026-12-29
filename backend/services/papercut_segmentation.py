"""Bounded foreground segmentation for photographs with cluttered backgrounds."""
import cv2
import numpy as np
from PIL import Image

from prototype.papercut import imaging
from prototype.papercut.errors import ImageUnusable


def _subject_background_contrast(array, foreground):
    """S18.5：估算主体与外围背景的平均色差，过低时用于输出可靠性提示。"""
    h, w = foreground.shape[:2]
    band = max(2, min(h, w) // 25)
    border = np.zeros((h, w), dtype=bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True
    background = border & (foreground == 0)
    if not background.any():
        background = foreground == 0
    subject = foreground != 0
    if not subject.any() or not background.any():
        return None
    fg_mean = array[subject].astype(np.float32).mean(axis=0)
    bg_mean = array[background].astype(np.float32).mean(axis=0)
    return round(float(np.linalg.norm(fg_mean - bg_mean)), 2)


def _low_contrast_note(contrast):
    if contrast is None or contrast >= 65.0:
        return None
    return ("主体与背景颜色较接近（平均色差约 %d），自动分割结果可能不稳定；"
            "请先核对主体轮廓与预览，必要时拖动框选主体或更换背景对比更明显的图片。"
            % int(round(contrast)))


def _interior_patterns(array, foreground):
    """Find clearly contrasting bright islands enclosed by the foreground."""
    gray = cv2.cvtColor(array, cv2.COLOR_RGB2GRAY)
    values = gray[foreground != 0]
    if not len(values) or float(np.percentile(values, 90) - np.percentile(values, 20)) < 75:
        return foreground, 0
    cutoff, _ = cv2.threshold(values.reshape(-1, 1), 0, 255,
                              cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    cutoff = min(240, max(145, cutoff + 20))
    interior = cv2.erode(foreground, np.ones((7, 7), dtype=np.uint8))
    candidates = ((gray >= cutoff) & (interior != 0)).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidates, connectivity=8)
    total = int(foreground.sum())
    output = foreground.copy()
    retained = 0
    for label in range(1, count):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if max(20, total * .001) <= area <= total * .12:
            output[labels == label] = 0
            retained += 1
    return output, retained


def grabcut_subject(normalized, crop=None, threshold_offset=0, manual_seed=None):
    source = normalized["image"]
    if normalized["has_alpha"] and source.convert("RGBA").getchannel("A").getextrema()[0] < 240:
        return imaging.extract_subject(normalized, crop=crop, threshold_offset=threshold_offset,
                                       manual_seed=manual_seed)
    image = source.convert("RGB")
    original_w, original_h = image.size
    image.thumbnail((800, 800), Image.Resampling.LANCZOS)
    w, h = image.size
    array = np.asarray(image)
    if crop:
        left, top, right, bottom = crop
        left, right = left * w / original_w, right * w / original_w
        top, bottom = top * h / original_h, bottom * h / original_h
    else:
        margin_x, margin_y = max(2, w * 0.04), max(2, h * 0.04)
        left, top, right, bottom = margin_x, margin_y, w - margin_x, h - margin_y
    x, y = max(1, int(left)), max(1, int(top))
    x2, y2 = min(w - 1, int(right)), min(h - 1, int(bottom))
    if x2 - x < 12 or y2 - y < 12:
        raise ImageUnusable("主体选区过小，请扩大选区", reason="crop_error")
    mask = np.zeros((h, w), dtype=np.uint8)
    foreground_model = np.zeros((1, 65), dtype=np.float64)
    background_model = np.zeros((1, 65), dtype=np.float64)
    try:
        cv2.grabCut(array, mask, (x, y, x2 - x, y2 - y), background_model,
                    foreground_model, 5, cv2.GC_INIT_WITH_RECT)
    except cv2.error:
        raise ImageUnusable("复杂背景分割失败，请缩小选区或更换清晰图片",
                            reason="segmentation_failed") from None
    foreground = ((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)).astype(np.uint8)
    if abs(threshold_offset) >= 10:
        radius = max(1, round(min(w, h) * abs(threshold_offset) / 8000))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
        foreground = (cv2.erode(foreground, kernel) if threshold_offset > 0
                      else cv2.dilate(foreground, kernel))
    ratio = float(foreground.mean())
    if ratio < 0.008 or ratio > 0.85:
        raise ImageUnusable("无法可靠分离主体，请重新选择主体范围",
                            reason="segmentation_failed")
    foreground, pattern_count = _interior_patterns(array, foreground)
    contrast = _subject_background_contrast(array, foreground)
    contrast_note = _low_contrast_note(contrast)
    # The same downstream geometry checks are used for the visible mask.
    segmented = image.convert("RGBA")
    segmented.putalpha(Image.fromarray(foreground * 255))
    extracted = imaging.extract_subject({**normalized, "image": segmented, "has_alpha": True},
                                        threshold_offset=threshold_offset, manual_seed=manual_seed)
    extracted["quality"]["extraction"] = "grabcut_foreground"
    extracted["quality"]["segmentation_foreground_ratio"] = round(ratio, 4)
    extracted["quality"]["interior_pattern_candidates"] = pattern_count
    if contrast is not None:
        extracted["quality"]["subject_background_contrast"] = contrast
    extracted["warnings"] = [
        "已使用复杂背景分割，请先核对主体轮廓是否完整。",
        *([contrast_note] if contrast_note else []),
        *[warning for warning in extracted["warnings"] if "透明背景 PNG" not in warning]
    ]
    return extracted
