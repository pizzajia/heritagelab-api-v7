"""S18.1 剪纸设计核心：统一母版、可制作性检查、结构修正与剪裁操作序列。

坐标约定：
- 内部栅格算法在 256×256 网格（GRID）计算；
- 统一剪纸母版对外使用 1024×1024 画布坐标（GRID_SCALE=4），多边形坐标为逻辑像素；
- 物理尺寸按 180mm 纸张映射，用于把“最小连接宽度/最小镂空”换算成毫米。
"""
import hashlib
import math
from collections import deque

from .errors import ImageInputError, MethodMismatch, StructureComplex
from . import imaging

GRID = imaging.GRID
CANVAS = imaging.CANVAS
SCALE = imaging.GRID_SCALE
PHYSICAL_MM = 180.0
MM_PER_PX = PHYSICAL_MM / GRID

DIFFICULTY_ORDER = ("beginner", "intermediate", "fine")
DIFFICULTY_PARAMS = {
    "beginner": {
        "label": "入门",
        "epsilon": 0.4,
        "min_bridge_px": 3,
        "min_hole_width_px": 4,
        "min_hole_area_px": 16,
        "max_holes": 60,
        "smooth_close_radius": 1,
    },
    "intermediate": {
        "label": "进阶",
        "epsilon": 0.3,
        "min_bridge_px": 3,
        "min_hole_width_px": 4,
        "min_hole_area_px": 16,
        "max_holes": 60,
        "smooth_close_radius": 1,
    },
    "fine": {
        "label": "精细",
        "epsilon": 0.2,
        "min_bridge_px": 2,
        "min_hole_width_px": 3,
        "min_hole_area_px": 8,
        "max_holes": 120,
        "smooth_close_radius": 0,
    },
}
METHOD_LABELS = {"auto": "智能推荐", "fold": "对折剪纸", "single": "单张剪纸"}
FOLD_SCORE_THRESHOLD = 0.82
MIN_ISLAND_AREA = 150  # 网格像素，约等于 0.23% 画布面积（过滤细小装饰尖端）


# ---------------------------------------------------------------------------
# 坐标与哈希工具
# ---------------------------------------------------------------------------

def scale_up(points):
    return [[round(float(x) * SCALE, 3), round(float(y) * SCALE, 3)] for x, y in points]


def scale_down(points):
    return [[float(x) / SCALE, float(y) / SCALE] for x, y in points]


def mask_digest(mask):
    return hashlib.sha256(bytes(mask)).hexdigest()


def _mask_of_poly(poly, w, h):
    return imaging.rasterize_polygon(poly, w, h)


def _mask_of_polys(polys, w, h):
    out = bytearray(w * h)
    for poly in polys:
        pm = imaging.rasterize_polygon(poly, w, h)
        for i, v in enumerate(pm):
            if v:
                out[i] = 1
    return out


def _poly_summary(poly):
    bbox = imaging.polygon_bbox(poly)
    return {
        "area_px": round(imaging.polygon_area(poly), 2),
        "area_mm2": round(imaging.polygon_area(poly) * MM_PER_PX * MM_PER_PX, 2),
        "bbox": [round(v, 2) for v in bbox],
        "centroid": imaging.polygon_centroid(poly),
        "vertex_count": len(poly),
        "closed": poly[0] == poly[-1] if len(poly) > 1 else False,
    }


# ---------------------------------------------------------------------------
# 可制作性检查所需算法
# ---------------------------------------------------------------------------

def inspect_holes(mask, w, h, params):
    """检查全部封闭镂空的大小与宽度，按难度阈值筛选，并返回移除记录。"""
    holes = imaging.enclosed_holes(mask, w, h, min_area=1)
    if not holes:
        return mask, {
            "before_count": 0,
            "kept_count": 0,
            "removed": [],
            "kept": [],
            "min_width_mm": round(params["min_hole_width_px"] * MM_PER_PX, 2),
            "min_area_mm2": round(params["min_hole_area_px"] * MM_PER_PX * MM_PER_PX, 2),
        }
    hole_mask = bytearray(w * h)
    for comp in holes:
        for idx in comp["pixels"]:
            hole_mask[idx] = 1
    dist = imaging.distance_transform(hole_mask, w, h)
    enriched = []
    for comp in holes:
        max_d = 0.0
        for idx in comp["pixels"]:
            if dist[idx] > max_d:
                max_d = dist[idx]
        enriched.append({
            "comp": comp,
            "area": comp["area"],
            "diameter_px": round(max_d * 2.0, 2),
            "area_mm2": round(comp["area"] * MM_PER_PX * MM_PER_PX, 2),
            "bbox": comp["bbox"],
            "centroid": comp["centroid"],
        })
    kept = []
    removed = []
    for item in enriched:
        if item["area"] < params["min_hole_area_px"]:
            removed.append({
                "reason": "cutout_too_small",
                "area_px": item["area"],
                "diameter_px": item["diameter_px"],
                "bbox": item["bbox"],
            })
        elif item["diameter_px"] < params["min_hole_width_px"]:
            removed.append({
                "reason": "cutout_too_narrow",
                "area_px": item["area"],
                "diameter_px": item["diameter_px"],
                "bbox": item["bbox"],
            })
        else:
            kept.append(item)
    kept.sort(key=lambda it: (-it["area"], it["bbox"][1], it["bbox"][0]))
    if len(kept) > params["max_holes"]:
        for item in kept[params["max_holes"]:]:
            removed.append({
                "reason": "cutout_limit_exceeded",
                "area_px": item["area"],
                "diameter_px": item["diameter_px"],
                "bbox": item["bbox"],
            })
        kept = kept[:params["max_holes"]]
    to_fill = [item["comp"] for item in enriched
               if not any(item["comp"] is k["comp"] for k in kept)]
    if to_fill:
        mask = imaging.fill_holes(mask, w, h, to_fill)
    return mask, {
        "before_count": len(enriched),
        "kept_count": len(kept),
        "removed": removed,
        "kept": [{
            "area_px": it["area"],
            "diameter_px": it["diameter_px"],
            "area_mm2": it["area_mm2"],
            "bbox": it["bbox"],
            "centroid": it["centroid"],
        } for it in kept],
        "min_width_mm": round(params["min_hole_width_px"] * MM_PER_PX, 2),
        "min_area_mm2": round(params["min_hole_area_px"] * MM_PER_PX * MM_PER_PX, 2),
    }


