"""S18.1 隔离验证证据生成器。

输出目录：默认由调用方传入（推荐 docs/S18.1_隔离验证证据）。
每个成功案例保留：
- 00_original：原始参考图片（完全等于输入字节）
- 01_extracted.png/svg：主体提取结果
- 02_lineart.svg：简化线稿
- 03_master_design.svg/png：保留/镂空/连接桥/折叠线结构图
- 04_master.json：统一母版与可制作性检查数据
- steps/step_XX_*.svg/png：基于同一母版连续生成的每一步示意图
- final.svg / final.png：最终剪纸成品（无教学标记）
失败案例保留输入图片与失败原因 JSON。
"""
import json
import re
from pathlib import Path

from . import fixtures, render
from .errors import PapercutError
from .pipeline import analyze_and_design


def _slug(title):
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "_", title).strip("_")
    return text[:30] or "step"


def _write_case(case, root, summary):
    case_dir = root / "cases" / case["id"]
    steps_dir = case_dir / "steps"
    inputs_dir = root / "inputs"
    steps_dir.mkdir(parents=True, exist_ok=True)
    inputs_dir.mkdir(parents=True, exist_ok=True)
    orig_name = case["filename"]
    (inputs_dir / orig_name).write_bytes(case["data"])
    (case_dir / ("00_original" + Path(orig_name).suffix)).write_bytes(case["data"])

    result = analyze_and_design(
        case["data"], filename=orig_name, content_type=case["mime"],
        difficulty=case["difficulty"], method=case["method"])
    master = result["master"]
    internal = result["internal"]
    context = {
        "master": master,
        "internal": internal,
        "source_image": result["source_image"],
    }
    (case_dir / "04_master.json").write_text(
        json.dumps(master, ensure_ascii=False, indent=2), encoding="utf-8")
    # 分析素材
    extracted = result["extracted"]
    (case_dir / "01_extracted.png").write_bytes(
        render.render_asset_png(extracted["mask"], "主体提取结果（本地图像处理）", "mask"))
    (case_dir / "01_extracted.svg").write_text(
        render.render_asset_svg(extracted["mask"], "主体提取结果（本地图像处理）", "mask"),
        encoding="utf-8")
    (case_dir / "02_lineart.svg").write_text(
        render.render_lineart_svg(master), encoding="utf-8")
    (case_dir / "03_master_design.svg").write_text(
        render.render_structure_svg(master), encoding="utf-8")
    structure_png = render._render_structure_png(master)
    from io import BytesIO
    buf = BytesIO()
    structure_png.save(buf, format="PNG", optimize=True)
    (case_dir / "03_master_design.png").write_bytes(buf.getvalue())
    # 步骤图
    step_files = []
    for step in master["steps"]:
        name = "step_%02d_%s" % (step["step_no"], _slug(step["title"]))
        svg = render.render_step_svg(master, step, context)
        png = render.render_step_png(master, step, context)
        (steps_dir / (name + ".svg")).write_text(svg, encoding="utf-8")
        (steps_dir / (name + ".png")).write_bytes(png)
        step_files.append("steps/" + name + ".svg")
    # 最终成品（无辅助标记）
    (case_dir / "final.svg").write_text(render.render_final_svg(master), encoding="utf-8")
    (case_dir / "final.png").write_bytes(render.render_final_png(master))
    (case_dir / "final_transparent.png").write_bytes(
        render.render_final_png(master, transparent=True))
    # 案例摘要
    info = {
        "id": case["id"],
        "category": case["category"],
        "filename": orig_name,
        "difficulty": master["difficulty"]["key"],
        "difficulty_label": master["difficulty"]["label"],
        "method": master["method"],
        "method_label": master["method_label"],
        "recommended_method": master["recommended_method"],
        "symmetry_score": master["symmetry_axis"]["score"],
        "subject_aspect_ratio": master["subject"]["aspect_ratio"],
        "outer_contour_count": len(master["outer_contours"]),
        "inner_cutout_count": len(master["inner_cutouts"]),
        "cut_operation_count": len(master["cut_operations"]),
        "step_count": len(master["steps"]),
        "bridges": len(master["bridges"]),
        "validation_passed": master["validation"]["passed"],
        "thin_links": master["validation"]["thin_links"],
        "cutouts": master["validation"]["cutouts"],
        "isolated_regions": master["validation"]["isolated_regions"],
        "fold_crease": master["validation"].get("fold_crease"),
        "final_matches_master": master["validation"]["final_state_matches_master"],
        "operations_monotonic": master["validation"]["operations_monotonic"],
        "needs_confirmation": master["validation"]["needs_user_confirmation"],
        "steps": [{
            "step_no": s["step_no"],
            "title": s["title"],
            "phase": s["phase"],
            "operation_ids": s["operation_ids"],
            "visual": s["visual"]["kind"],
            "file": step_files[i],
        } for i, s in enumerate(master["steps"])],
        "warnings": master["warnings"],
        "adjustments": master["adjustments"],
        "final_sha256": master.get("final_artwork_sha256"),
        "files": {
            "master_json": "04_master.json",
            "final_svg": "final.svg",
            "final_png": "final.png",
            "steps_dir": "steps/",
        },
    }
    (case_dir / "case_summary.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["cases"].append(info)
    return result


def generate_evidence_bundle(output_dir):
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    summary = {
        "stage": "S18.1",
        "mode": "isolated_algorithm_prototype",
        "formal_database_touched": False,
        "real_ai_called": False,
        "ai_vision_used": False,
        "dependencies": ["Python 3.12.9", "Pillow 11.1.0", "Python standard library only"],
        "cases": [],
        "failures": [],
        "method_mismatch_demo": None,
    }
    cases = fixtures.main_cases()
    for case in cases:
        _write_case(case, root, summary)
    # 失败与异常样本
    fail_dir = root / "failures"
    fail_dir.mkdir(parents=True, exist_ok=True)
    inputs_dir = root / "inputs"
    for case in fixtures.make_failures():
        data = case["data"]
        if len(data) <= 1024 * 1024:
            (inputs_dir / case["filename"]).write_bytes(data)
        entry = {
            "id": case["id"],
            "category": case["category"],
            "filename": case["filename"],
            "expected_error": case.get("expected_error"),
            "expected_warning": case.get("expected_warning"),
        }
        try:
            result = analyze_and_design(data, filename=case["filename"],
                                        content_type=case["mime"],
                                        difficulty="beginner", method="auto")
            master = result["master"]
            entry.update({
                "outcome": "accepted",
                "warnings": master["warnings"],
                "method": master["method"],
                "step_count": len(master["steps"]),
                "validation_passed": master["validation"]["passed"],
            })
            if case["id"] == "multi_subject":
                out = fail_dir / "multi_subject_final.png"
                out.write_bytes(render.render_final_png(master))
                entry["output_preview"] = out.name
        except PapercutError as exc:
            entry.update({
                "outcome": "rejected",
                "reason": exc.reason,
                "code": exc.code,
                "message": str(exc),
            })
        (fail_dir / (case["id"] + ".json")).write_text(
            json.dumps(entry, ensure_ascii=False, indent=2), encoding="utf-8")
        summary["failures"].append(entry)

    # 方法不匹配演示：对非对称小鸟强制使用对折剪纸
    bird = next(c for c in cases if c["id"] == "asymmetric_bird")
    try:
        analyze_and_design(bird["data"], filename=bird["filename"], content_type=bird["mime"],
                           difficulty="intermediate", method="fold")
        summary["method_mismatch_demo"] = {"outcome": "unexpected_success"}
    except PapercutError as exc:
        demo = {
            "case": "asymmetric_bird",
            "requested_method": "fold",
            "outcome": "rejected",
            "reason": exc.reason,
            "message": str(exc),
        }
        summary["method_mismatch_demo"] = demo
        (fail_dir / "forced_fold_asymmetric.json").write_text(
            json.dumps(demo, ensure_ascii=False, indent=2), encoding="utf-8")

    summary["case_count"] = len(summary["cases"])
    summary["failure_count"] = len(summary["failures"])
    (root / "evidence_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
