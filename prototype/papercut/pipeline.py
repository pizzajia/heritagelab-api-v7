"""S18.1 端到端隔离流程：输入校验 → 主体提取 → 统一母版 → 步骤与教程。"""
import json

from . import design, imaging, tutorial
from .errors import PapercutError


def analyze_and_design(raw, filename="reference.png", content_type="image/png",
                       difficulty="beginner", method="auto", crop=None,
                       threshold_offset=0, manual_seed=None, subject_extractor=None, include_tutorial=True):
    """执行一次完整的本地模式剪纸设计与教程生成。

    返回：
    {
      "master": 可 JSON 序列化的统一母版（含 validation、cut_operations、steps）,
      "internal": 栅格状态、模拟结果等内部数据（供渲染与测试使用）,
      "source_image": 归一化后的 PIL 图片（原始参考图，仅内存使用）,
      "extracted": 主体提取结果摘要与原始掩膜（供分析预览）,
    }
    """
    normalized = imaging.load_and_normalize(raw, filename, content_type)
    extractor = subject_extractor or imaging.extract_subject
    extracted = extractor(normalized, crop=crop,
                                        threshold_offset=threshold_offset,
                                        manual_seed=manual_seed)
    # 统一把源文件哈希与格式信息带入质量信息，便于母版与输入文件建立关联
    extracted["quality"]["sha256"] = normalized["sha256"]
    extracted["quality"]["format"] = normalized["format"]
    extracted["quality"]["mime_type"] = normalized["mime_type"]
    extracted["quality"]["normalized_size"] = normalized["size"]

    built = design.build_design(extracted, difficulty=difficulty, method=method)
    master = built["master"]
    internal = built["internal"]
    # 网站只生成预览与成品，离线原型仍可单独生成教程。
    steps = tutorial.build_steps(master, internal) if include_tutorial else []
    final_digest = design.mask_digest(internal["final_grid_mask"])
    # 为最终步骤补充最终状态摘要（真实反映交付成品状态）
    if steps:
        internal["final_step_after_sha256"] = final_digest
        final_step = steps[-1]
        if final_step["visual"]["kind"] == "final":
            final_step["state"] = {
                "before_sha256": None,
                "after_sha256": internal["final_step_after_sha256"],
                "after_pixels": imaging.mask_count(internal["final_grid_mask"]),
                "removed_pixels": None,
            }
    master["final_artwork_sha256"] = final_digest
    master["state_hashes"] = {
        "extracted_mask": design.mask_digest(internal["raw_grid_mask"]),
        "final_mask": design.mask_digest(internal["final_grid_mask"]),
    }
    # 校验母版可被 JSON 序列化（不允许隐藏的不可序列化对象）
    json.dumps(master, ensure_ascii=False)
    return {
        "master": master,
        "internal": internal,
        "source_image": normalized["image"],
        "extracted": {
            "quality": extracted["quality"],
            "warnings": extracted["warnings"],
            "mask": extracted["mask"],
        },
        "normalized": {
            "sha256": normalized["sha256"],
            "width": normalized["width"],
            "height": normalized["height"],
            "format": normalized["format"],
        },
    }


def generate_evidence_bundle(output_dir):
    """生成 S18.1 隔离验证证据目录（原图、提取、线稿、母版、步骤、成品、失败案例）。"""
    from .evidence import generate_evidence_bundle as _generate
    return _generate(output_dir)