def detect_thin_links(mask, w, h, params):
    """用腐蚀断开测试检测“连接部位过细”的结构性细颈。

    思路：按最小允许连接宽度的一半做腐蚀；若原图是一整块，而腐蚀后分裂成
    多个面积较大的部分，说明这些部分之间只能通过过细的纸张相连。
    """
    radius = max(1, params["min_bridge_px"] // 2)
    eroded = imaging.erode(mask, w, h, radius)
    comps = imaging.components(eroded, w, h, connectivity=8)
    structural = [c for c in comps if c["area"] >= MIN_ISLAND_AREA]
    thin_pixels = 0
    if not structural:
        # 整体都很细：用距离变换记录存在过细区域
        dist = imaging.distance_transform(mask, w, h)
        limit = params["min_bridge_px"] / 2.0
        for v in dist:
            if 0 < v < limit:
                thin_pixels += 1
        if thin_pixels > 0 and imaging.mask_count(mask) > 0:
            return {
                "detected": True,
                "type": "thin_body",
                "erode_radius_px": radius,
                "eroded_component_count": 0,
                "thin_pixels": thin_pixels,
                "components": [],
                "min_bridge_px": params["min_bridge_px"],
            }
        return {"detected": False, "eroded_component_count": len(comps)}
    if len(structural) <= 1:
        return {
            "detected": False,
            "eroded_component_count": len(structural),
            "erode_radius_px": radius,
        }
    return {
        "detected": True,
        "type": "critical_neck",
        "erode_radius_px": radius,
        "eroded_component_count": len(structural),
        "components": [{
            "area": c["area"],
            "bbox": c["bbox"],
            "centroid": c["centroid"],
        } for c in structural],
        "min_bridge_px": params["min_bridge_px"],
    }


def _stamp_disk(mask, w, h, cx, cy, radius):
    r2 = radius * radius
    x0 = max(0, int(math.floor(cx - radius - 1)))
    x1 = min(w - 1, int(math.ceil(cx + radius + 1)))
    y0 = max(0, int(math.floor(cy - radius - 1)))
    y1 = min(h - 1, int(math.ceil(cy + radius + 1)))
    added = 0
    for y in range(y0, y1 + 1):
        base = y * w
        py = y + 0.5
        for x in range(x0, x1 + 1):
            px = x + 0.5
            if (px - cx) ** 2 + (py - cy) ** 2 <= r2:
                idx = base + x
                if not mask[idx]:
                    mask[idx] = 1
                    added += 1
    return added


def _stamp_segment(mask, w, h, x1, y1, x2, y2, radius):
    length = math.hypot(x2 - x1, y2 - y1)
    steps = max(1, int(math.ceil(length * 2)))
    added = 0
    for s in range(steps + 1):
        t = s / float(steps)
        cx = x1 + (x2 - x1) * t
        cy = y1 + (y2 - y1) * t
        added += _stamp_disk(mask, w, h, cx, cy, radius)
    return added


def _bfs_path_in_mask(mask, w, h, source_pixels, target_set):
    """限定在前景掩膜内部，寻找两个腐蚀组件之间的最短路径。"""
    parent = {}
    dq = deque()
    for idx in source_pixels:
        if mask[idx] and idx not in parent:
            parent[idx] = -1
            dq.append(idx)
    offsets = ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1))
    while dq:
        idx = dq.popleft()
        if idx in target_set:
            path = []
            cur = idx
            while cur != -1:
                path.append(cur)
                cur = parent[cur]
            path.reverse()
            return path
        x = idx % w
        y = idx // w
        for dx, dy in offsets:
            nx = x + dx
            ny = y + dy
            if 0 <= nx < w and 0 <= ny < h:
                ni = ny * w + nx
                if mask[ni] and ni not in parent:
                    parent[ni] = idx
                    dq.append(ni)
    return None


def repair_thin_links(mask, w, h, params, max_rounds=6):
    """对细颈连接部位添加连接桥（局部加宽），返回修正后的掩膜与桥记录。"""
    work = bytearray(mask)
    bridges = []
    radius = max(1, params["min_bridge_px"] // 2)
    # 方形结构元素腐蚀 r 像素后仍要留下连续核心，圆盘半径需比 r 稍大
    stamp_radius = radius + 2
    for _ in range(max_rounds):
        eroded = imaging.erode(work, w, h, radius)
        comps = [c for c in imaging.components(eroded, w, h, connectivity=8)
                 if c["area"] >= MIN_ISLAND_AREA]
        if len(comps) <= 1:
            break
        comps.sort(key=lambda c: -c["area"])
        main = comps[0]
        target = comps[1]
        path = _bfs_path_in_mask(work, w, h, main["pixels"], set(target["pixels"]))
        if path is None:
            # 极端情况下腐蚀块不相通：直接在两个腐蚀块最近中心间补桥
            ax, ay = main["centroid"]
            bx, by = target["centroid"]
            added = _stamp_segment(work, w, h, ax, ay, bx, by, stamp_radius)
            from_pt = [round(ax, 2), round(ay, 2)]
            to_pt = [round(bx, 2), round(by, 2)]
        else:
            # 沿整条细颈路径均匀加宽（不能只加宽中点，否则长细颈仍会被腐蚀断开）
            added = 0
            step = max(1, len(path) // 24)
            sample_indexes = list(range(0, len(path), step))
            if sample_indexes[-1] != len(path) - 1:
                sample_indexes.append(len(path) - 1)
            for pos in sample_indexes:
                cell = path[pos]
                px = (cell % w) + 0.5
                py = (cell // w) + 0.5
                added += _stamp_disk(work, w, h, px, py, stamp_radius)
            from_pt = [round((path[0] % w) + 0.5, 2), round((path[0] // w) + 0.5, 2)]
            to_pt = [round((path[-1] % w) + 0.5, 2), round((path[-1] // w) + 0.5, 2)]
        bridges.append({
            "type": "thin_link_bridge",
            "from_grid": from_pt,
            "to_grid": to_pt,
            "added_pixels": added,
            "target_width_px": params["min_bridge_px"],
            "target_width_mm": round(params["min_bridge_px"] * MM_PER_PX, 2),
            "reason": "检测到容易断裂的细连接，已在颈部局部加宽纸张",
        })
        if added == 0:
            break
    return work, bridges


def detect_isolated_regions(mask, w, h):
    comps = imaging.components(mask, w, h, connectivity=4)
    structural = [c for c in comps if c["area"] >= MIN_ISLAND_AREA]
    return comps, structural


def repair_isolated_regions(mask, w, h, params, bridges):
    """处理孤立保留区域：间隙较小时加桥；仍无法连接则移除较小的孤立碎片。"""
    work = bytearray(mask)
    dropped = []
    for _ in range(4):
        comps, structural = detect_isolated_regions(work, w, h)
        if len(structural) <= 1:
            break
        structural.sort(key=lambda c: (-c["area"], c["bbox"][1], c["bbox"][0]))
        main = structural[0]
        other = structural[1]
        # 在两个组件边界上寻找最近像素对（抽样上限控制纯 Python 计算量）
        a_pix = main["pixels"]
        b_pix = other["pixels"]
        step_a = max(1, len(a_pix) // 300)
        step_b = max(1, len(b_pix) // 300)
        best = None
        for ia in a_pix[::step_a]:
            ax, ay = ia % w + 0.5, ia // w + 0.5
            for ib in b_pix[::step_b]:
                bx, by = ib % w + 0.5, ib // w + 0.5
                d = (ax - bx) ** 2 + (ay - by) ** 2
                if best is None or d < best[0]:
                    best = (d, ax, ay, bx, by)
        gap = math.sqrt(best[0]) if best else 999.0
        if best and gap <= 16:
            stamp_radius = max(1, params["min_bridge_px"] // 2) + 2
            added = _stamp_segment(work, w, h, best[1], best[2], best[3], best[4],
                                   stamp_radius)
            bridges.append({
                "type": "island_bridge",
                "from_grid": [round(best[1], 2), round(best[2], 2)],
                "to_grid": [round(best[3], 2), round(best[4], 2)],
                "added_pixels": added,
                "target_width_px": params["min_bridge_px"],
                "reason": "检测到孤立保留区域，已添加连接桥与主体相连",
            })
            if added > 0:
                continue
        for c in comps:
            if c is not main:
                for idx in c["pixels"]:
                    work[idx] = 0
                dropped.append({
                    "area_px": c["area"],
                    "bbox": c["bbox"],
                    "reason": "isolated_region_removed",
                })
        break
    return work, dropped


def _clean_mask(mask, w, h, params):
    """完整清洗与修正流程：镂空筛选 → 细连接加宽 → 孤立区域处理 → 复检。"""
    work = bytearray(mask)
    work, hole_report = inspect_holes(work, w, h, params)
    thin_before = detect_thin_links(work, w, h, params)
    bridges = []
    if thin_before.get("detected"):
        work, added = repair_thin_links(work, w, h, params)
        bridges.extend(added)
    comps_before, structural_before = detect_isolated_regions(work, w, h)
    dropped = []
    if len(structural_before) > 1:
        work, dropped = repair_isolated_regions(work, w, h, params, bridges)
    # 加桥可能改变细小镂空或引入新细颈，再次检查
    work, hole_report2 = inspect_holes(work, w, h, params)
    hole_report["removed"].extend(hole_report2["removed"])
    if hole_report2["before_count"] > 0 and hole_report["before_count"] == 0:
        hole_report = hole_report2
    thin_after = detect_thin_links(work, w, h, params)
    if thin_after.get("detected"):
        work, extra = repair_thin_links(work, w, h, params, max_rounds=8)
        bridges.extend(extra)
        thin_after = detect_thin_links(work, w, h, params)
    comps_after, structural_after = detect_isolated_regions(work, w, h)
    if len(structural_after) > 1:
        work, dropped2 = repair_isolated_regions(work, w, h, params, bridges)
        dropped.extend(dropped2)
        comps_after, structural_after = detect_isolated_regions(work, w, h)
    report = {
        "holes": hole_report,
        "thin_links": {
            "before": thin_before,
            "after": thin_after,
            "repaired": bool(thin_before.get("detected") and not thin_after.get("detected")),
        },
        "isolated_regions": {
            "before": [{"area_px": c["area"], "bbox": c["bbox"]} for c in comps_before],
            "after": [{"area_px": c["area"], "bbox": c["bbox"]} for c in comps_after],
            "dropped": dropped,
            "repaired": len(structural_after) <= 1,
        },
        "bridges": bridges,
    }
    return work, report


# ---------------------------------------------------------------------------
# 折叠剪纸构造
# ---------------------------------------------------------------------------

def _ensure_fold_crease_contact(half_mask, w, h, axis, params, bridges):
    """对折剪纸必须保留折边连接：若主体没有接触折痕，在允许范围内补桥。"""
    col = axis - 1
    contact = [y for y in range(h) if half_mask[y * w + col]]
    if contact:
        return half_mask, {"required": True, "contact_length_px": len(contact),
                           "contact_ok": True, "added": False}
    # 找到最靠近折痕的前景像素
    best_x = -1
    best_y = -1
    for y in range(h):
        base = y * w
        for x in range(col, -1, -1):
            if half_mask[base + x]:
                if x > best_x:
                    best_x, best_y = x, y
                break
    if best_x < 0:
        raise StructureComplex("对折剪纸半边没有可用图形，无法生成剪纸设计")
    gap = col - best_x
    if gap > 24:
        raise MethodMismatch("图案主体远离对称轴，无法在折边上保留连接，建议改用单张剪纸。")
    work = bytearray(half_mask)
    radius = max(1, params["min_bridge_px"] // 2)
    stamp_radius = radius + 2
    added = _stamp_segment(work, w, h, best_x + 0.5, best_y + 0.5,
                           col + 0.5, best_y + 0.5, stamp_radius)
    bridges.append({
        "type": "crease_bridge",
        "from_grid": [best_x + 0.5, best_y + 0.5],
        "to_grid": [col + 0.5, best_y + 0.5],
        "added_pixels": added,
        "target_width_px": params["min_bridge_px"],
        "reason": "主体未接触折边，已添加折边连接桥，避免展开后断开",
    })
    contact = [y for y in range(h) if work[y * w + col]]
    return work, {"required": True, "contact_length_px": len(contact),
                  "contact_ok": len(contact) > 0, "added": True}


def _check_crease_contact_runs(mask, w, h, axis, min_width_px):
    """检查折痕接触段的连续性，返回接触总长度与最长连续段。"""
    col = axis - 1
    longest = 0
    run = 0
    total = 0
    segments = []
    start = None
    for y in range(h):
        if mask[y * w + col]:
            total += 1
            run += 1
            if start is None:
                start = y
            if run > longest:
                longest = run
        else:
            if run > 0:
                segments.append([start, y])
            run = 0
            start = None
    if run > 0:
        segments.append([start, h])
    return {
        "contact_length_px": total,
        "longest_run_px": longest,
        "ok": total > 0 and longest >= max(1, min_width_px // 2),
        "segments": segments,
    }


# ---------------------------------------------------------------------------
# 几何简化与闭环验证
# ---------------------------------------------------------------------------

def _simplify_and_rasaterize(work_mask, w, h, params):
    """按难度 epsilon 提取轮廓、简化并栅格化；若简化导致结构问题则降低 epsilon 重试。

    轮廓提取后做 Chaikin 切角平滑（smooth_close_radius 作为平滑轮数），消除像素网格的阶梯锯齿。
    """
    eps_candidates = [params["epsilon"], max(0.6, params["epsilon"] * 0.7), 0.5]
    smooth_iterations = max(0, int(params.get("smooth_close_radius", 0)))
    last = None
    for eps in eps_candidates:
        outers, holes = imaging.trace_and_simplify(work_mask, w, h, eps, smooth_iterations)
        if not outers:
            continue
        raster = imaging.rasterize_polygons(outers, holes, w, h)
        thin = detect_thin_links(raster, w, h, params)
        comps, structural = detect_isolated_regions(raster, w, h)
        last = (eps, outers, holes, raster, thin, comps, structural)
        if not thin.get("detected") and len(structural) <= 1:
            return last
    return last


# ---------------------------------------------------------------------------
# 剪裁操作生成与状态模拟
# ---------------------------------------------------------------------------

def _tool_for_hole(difficulty_key):
    if difficulty_key == "beginner":
        return {
            "tool": "scissors",
            "tool_label": "剪刀（折纸起口法）",
            "method_note": "封闭镂空不能直接用剪刀平剪进入：用折纸起口法，先把镂空区域对折，"
                           "用剪刀尖在折痕处剪一个小口，展开后沿描线剪出；不要用剪刀尖直接戳纸。",
        }
    return {
        "tool": "craft_knife",
        "tool_label": "刻刀（内部镂空）",
        "method_note": "内部封闭镂空需要使用刻刀：垫好切割垫板，刀尖朝外，手指避开运刀方向；"
                       "初学者可改用入门难度，以剪刀折纸起口法完成内部镂空。",
    }


def build_cut_operations(folded_or_full_outers, holes, method, difficulty_key, w, h):
    """生成剪裁操作序列：先逐个剪内部镂空，最后剪外轮廓。"""
    stage = "folded" if method == "fold" else "single"
    holes_sorted = sorted(holes, key=lambda p: (-imaging.polygon_area(p),
                                                 imaging.polygon_bbox(p)[1],
                                                 imaging.polygon_bbox(p)[0]))
    ops = []
    seq = 0
    for idx, hole in enumerate(holes_sorted):
        seq += 1
        tool_info = _tool_for_hole(difficulty_key)
        bbox = imaging.polygon_bbox(hole)
        ops.append({
            "id": "cut_inner_%02d" % (idx + 1),
            "sequence": seq,
            "type": "inner_cutout",
            "stage": stage,
            "tool": tool_info["tool"],
            "tool_label": tool_info["tool_label"],
            "remove_rule": "inside_polygon",
            "paths_grid": [hole],
            "paths": [scale_up(hole)],
            "method_note": tool_info["method_note"],
            "region_summary": {
                "area_px": round(imaging.polygon_area(hole), 2),
                "area_mm2": round(imaging.polygon_area(hole) * MM_PER_PX * MM_PER_PX, 2),
                "bbox": [round(v, 2) for v in bbox],
                "centroid": imaging.polygon_centroid(hole),
            },
            "description": "沿高亮描线剪出第 %d 处内部镂空。" % (idx + 1),
            "preserve": "保留镂空周围与外轮廓相连的纸张，不要把相邻镂空连成大片空白。",
            "attention": "按高亮路径逐段剪，刃口不要越过描线切入应保留的红色区域。",
        })
    seq += 1
    ops.append({
        "id": "cut_outer_01",
        "sequence": seq,
        "type": "outer_contour",
        "stage": stage,
        "tool": "scissors",
        "tool_label": "剪刀（外轮廓）",
        "remove_rule": "outside_outer_polygon",
        "paths_grid": list(folded_or_full_outers),
        "paths": [scale_up(p) for p in folded_or_full_outers],
        "method_note": "沿外轮廓以外的空白处下剪，转角处放慢速度；保留描线内侧的纸张。",
        "region_summary": {
            "outer_count": len(folded_or_full_outers),
            "area_px": round(sum(imaging.polygon_area(p) for p in folded_or_full_outers), 2),
            "centroid": imaging.polygon_centroid(folded_or_full_outers[0]),
        },
        "description": ("沿折边保留连接，剪掉半边外轮廓以外的纸张。" if method == "fold"
                        else "沿描线剪掉主体外轮廓以外的纸张。"),
        "preserve": ("折边接触处不要剪断，展开后左右两半依靠折边相连。"
                     if method == "fold" else "保留主体内部的连接结构，不要剪掉连接各部分的纸张。"),
        "attention": ("剪到折边附近时只剪外轮廓外侧，不要沿着整条折边剪开。"
                      if method == "fold" else "剪外轮廓时先剪大弧线，再修小转角。"),
    })
    return ops


def simulate_operations(ops_grid, method, w, h, axis, expected_folded_mask, expected_full_mask):
    """从纸张初始状态逐步应用剪裁操作，验证单调性与最终几何一致性。"""
    if method == "fold":
        paper = bytearray(w * h)
        for y in range(h):
            base = y * w
            for x in range(axis):
                paper[base + x] = 1
    else:
        paper = bytearray([1] * (w * h))
    states = []
    monotonic = True
    for op in ops_grid:
        before = bytearray(paper)
        cut_mask = _mask_of_polys(op["paths_grid"], w, h)
        if op["type"] == "inner_cutout":
            after = imaging.mask_subtract(before, cut_mask)
        else:
            after = imaging.mask_and(before, cut_mask)
        removed = sum(1 for a, b in zip(before, after) if a and not b)
        restored = sum(1 for a, b in zip(before, after) if b and not a)
        if restored > 0 or removed <= 0:
            monotonic = False
        states.append({
            "operation_id": op["id"],
            "before": before,
            "after": after,
            "removed_pixels": removed,
            "restored_pixels": restored,
            "before_sha256": mask_digest(before),
            "after_sha256": mask_digest(after),
            "after_pixels": imaging.mask_count(after),
        })
        paper = after
    if method == "fold":
        unfolded = imaging.fold_half_to_full(paper, w, h, axis)
        folded_matches = paper == expected_folded_mask
        final_matches = unfolded == expected_full_mask
    else:
        unfolded = paper
        folded_matches = paper == expected_full_mask
        final_matches = paper == expected_full_mask
    return {
        "states": states,
        "final_before_unfold": paper,
        "final_mask": unfolded,
        "folded_matches": folded_matches,
        "final_matches_master": final_matches,
        "monotonic": monotonic,
    }


# ---------------------------------------------------------------------------
# 主流程：分析 → 设计母版 → 可制作性检查 → 操作序列
# ---------------------------------------------------------------------------

def build_design(extracted, difficulty="beginner", method="auto"):
    """根据主体提取结果生成统一剪纸母版与操作序列（不含教程步骤文本）。"""
    if difficulty not in DIFFICULTY_PARAMS:
        raise ImageInputError("不支持的制作难度", reason="difficulty_error")
    if method not in METHOD_LABELS:
        raise ImageInputError("不支持的剪纸方式", reason="method_error")

    w = extracted["width"]
    h = extracted["height"]
    raw_mask = bytearray(extracted["mask"])
    params = DIFFICULTY_PARAMS[difficulty]
    warnings = list(extracted.get("warnings") or [])
    adjustments = []

    symmetry = imaging.analyze_symmetry(raw_mask, w, h)
    recommended = "fold" if symmetry["score"] >= FOLD_SCORE_THRESHOLD else "single"
    if method == "auto":
        chosen_method = recommended
    elif method == "fold":
        if symmetry["score"] < FOLD_SCORE_THRESHOLD:
            raise MethodMismatch(
                "该图片左右两侧差异较大（对称度约 %d%%），不适合对折剪纸；"
                "建议改用单张剪纸，或重新选择左右对称的图案。"
                % int(round(symmetry["score"] * 100)))
        chosen_method = "fold"
    else:
        chosen_method = "single"

    canvas_axis = None
    symmetry_info = {
        "detected_score": symmetry["score"],
        "detected_axis_grid": symmetry["axis_x"],
        "recommended_method": recommended,
        "method": chosen_method,
    }
    bridges_grid = []
    if chosen_method == "fold":
        axis = w // 2
        dx = axis - symmetry["axis_x"]
        work_mask = raw_mask
        if dx != 0:
            translated = imaging.translate_mask(raw_mask, w, h, dx)
            if imaging.mask_iou(raw_mask, imaging.translate_mask(translated, w, h, -dx)) > 0.95:
                work_mask = translated
                adjustments.append({
                    "type": "recenter_for_fold",
                    "description": "为便于沿纸张中线对折，将主体水平平移 %d 像素对齐折痕。" % dx,
                })
        half_mask, _ = imaging.build_fold_mask(work_mask, w, h, axis)
        if imaging.mask_count(half_mask) < 80:
            raise MethodMismatch("图片不适合对折剪纸：折痕一侧缺乏足够图形。")
        half_mask, crease_info = _ensure_fold_crease_contact(
            half_mask, w, h, axis, params, bridges_grid)
        half_clean, clean_report = _clean_mask(half_mask, w, h, params)
        simplified = _simplify_and_rasaterize(half_clean, w, h, params)
        if simplified is None or simplified[2] is None:
            raise StructureComplex()
        eps_used, outers_grid, holes_grid, half_final_mask, thin_after_simple, _, structural = simplified
        if thin_after_simple.get("detected") or len(structural) > 1:
            # 简化后再次修正并重新提取轮廓
            half_clean2, extra_report = _clean_mask(half_final_mask, w, h, params)
            simplified2 = _simplify_and_rasaterize(half_clean2, w, h, params)
            if simplified2 is None:
                raise StructureComplex()
            eps_used, outers_grid, holes_grid, half_final_mask, thin_after_simple, _, structural = simplified2
            if thin_after_simple.get("detected") or len(structural) > 1:
                raise StructureComplex()
            clean_report["bridges"].extend(extra_report.get("bridges") or [])
            clean_report["holes"]["removed"].extend(
                (extra_report.get("holes") or {}).get("removed") or [])
        full_final_mask = imaging.fold_half_to_full(half_final_mask, w, h, axis)
        crease_final = _check_crease_contact_runs(half_final_mask, w, h, axis,
                                                  params["min_bridge_px"])
        if not crease_final["ok"]:
            raise StructureComplex("折边连接不足，当前图案难以通过对折剪纸保持完整连接")
        outer_grid = outers_grid
        holes_for_ops_grid = holes_grid
        full_outer_grid = list(outers_grid) + [
            [[2 * axis - x, y] for x, y in p] for p in outers_grid]
        full_holes_grid = list(holes_grid) + [
            [[2 * axis - x, y] for x, y in reversed(p)] for p in holes_grid]
        canvas_axis = axis * SCALE
        symmetry_info.update({
            "type": "vertical",
            "x": canvas_axis,
            "grid_axis": axis,
            "score": symmetry["score"],
            "fold_side": "left",
            "translation_dx": dx if work_mask is not raw_mask else 0,
            "crease_contact": crease_info,
            "crease_contact_final": crease_final,
            "full_mask_source": "half_mirrored",
        })
    else:
        work_clean, clean_report = _clean_mask(raw_mask, w, h, params)
        simplified = _simplify_and_rasaterize(work_clean, w, h, params)
        if simplified is None or simplified[2] is None:
            raise StructureComplex()
        eps_used, outers_grid, holes_grid, full_final_mask, thin_after_simple, _, structural = simplified
        if thin_after_simple.get("detected") or len(structural) > 1:
            work_clean2, extra_report = _clean_mask(full_final_mask, w, h, params)
            simplified2 = _simplify_and_rasaterize(work_clean2, w, h, params)
            if simplified2 is None:
                raise StructureComplex()
            eps_used, outers_grid, holes_grid, full_final_mask, thin_after_simple, _, structural = simplified2
            if thin_after_simple.get("detected") or len(structural) > 1:
                raise StructureComplex()
            clean_report["bridges"].extend(extra_report.get("bridges") or [])
            clean_report["holes"]["removed"].extend(
                (extra_report.get("holes") or {}).get("removed") or [])
        half_final_mask = None
        outer_grid = outers_grid
        holes_for_ops_grid = holes_grid
        full_outer_grid = list(outers_grid)
        full_holes_grid = list(holes_grid)
        symmetry_info.update({
            "type": None,
            "x": None,
            "score": symmetry["score"],
            "fold_side": None,
        })

    if not full_outer_grid:
        raise StructureComplex("未能提取闭合外轮廓，建议更换更清晰的图片")

    ops = build_cut_operations(outer_grid, holes_for_ops_grid, chosen_method,
                               difficulty, w, h)
    ops_grid = []
    for op in ops:
        op_grid = dict(op)
        op_grid["paths_grid"] = op["paths_grid"]
        ops_grid.append(op_grid)
    simulation = simulate_operations(
        ops_grid, chosen_method, w, h, canvas_axis // SCALE if canvas_axis else 0,
        half_final_mask, full_final_mask)

    # 最终连通性检查（4 连通，避免把单点接触误判为可靠连接）
    final_comps = imaging.components(full_final_mask, w, h, connectivity=4)
    final_structural = [c for c in final_comps if c["area"] >= MIN_ISLAND_AREA]
    thin_final = detect_thin_links(full_final_mask, w, h, params)
    paper_bounds_ok = True
    for poly in full_outer_grid:
        bbox = imaging.polygon_bbox(poly)
        if bbox[0] < -0.01 or bbox[1] < -0.01 or bbox[2] > w + 0.01 or bbox[3] > h + 0.01:
            paper_bounds_ok = False
    outer_closed = all(len(p) >= 3 and imaging.polygon_area(p) > 0 for p in full_outer_grid)

    # 折边连接在完整图上也应存在
    fold_ok = True
    if chosen_method == "fold":
        axis = canvas_axis // SCALE
        fold_check = _check_crease_contact_runs(half_final_mask, w, h, axis,
                                                params["min_bridge_px"])
        unfolded_final_comps = imaging.components(simulation["final_mask"], w, h,
                                                  connectivity=4)
        fold_ok = (fold_check["ok"] and simulation["folded_matches"]
                   and simulation["final_matches_master"]
                   and len([c for c in unfolded_final_comps
                            if c["area"] >= MIN_ISLAND_AREA]) == 1)
    validation_passed = bool(
        paper_bounds_ok
        and outer_closed
        and len(final_structural) == 1
        and not thin_final.get("detected")
        and simulation["monotonic"]
        and simulation["final_matches_master"]
        and fold_ok
        and simulation["folded_matches"]
    )
    if not validation_passed:
        raise StructureComplex()

    # 把桥记录转换到画布坐标（对折时同时给出镜像桥）
    bridges_canvas = []
    for idx, br in enumerate(list(clean_report.get("bridges") or []) + bridges_grid):
        from_pt = [round(br["from_grid"][0] * SCALE, 2), round(br["from_grid"][1] * SCALE, 2)]
        to_pt = [round(br["to_grid"][0] * SCALE, 2), round(br["to_grid"][1] * SCALE, 2)]
        entry = {
            "id": "bridge_%02d" % (len(bridges_canvas) + 1),
            "type": br.get("type", "bridge"),
            "from": from_pt,
            "to": to_pt,
            "target_width_px": br.get("target_width_px"),
            "target_width_mm": round((br.get("target_width_px") or 0) * MM_PER_PX, 2),
            "added_pixels": br.get("added_pixels"),
            "reason": br.get("reason", "结构修正"),
        }
        bridges_canvas.append(entry)
        if chosen_method == "fold":
            axis = canvas_axis // SCALE
            mirrored = dict(entry)
            mirrored["id"] = "bridge_%02d_m" % len(bridges_canvas)
            mirrored["from"] = [round((2 * axis - br["from_grid"][0]) * SCALE, 2), from_pt[1]]
            mirrored["to"] = [round((2 * axis - br["to_grid"][0]) * SCALE, 2), to_pt[1]]
            mirrored["mirror_of"] = entry["id"]
            bridges_canvas.append(mirrored)

    # 难度参数与结构修正是否明显改变主体，需要用户确认
    base_silhouette = raw_mask
    adjust_iou = imaging.mask_iou(base_silhouette, full_final_mask)
    needs_confirmation = bool(adjust_iou < 0.80)
    if clean_report["bridges"] or clean_report["isolated_regions"]["dropped"]:
        adjustments.append({
            "type": "structure_repair",
            "description": "为满足可制作性检查，对过细连接或孤立区域做了局部结构修正。",
            "iou_with_original": round(adjust_iou, 4),
        })
        warnings.append(
            "为满足可制作性检查，系统自动修复了过细连接或移除了孤立碎片，最终轮廓与原图有差异；"
            "请先核对预览，细窄连接处建议先用废纸试剪。")
    if chosen_method == "fold" and symmetry["score"] < 0.999:
        adjustments.append({
            "type": "symmetrize_for_fold",
            "description": "已按对称轴取左侧轮廓镜像生成对折母版，两侧细微差异被统一。",
            "symmetry_score": symmetry["score"],
        })
        warnings.append(
            "已按折痕一侧镜像生成对折母版；原图左右并非完全对称，展开后的细部以预览为准。")
    if needs_confirmation:
        warnings.append(
            "提取或自动修正后的轮廓与原图主体重合度约 %d%%，差异较大；当前结果仅供参考，"
            "请先核对预览，必要时裁剪主体或更换更清晰的图片。"
            % int(round(adjust_iou * 100)))

    holes_public = []
    for poly in full_holes_grid:
        info = _poly_summary(poly)
        info["polygon"] = scale_up(poly)
        holes_public.append(info)
    outer_public = []
    for poly in full_outer_grid:
        info = _poly_summary(poly)
        info["polygon"] = scale_up(poly)
        outer_public.append(info)

    tools = [
        {"key": "scissors", "name": "剪刀",
         "usage": "剪制外轮廓；入门难度下用折纸起口法剪制内部镂空。"},
        {"key": "pencil", "name": "铅笔与橡皮（可选）",
         "usage": "按描稿线在纸上轻描图案，剪完后再擦除。"},
    ]
    if chosen_method == "fold":
        tools.append({"key": "fold_guideline", "name": "折痕参考",
                      "usage": "沿金色虚线把纸张对折，折边对齐并压平。"})
    if any(op["tool"] == "craft_knife" for op in ops):
        tools.append({"key": "craft_knife", "name": "刻刀（内部镂空用）",
                      "usage": "仅用于封闭内部镂空；需垫板，刀尖朝外，注意安全。初学者可改用入门难度的剪刀起口法。"})
    safety_notes = []
    if any(op["tool"] == "craft_knife" for op in ops):
        safety_notes.append(
            "本教程使用刻刀处理内部镂空：请在平整垫板上操作，刀尖朝外、手指避开运刀方向；"
            "未成年人请在成人陪同下使用，或选择入门难度改用剪刀起口法。")

    job_id = "pc_" + hashlib.sha256(
        (extracted["quality"].get("sha256", "") + difficulty + chosen_method).encode("utf-8")
    ).hexdigest()[:16]
    if not job_id or job_id == "pc_" + "":
        job_id = "pc_" + mask_digest(full_final_mask)[:16]

    master = {
        "schema": "papercut.master.v1",
        "job_id": job_id,
        "design_version": 1,
        "algorithm_version": "s18.1-isolated-prototype",
        "source": {
            "sha256": extracted.get("quality", {}).get("sha256"),
            "width": extracted.get("quality", {}).get("transform", {}).get("source_width"),
            "height": extracted.get("quality", {}).get("transform", {}).get("source_height"),
            "file_id": None,
            "privacy": "原型阶段参考图仅保存在隔离证据目录，不进入正式数据库",
        },
        "subject": {
            "label": "参考图片主体（本地图像处理提取）",
            "recognition_mode": "local_image_processing",
            "ai_vision_used": False,
            "aspect_ratio": extracted["quality"].get("subject_aspect"),
            "bbox_grid": extracted["quality"].get("subject_bbox"),
            "features": {
                "foreground_ratio": extracted["quality"].get("foreground_ratio"),
                "hole_candidates_before_filter": clean_report["holes"]["before_count"],
                "kept_cutouts": clean_report["holes"]["kept_count"],
                "bridge_repairs": len(clean_report["bridges"]) + len(bridges_grid),
            },
        },
        "difficulty": {
            "key": difficulty,
            "label": params["label"],
            "params": {
                "simplify_epsilon_px": eps_used,
                "min_bridge_width_px": params["min_bridge_px"],
                "min_bridge_width_mm": round(params["min_bridge_px"] * MM_PER_PX, 2),
                "min_hole_width_px": params["min_hole_width_px"],
                "min_hole_width_mm": round(params["min_hole_width_px"] * MM_PER_PX, 2),
                "min_hole_area_px": params["min_hole_area_px"],
                "min_hole_area_mm2": round(params["min_hole_area_px"] * MM_PER_PX * MM_PER_PX, 2),
                "max_holes": params["max_holes"],
            },
        },
        "method": chosen_method,
        "method_label": METHOD_LABELS[chosen_method],
        "requested_method": method,
        "recommended_method": recommended,
        "canvas": {
            "width": CANVAS,
            "height": CANVAS,
            "grid": GRID,
            "grid_scale": SCALE,
            "units": "logical_px",
        },
        "physical_size_mm": {
            "width": PHYSICAL_MM,
            "height": PHYSICAL_MM,
            "mm_per_grid_px": round(MM_PER_PX, 6),
        },
        "paper": {
            "bounds": [0, 0, CANVAS, CANVAS],
            "color": "#B23A2E",
            "color_name": "朱砂红",
        },
        "symmetry_axis": symmetry_info,
        "outer_contours": outer_public,
        "inner_cutouts": holes_public,
        "retained_regions": [{
            "id": "retained_main",
            "connected": True,
            "component_count": len(final_structural),
            "pixel_area_grid": imaging.mask_count(full_final_mask),
            "pixel_area_grid_total": w * h,
            "area_mm2": round(imaging.mask_count(full_final_mask)
                              * MM_PER_PX * MM_PER_PX, 2),
            "isolation_check_connectivity": "4-connected",
        }],
        "bridges": bridges_canvas,
        "cut_operations": [{
            "id": op["id"],
            "sequence": op["sequence"],
            "type": op["type"],
            "stage": op["stage"],
            "tool": op["tool"],
            "tool_label": op["tool_label"],
            "remove_rule": op["remove_rule"],
            "paths": op["paths"],
            "method_note": op["method_note"],
            "description": op["description"],
            "preserve": op["preserve"],
            "attention": op["attention"],
            "region_summary": op["region_summary"],
        } for op in ops],
        "validation": {
            "passed": True,
            "algorithm_assist_only": True,
            "not_authoritative_craft_standard": True,
            "paper_bounds_ok": paper_bounds_ok,
            "outer_contours_closed": outer_closed,
            "outer_contour_count": len(full_outer_grid),
            "final_connectivity": {
                "connectivity": "4-connected",
                "component_count": len(final_structural),
                "isolated_regions": [{"area_px": c["area"], "bbox": c["bbox"]}
                                     for c in final_comps if c is not final_structural[0]] if final_structural else [],
            },
            "thin_links": {
                "before": clean_report["thin_links"]["before"],
                "after": clean_report["thin_links"]["after"],
                "final": thin_final,
                "repaired": not thin_final.get("detected"),
            },
            "isolated_regions": clean_report["isolated_regions"],
            "cutouts": clean_report["holes"],
            "fold_crease": symmetry_info.get("crease_contact_final"),
            "final_state_matches_master": simulation["final_matches_master"],
            "folded_state_matches_half": simulation["folded_matches"],
            "operations_monotonic": simulation["monotonic"],
            "needs_user_confirmation": needs_confirmation,
            "iou_with_original_mask": round(adjust_iou, 4),
            "thresholds_mm": {
                "min_bridge_width_mm": round(params["min_bridge_px"] * MM_PER_PX, 2),
                "min_hole_width_mm": round(params["min_hole_width_px"] * MM_PER_PX, 2),
                "min_hole_area_mm2": round(params["min_hole_area_px"] * MM_PER_PX * MM_PER_PX, 2),
            },
            "note": "可制作性检查是程序辅助判断，不承诺任何图案均可一次剪制成功。",
        },
        "tools": tools,
        "safety_notes": safety_notes,
        "legend": {
            "retained_paper": {"color": "#B23A2E", "label": "保留的纸张", "style": "solid-fill"},
            "removed_area": {"color": "#F4EEDD", "label": "背景或已剪除区域", "style": "solid-fill"},
            "outline": {"color": "#2B2622", "label": "轮廓或描稿线", "style": "solid-line"},
            "fold_line": {"color": "#B08D4F", "label": "折叠参考线", "style": "dashed-line"},
            "current_cut": {"color": "#E0A526", "label": "当前剪裁路径", "style": "thick-highlight + arrow"},
        },
        "warnings": warnings,
        "adjustments": adjustments,
        "limits": {
            "scope": "单张、单色、整体连接的剪纸设计原型",
            "not_supported_yet": "多层套色、拼贴、立体剪纸",
            "auto_repair_needs_confirmation": needs_confirmation,
        },
    }
    internal = {
        "grid_w": w,
        "grid_h": h,
        "axis": canvas_axis // SCALE if canvas_axis else None,
        "ops_grid": ops_grid,
        "simulation": simulation,
        "final_grid_mask": full_final_mask,
        "half_final_grid_mask": half_final_mask,
        "raw_grid_mask": raw_mask,
        "folded_outers_grid": outer_grid if chosen_method == "fold" else None,
        "folded_holes_grid": holes_for_ops_grid if chosen_method == "fold" else None,
        "outers_grid": full_outer_grid,
        "holes_grid": full_holes_grid,
        "bridges_grid": [
            {"id": br["id"], "from": [br["from"][0] / SCALE, br["from"][1] / SCALE],
             "to": [br["to"][0] / SCALE, br["to"][1] / SCALE], "type": br["type"]}
            for br in bridges_canvas
        ],
        "extracted_quality": extracted["quality"],
    }
    return {"master": master, "internal": internal}
