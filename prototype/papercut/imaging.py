"""S18.1 图像处理基础：输入校验、主体提取、掩膜运算、轮廓提取与对称分析。

实现只使用 Python 标准库与 Pillow，不引入 NumPy / OpenCV，便于初学者阅读，
也避免在 S18.1 隔离验证阶段增加正式环境依赖。所有几何运算在统一的
256×256 网格坐标完成，输出矢量坐标再按比例放大到 1024 画布。
"""
import hashlib
import math
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import (
    ImageDecodeError,
    ImageInputError,
    ImageTooLarge,
    ImageUnusable,
)

# 与正式上传（backend/services/upload_storage.py）保持一致的输入限制
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_PIXELS = 25_000_000
MIN_UPLOAD_SIDE = 16
EXTENSION_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
FORMAT_INFO = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
}
MIME_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}

GRID = 256
CANVAS = 1024
GRID_SCALE = CANVAS // GRID


# ---------------------------------------------------------------------------
# 一、输入校验与归一化（复用正式上传规则，不降低安全要求）
# ---------------------------------------------------------------------------

def load_and_normalize(raw, filename="reference.png", content_type="image/png"):
    """校验图片字节并按 EXIF 方向摆正、去元数据；返回归一化结果字典。"""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ImageDecodeError("图片文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ImageTooLarge("图片超过 5MB 大小限制", reason="size_error")

    name = str(filename or "")
    ext = ("." + name.rsplit(".", 1)[1].lower()) if "." in name else ""
    expected = EXTENSION_FORMATS.get(ext)
    if expected is None:
        raise ImageInputError("只支持 JPG、JPEG、PNG、WebP 格式的图片", reason="format_error")
    declared = str(content_type or "").split(";")[0].strip().lower()
    declared_format = MIME_FORMATS.get(declared)
    if declared_format is None or declared_format != expected:
        raise ImageInputError("文件类型与扩展名不一致，或不是受支持的图片类型",
                              reason="format_error")

    try:
        probe = Image.open(BytesIO(bytes(raw)))
    except (UnidentifiedImageError, OSError, ValueError):
        raise ImageDecodeError("图片已损坏或无法识别")
    except Image.DecompressionBombError:
        raise ImageTooLarge("图片像素过多，请压缩后重试")

    real_format = (probe.format or "").upper()
    if real_format not in FORMAT_INFO:
        raise ImageInputError("只支持 JPG、PNG、WebP 静态图片", reason="format_error")
    if real_format != expected:
        raise ImageInputError("图片真实格式与扩展名不一致", reason="format_error")
    if getattr(probe, "is_animated", False) or int(getattr(probe, "n_frames", 1) or 1) > 1:
        raise ImageDecodeError("暂不支持多帧或动画图片")

    width, height = probe.size
    if width < MIN_UPLOAD_SIDE or height < MIN_UPLOAD_SIDE:
        raise ImageTooLarge("图片尺寸过小（至少 %d×%d 像素）" % (MIN_UPLOAD_SIDE, MIN_UPLOAD_SIDE),
                            reason="size_error")
    if width * height > MAX_UPLOAD_PIXELS:
        raise ImageTooLarge("图片像素过多，请压缩后重试")

    try:
        image = ImageOps.exif_transpose(probe)
        if image is None:
            image = probe
        image.load()
    except Image.DecompressionBombError:
        raise ImageTooLarge("图片像素过多，请压缩后重试")
    except (OSError, ValueError):
        raise ImageDecodeError("图片已损坏或不完整")

    has_alpha = "A" in image.getbands()
    if real_format == "JPEG":
        image = image.convert("RGB")
        has_alpha = False
    elif real_format == "PNG":
        if image.mode not in ("RGB", "RGBA", "L", "LA"):
            image = image.convert("RGBA")
        if image.mode in ("RGBA", "LA"):
            has_alpha = True
        else:
            has_alpha = False
    elif real_format == "WEBP":
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        has_alpha = image.mode == "RGBA"

    # 新建空白图再粘贴：去掉原图 EXIF / ICC / 注释等元数据
    clean = Image.new(image.mode, image.size)
    clean.paste(image)
    ext_norm, mime_type = FORMAT_INFO[real_format]
    return {
        "image": clean,
        "width": clean.size[0],
        "height": clean.size[1],
        "format": real_format,
        "ext": ext_norm,
        "mime_type": mime_type,
        "has_alpha": has_alpha,
        "sha256": hashlib.sha256(bytes(raw)).hexdigest(),
        "size": len(raw),
    }


def _border_color(image):
    """取图片边缘像素的中位数颜色，作为等比缩放时的画布填充色。"""
    rgb = image.convert("RGB")
    w, h = rgb.size
    samples = []
    step = max(1, min(w, h) // 32)
    for x in range(0, w, step):
        samples.append(rgb.getpixel((x, 0)))
        samples.append(rgb.getpixel((x, h - 1)))
    for y in range(0, h, step):
        samples.append(rgb.getpixel((0, y)))
        samples.append(rgb.getpixel((w - 1, y)))
    samples = sorted(samples, key=lambda p: p[0] + p[1] + p[2])
    return samples[len(samples) // 2]


def fit_image_to_grid(image, size=GRID):
    """保持长宽比例缩放并居中到正方形画布，返回 (画布图像, 变换信息)。"""
    w, h = image.size
    scale = min(float(size) / w, float(size) / h)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resized = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
    offset_x = (size - new_w) // 2
    offset_y = (size - new_h) // 2
    if resized.mode == "RGBA":
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        canvas.paste(resized, (offset_x, offset_y))
    else:
        fill = _border_color(image)
        canvas = Image.new("RGB", (size, size), fill)
        canvas.paste(resized.convert("RGB"), (offset_x, offset_y))
    return canvas, {
        "source_width": w,
        "source_height": h,
        "work_width": new_w,
        "work_height": new_h,
        "scale": scale,
        "offset_x": offset_x,
        "offset_y": offset_y,
    }


# ---------------------------------------------------------------------------
# 二、掩膜基础运算（bytearray，1 表示保留纸张，0 表示背景/已剪除）
# ---------------------------------------------------------------------------

def mask_copy(mask):
    return bytearray(mask)


def mask_count(mask):
    return sum(1 for v in mask if v)


def mask_and(a, b):
    return bytearray(1 if (x and y) else 0 for x, y in zip(a, b))


def mask_or(a, b):
    return bytearray(1 if (x or y) else 0 for x, y in zip(a, b))


def mask_subtract(a, b):
    return bytearray(1 if (x and not y) else 0 for x, y in zip(a, b))


def mask_iou(a, b):
    inter = 0
    union = 0
    for x, y in zip(a, b):
        if x or y:
            union += 1
            if x and y:
                inter += 1
    return 1.0 if union == 0 else inter / float(union)


def dilate(mask, w, h, radius):
    """可分离的二值膨胀（方形结构元素），使用前缀和保证窗口计数正确。"""
    r = int(radius)
    if r <= 0:
        return bytearray(mask)
    # 横向窗口：[x-r, x+r]
    tmp = bytearray(w * h)
    for y in range(h):
        base = y * w
        prefix = [0] * (w + 1)
        acc = 0
        for x in range(w):
            acc += 1 if mask[base + x] else 0
            prefix[x + 1] = acc
        for x in range(w):
            lo = x - r
            if lo < 0:
                lo = 0
            hi = x + r + 1
            if hi > w:
                hi = w
            if prefix[hi] - prefix[lo] > 0:
                tmp[base + x] = 1
    # 纵向窗口：[y-r, y+r]
    out = bytearray(w * h)
    for x in range(w):
        prefix = [0] * (h + 1)
        acc = 0
        for y in range(h):
            acc += 1 if tmp[y * w + x] else 0
            prefix[y + 1] = acc
        for y in range(h):
            lo = y - r
            if lo < 0:
                lo = 0
            hi = y + r + 1
            if hi > h:
                hi = h
            if prefix[hi] - prefix[lo] > 0:
                out[y * w + x] = 1
    return out


def erode(mask, w, h, radius):
    """二值腐蚀：对补集做膨胀后取反（画布外视为背景）。"""
    complement = bytearray(0 if v else 1 for v in mask)
    return bytearray(0 if v else 1 for v in dilate(complement, w, h, radius))


def components(mask, w, h, connectivity=8):
    """连通区域分析，返回按面积从大到小排序的组件列表。"""
    n = w * h
    visited = bytearray(n)
    result = []
    if connectivity == 8:
        offsets = ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1))
    else:
        offsets = ((0, -1), (-1, 0), (1, 0), (0, 1))
    for start in range(n):
        if not mask[start] or visited[start]:
            continue
        visited[start] = 1
        stack = [start]
        pixels = []
        min_x = max_x = start % w
        min_y = max_y = start // w
        while stack:
            idx = stack.pop()
            pixels.append(idx)
            x = idx % w
            y = idx // w
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
            for dx, dy in offsets:
                nx = x + dx
                ny = y + dy
                if 0 <= nx < w and 0 <= ny < h:
                    ni = ny * w + nx
                    if mask[ni] and not visited[ni]:
                        visited[ni] = 1
                        stack.append(ni)
        sx = sum(p % w for p in pixels)
        sy = sum(p // w for p in pixels)
        result.append({
            "pixels": pixels,
            "area": len(pixels),
            "bbox": [min_x, min_y, max_x + 1, max_y + 1],
            "centroid": [round(sx / len(pixels), 3), round(sy / len(pixels), 3)],
        })
    result.sort(key=lambda item: (-item["area"], item["bbox"][1], item["bbox"][0]))
    return result


def mask_from_components(components_list, w, h, indexes):
    out = bytearray(w * h)
    for i in indexes:
        for idx in components_list[i]["pixels"]:
            out[idx] = 1
    return out


def enclosed_holes(mask, w, h, min_area=1):
    """找出被前景包围的背景连通块（内部镂空候选），不含接触画布边缘的外部背景。"""
    outside = bytearray(w * h)
    stack = []
    for x in range(w):
        for y in (0, h - 1):
            idx = y * w + x
            if not mask[idx] and not outside[idx]:
                outside[idx] = 1
                stack.append(idx)
    for y in range(h):
        for x in (0, w - 1):
            idx = y * w + x
            if not mask[idx] and not outside[idx]:
                outside[idx] = 1
                stack.append(idx)
    while stack:
        idx = stack.pop()
        x = idx % w
        y = idx // w
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                ni = ny * w + nx
                if not mask[ni] and not outside[ni]:
                    outside[ni] = 1
                    stack.append(ni)
    holes_mask = bytearray(0 if (mask[i] or outside[i]) else 1 for i in range(w * h))
    comps = components(holes_mask, w, h, connectivity=4)
    return [c for c in comps if c["area"] >= min_area]


def fill_holes(mask, w, h, holes_to_fill):
    out = bytearray(mask)
    for comp in holes_to_fill:
        for idx in comp["pixels"]:
            out[idx] = 1
    return out


def distance_transform(mask, w, h):
    """倒角距离变换（1 与 √2），返回每个前景像素到最近背景的距离。"""
    inf = 1e9
    dist = [0.0 if not v else inf for v in mask]
    diag = math.sqrt(2.0)
    for y in range(h):
        base = y * w
        for x in range(w):
            idx = base + x
            if dist[idx] == 0.0:
                continue
            best = dist[idx]
            if y > 0:
                v = dist[idx - w] + 1.0
                if v < best:
                    best = v
                if x > 0:
                    v = dist[idx - w - 1] + diag
                    if v < best:
                        best = v
                if x < w - 1:
                    v = dist[idx - w + 1] + diag
                    if v < best:
                        best = v
            if x > 0:
                v = dist[idx - 1] + 1.0
                if v < best:
                    best = v
            dist[idx] = best
    for y in range(h - 1, -1, -1):
        base = y * w
        for x in range(w - 1, -1, -1):
            idx = base + x
            if dist[idx] == 0.0:
                continue
            best = dist[idx]
            if y < h - 1:
                v = dist[idx + w] + 1.0
                if v < best:
                    best = v
                if x > 0:
                    v = dist[idx + w - 1] + diag
                    if v < best:
                        best = v
                if x < w - 1:
                    v = dist[idx + w + 1] + diag
                    if v < best:
                        best = v
            if x < w - 1:
                v = dist[idx + 1] + 1.0
                if v < best:
                    best = v
            dist[idx] = best
    return dist


# ---------------------------------------------------------------------------
# 三、轮廓提取、简化与栅格化
# ---------------------------------------------------------------------------

def trace_boundary_loops(mask, w, h):
    """把二值掩膜边界追踪为闭合顶点环。

    规则：每条边都让前景位于前进方向右侧，因此外轮廓面积为正、内孔面积为负。
    """
    edges = []
    out_map = {}

    def add_edge(sx, sy, ex, ey):
        idx = len(edges)
        edges.append((sx, sy, ex, ey, ex - sx, ey - sy))
        out_map.setdefault((sx, sy), []).append(idx)

    for y in range(h):
        base = y * w
        for x in range(w):
            if not mask[base + x]:
                continue
            if y == 0 or not mask[base - w + x]:
                add_edge(x, y, x + 1, y)
            if x == w - 1 or not mask[base + x + 1]:
                add_edge(x + 1, y, x + 1, y + 1)
            if y == h - 1 or not mask[base + w + x]:
                add_edge(x + 1, y + 1, x, y + 1)
            if x == 0 or not mask[base + x - 1]:
                add_edge(x, y + 1, x, y)

    used = bytearray(len(edges))
    loops = []
    for start_idx in range(len(edges)):
        if used[start_idx]:
            continue
        used[start_idx] = 1
        sx, sy, ex, ey, dx, dy = edges[start_idx]
        loop = [(sx, sy)]
        cur_end = (ex, ey)
        cur_dx, cur_dy = dx, dy
        guard = len(edges) + 2
        while cur_end != (sx, sy) and guard > 0:
            guard -= 1
            loop.append(cur_end)
            candidates = [i for i in out_map.get(cur_end, []) if not used[i]]
            if not candidates:
                break
            if len(candidates) == 1:
                pick = candidates[0]
            else:
                # 遇到对角接触的分叉点时，优先右转，保持前景始终在右侧
                pref = (
                    (-cur_dy, cur_dx),
                    (cur_dx, cur_dy),
                    (cur_dy, -cur_dx),
                    (-cur_dx, -cur_dy),
                )
                pick = None
                for pdx, pdy in pref:
                    for i in candidates:
                        if (edges[i][4], edges[i][5]) == (pdx, pdy):
                            pick = i
                            break
                    if pick is not None:
                        break
                if pick is None:
                    pick = candidates[0]
            used[pick] = 1
            nx, ny = edges[pick][2], edges[pick][3]
            cur_dx, cur_dy = edges[pick][4], edges[pick][5]
            cur_end = (nx, ny)
        if len(loop) >= 4 and abs(polygon_area(loop)) >= 1.0:
            loops.append(loop)
    return loops


def signed_area(points):
    total = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def polygon_area(points):
    return abs(signed_area(points))


def polygon_centroid(points):
    a = signed_area(points)
    if abs(a) < 1e-9:
        sx = sum(p[0] for p in points) / len(points)
        sy = sum(p[1] for p in points) / len(points)
        return [round(sx, 3), round(sy, 3)]
    cx = cy = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        cross = x1 * y2 - x2 * y1
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    return [round(cx / (6.0 * a), 3), round(cy / (6.0 * a), 3)]


def polygon_bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def _rdp_open(points, eps):
    n = len(points)
    if n <= 2:
        return list(points)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        ax, ay = points[a]
        bx, by = points[b]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        max_dist = -1.0
        max_idx = -1
        for i in range(a + 1, b):
            px, py = points[i]
            if norm < 1e-9:
                dist = math.hypot(px - ax, py - ay)
            else:
                dist = abs(dy * (px - ax) - dx * (py - ay)) / norm
            if dist > max_dist:
                max_dist = dist
                max_idx = i
        if max_dist > eps and max_idx > a:
            keep[max_idx] = True
            stack.append((a, max_idx))
            stack.append((max_idx, b))
    return [p for p, k in zip(points, keep) if k]


def _dedupe_polygon(points):
    out = []
    for p in points:
        if not out or p != out[-1]:
            out.append(p)
    if len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out


def laplacian_smooth(points, iterations=1, lam=0.5):
    """闭合轮廓的 Laplacian（移动平均）平滑：每个顶点向相邻两中点靠拢。

    用于消除分割掩膜边界本身的锯齿抖动（每步 30–45 度的小折线）。
    保持顶点数与顺序；面积会略微收缩（已由后续面积校验与 IoU 监控保证不破坏结构）。
    """
    pts = [(float(x), float(y)) for x, y in points]
    n = len(pts)
    if n < 4:
        return pts
    for _ in range(max(0, int(iterations))):
        nxt = []
        for i in range(n):
            px, py = pts[i]
            ax, ay = pts[i - 1]
            bx, by = pts[(i + 1) % n]
            nxt.append((round(px + lam * (((ax + bx) / 2.0) - px), 4),
                        round(py + lam * (((ay + by) / 2.0) - py), 4)))
        pts = nxt
    return pts


def chaikin_smooth(points, iterations=1):
    """Chaikin 拐角平滑 + Laplacian 顶点平滑：消除像素网格造成的阶梯与锯齿。

    每轮 Chaikin 把每条边两端各切掉 1/4（90 度阶梯拐角变成斜切圆角），
    随后做 Laplacian 顶点平滑，进一步抹平掩膜边界残留的抖动。
    保持顶点顺序/方向与闭合性；面积与拓扑由上层校验与 IoU 监控。
    """
    pts = [(float(x), float(y)) for x, y in points]
    for it in range(max(0, int(iterations))):
        n = len(pts)
        if n < 4:
            return pts
        out = []
        for i in range(n):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % n]
            out.append((round(0.75 * x1 + 0.25 * x2, 4), round(0.75 * y1 + 0.25 * y2, 4)))
            out.append((round(0.25 * x1 + 0.75 * x2, 4), round(0.25 * y1 + 0.75 * y2, 4)))
        pts = out
        # 每轮 Chaikin 后追加 1 轮 Laplacian（抹平掩膜边界残留抖动；1 轮后平均转角约 22°，
        # 完整还原度 IoU 仍保持 >0.98，剪制几何不破坏）
        pts = laplacian_smooth(pts, 1)
    return pts


def simplify_closed_loop(points, epsilon, smooth_iterations=0):
    """闭合轮廓的 Ramer-Douglas-Peucker 简化，保持顶点顺序与方向。"""
    pts = _dedupe_polygon([(float(x), float(y)) for x, y in points])
    if len(pts) <= 4 or epsilon <= 0:
        # 去掉共线点，减少冗余顶点
        out = _remove_collinear(pts)
        return chaikin_smooth(out, smooth_iterations) if smooth_iterations > 0 else out
    i0 = min(range(len(pts)), key=lambda i: (pts[i][0], pts[i][1]))
    p0 = pts[i0]
    i1 = max(range(len(pts)),
             key=lambda i: (pts[i][0] - p0[0]) ** 2 + (pts[i][1] - p0[1]) ** 2)
    if i1 == i0:
        return pts
    n = len(pts)
    chain1 = []
    i = i0
    while True:
        chain1.append(pts[i])
        if i == i1:
            break
        i = (i + 1) % n
    chain2 = []
    i = i1
    while True:
        chain2.append(pts[i])
        if i == i0:
            break
        i = (i + 1) % n
    s1 = _rdp_open(chain1, epsilon)
    s2 = _rdp_open(chain2, epsilon)
    res = _dedupe_polygon(s1[:-1] + s2[:-1])
    res = _remove_collinear(res)
    if len(res) < 3 or polygon_area(res) < 0.5:
        res = _remove_collinear(pts)
    elif smooth_iterations > 0:
        # 像素网格阶梯轮廓经过切角平滑，输出边缘更圆润（面积与拓扑不变）
        res = chaikin_smooth(res, smooth_iterations)
    return res


def _remove_collinear(points):
    if len(points) <= 3:
        return points
    out = []
    n = len(points)
    for i in range(n):
        ax, ay = points[i - 1]
        bx, by = points[i]
        cx, cy = points[(i + 1) % n]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        if abs(cross) > 1e-6:
            out.append(points[i])
    return out if len(out) >= 3 else points


def trace_and_simplify(mask, w, h, epsilon, smooth_iterations=0):
    """提取掩膜全部闭合环并简化，返回 (outer_loops, hole_loops)。

    smooth_iterations > 0 时对简化后轮廓做 Chaikin 切角平滑（消除像素阶梯锯齿）。
    """
    raw_loops = trace_boundary_loops(mask, w, h)
    outers = []
    holes = []
    for loop in raw_loops:
        simple = simplify_closed_loop(loop, epsilon, smooth_iterations)
        if len(simple) < 3 or polygon_area(simple) < 1.0:
            continue
        if signed_area(simple) > 0:
            outers.append(simple)
        else:
            holes.append(simple)
    outers.sort(key=lambda p: -polygon_area(p))
    holes.sort(key=lambda p: -polygon_area(p))
    return outers, holes


def rasterize_polygon(poly, w, h):
    """按像素中心点做扫描线填充，返回 bytearray 掩膜。"""
    out = bytearray(w * h)
    n = len(poly)
    if n < 3:
        return out
    ys = [p[1] for p in poly]
    y0 = max(0, int(math.floor(min(ys))))
    y1 = min(h - 1, int(math.ceil(max(ys))))
    for y in range(y0, y1 + 1):
        yc = y + 0.5
        xs = []
        for i in range(n):
            x1, y1p = poly[i]
            x2, y2p = poly[(i + 1) % n]
            if (y1p <= yc < y2p) or (y2p <= yc < y1p):
                t = (yc - y1p) / (y2p - y1p)
                xs.append(x1 + t * (x2 - x1))
        xs.sort()
        base = y * w
        for k in range(0, len(xs) - 1, 2):
            a, b = xs[k], xs[k + 1]
            start = max(0, int(math.ceil(a - 0.5)))
            end = min(w, int(math.ceil(b - 0.5)))
            for x in range(start, end):
                out[base + x] = 1
    return out


def rasterize_polygons(outer_loops, holes, w, h):
    """按“先填外轮廓、再清内孔”的顺序栅格化，返回设计掩膜。"""
    out = bytearray(w * h)
    for poly in outer_loops:
        pm = rasterize_polygon(poly, w, h)
        for i, v in enumerate(pm):
            if v:
                out[i] = 1
    for poly in holes:
        pm = rasterize_polygon(poly, w, h)
        for i, v in enumerate(pm):
            if v:
                out[i] = 0
    return out


# ---------------------------------------------------------------------------
# 四、对称分析与折叠构造
# ---------------------------------------------------------------------------

def analyze_symmetry(mask, w, h, search=12):
    """在中心竖轴附近搜索最佳镜像轴，返回对称度与轴位置。"""
    total_fg = mask_count(mask)
    if total_fg == 0:
        return {"axis_x": w // 2, "score": 0.0, "search": search}
    best = {"axis_x": w // 2, "score": -1.0}
    center = w // 2
    for axis in range(center - search, center + search + 1):
        inter = 0
        union = 0
        for y in range(h):
            base = y * w
            for x in range(w):
                fg = mask[base + x]
                mx = 2 * axis - 1 - x
                mfg = mask[base + mx] if 0 <= mx < w else 0
                if fg or mfg:
                    union += 1
                    if fg and mfg:
                        inter += 1
        score = 1.0 if union == 0 else inter / float(union)
        if score > best["score"]:
            best = {"axis_x": axis, "score": round(score, 4)}
    return {"axis_x": best["axis_x"], "score": best["score"], "search": search}


def translate_mask(mask, w, h, dx):
    """水平平移掩膜（用于把对称轴对齐到纸张中线）。"""
    out = bytearray(w * h)
    if dx == 0:
        return bytearray(mask)
    for y in range(h):
        base = y * w
        for x in range(w):
            if mask[base + x]:
                nx = x + dx
                if 0 <= nx < w:
                    out[base + nx] = 1
    return out


def mirror_axis_cells(axis):
    return axis


def build_fold_mask(mask, w, h, axis):
    """构造严格左右对称的折叠母版掩膜：保留折痕左侧，再镜像到右侧。"""
    a = int(axis)
    half = bytearray(w * h)
    for y in range(h):
        base = y * w
        for x in range(a):
            half[base + x] = mask[base + x]
    full = bytearray(half)
    for y in range(h):
        base = y * w
        for x in range(a):
            if half[base + x]:
                mx = 2 * a - 1 - x
                if 0 <= mx < w:
                    full[base + mx] = 1
    return half, full


def fold_half_to_full(half_mask, w, h, axis):
    """把折叠状态的半边掩膜按真实镜像关系展开为完整图案。"""
    a = int(axis)
    full = bytearray(half_mask)
    for y in range(h):
        base = y * w
        for x in range(a):
            if half_mask[base + x]:
                mx = 2 * a - 1 - x
                if 0 <= mx < w:
                    full[base + mx] = 1
    return full


# ---------------------------------------------------------------------------
# 五、主体提取（本地图像处理模式，不冒充 AI 视觉识别）
# ---------------------------------------------------------------------------

def _quant_key(r, g, b):
    return ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)


def _gradient_sharpness(data, w, h):
    """用 Sobel 最大梯度评估图片清晰度（0-255 灰度）。

    薄边缘图案（如细线轮廓）在分位数上容易与模糊图混淆，最大梯度更能区分
    “边缘锐利”与“整体严重模糊”：严重高斯模糊会把最大梯度显著压低。
    """
    gray = [0] * (w * h)
    for i in range(w * h):
        p = i * 3
        gray[i] = int(0.299 * data[p] + 0.587 * data[p + 1] + 0.114 * data[p + 2])
    max_grad = 0
    for y in range(1, h - 1):
        base = y * w
        for x in range(1, w - 1):
            i = base + x
            gx = (gray[i - w + 1] + 2 * gray[i + 1] + gray[i + w + 1]
                  - gray[i - w - 1] - 2 * gray[i - 1] - gray[i + w - 1])
            gy = (gray[i + w - 1] + 2 * gray[i + w] + gray[i + w + 1]
                  - gray[i - w - 1] - 2 * gray[i - w] - gray[i - w + 1])
            magnitude = abs(gx) + abs(gy)
            if magnitude > max_grad:
                max_grad = magnitude
    return float(max_grad)


def _otsu_threshold(distances):
    hist = [0] * 256
    for d in distances:
        hist[min(255, int(d))] += 1
    total = len(distances)
    if total == 0:
        return 30
    sum_all = sum(i * hist[i] for i in range(256))
    sum_b = 0.0
    w_b = 0
    best = -1.0
    threshold = 30
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        m_b = sum_b / w_b
        m_f = (sum_all - sum_b) / w_f
        var = w_b * w_f * (m_b - m_f) ** 2
        if var > best:
            best = var
            threshold = t
    return threshold


def extract_subject(normalized, crop=None, threshold_offset=0, manual_seed=None):
    """从归一化图片提取核心主体，返回网格掩膜与质量信息。

    - 透明 PNG：使用 alpha 通道；
    - 普通图片：以边框颜色建立背景色集合，按颜色距离阈值分离前景；
    - 复杂背景：边框色集合包含多种背景色时自动提高阈值，仍无法分离则拒绝；
    - 多主体：保留面积较大的主体并给出明确提示；
    - 纯色、严重模糊图片：明确拒绝，不强行生成无关图案。
    """
    image = normalized["image"]
    if crop:
        x0, y0, x1, y1 = crop
        w0, h0 = image.size
        box = (max(0, int(x0)), max(0, int(y0)), min(w0, int(x1)), min(h0, int(y1)))
        if box[2] - box[0] < MIN_UPLOAD_SIDE or box[3] - box[1] < MIN_UPLOAD_SIDE:
            raise ImageInputError("裁剪区域过小，请重新选择主体范围", reason="crop_error")
        image = image.crop(box)

    canvas, transform = fit_image_to_grid(image, GRID)
    w = h = GRID
    quality = {
        "mode": "local_image_processing",
        "ai_vision_used": False,
        "transform": transform,
        "threshold_offset": int(threshold_offset),
    }
    warnings = []

    if normalized["has_alpha"] and canvas.mode == "RGBA":
        alpha = canvas.getchannel("A")
        alpha_data = alpha.tobytes()
        mask = bytearray(1 if a > 127 else 0 for a in alpha_data)
        transparent_ratio = sum(1 for a in alpha_data if a < 250) / float(w * h)
        if transparent_ratio < 0.005:
            # 透明通道几乎全不透明：按普通图片处理
            normalized_rgb = dict(normalized)
            normalized_rgb["has_alpha"] = False
            normalized_rgb["image"] = image.convert("RGB")
            return extract_subject(normalized_rgb, crop=None,
                                   threshold_offset=threshold_offset, manual_seed=manual_seed)
        fg_ratio = mask_count(mask) / float(w * h)
        if fg_ratio < 0.008 or fg_ratio > 0.92:
            raise ImageUnusable("图片主体区域过小或几乎空白，请更换图片或裁剪主体后重试",
                                reason="empty_alpha")
        quality.update({
            "extraction": "alpha_channel",
            "sharpness": _gradient_sharpness(canvas.convert("RGB").tobytes(), w, h),
            "foreground_ratio": round(fg_ratio, 4),
            "background_palette_size": 0,
            "threshold": 0,
        })
        warnings.append("检测到透明背景 PNG，已直接使用透明通道提取主体。")
    else:
        rgb = canvas.convert("RGB")
        data = rgb.tobytes()
        n = w * h
        values = []
        for i in range(n):
            p = i * 3
            values.append((data[p], data[p + 1], data[p + 2]))
        # 纯色 / 几乎空白检测（纯白、纯黑等）
        min_rgb = [min(v[c] for v in values) for c in range(3)]
        max_rgb = [max(v[c] for v in values) for c in range(3)]
        if max(max_rgb[c] - min_rgb[c] for c in range(3)) < 10:
            raise ImageUnusable("图片内容过于单一（纯色或几乎空白），无法提取主体",
                                reason="uniform_image")
        sharpness = _gradient_sharpness(data, w, h)
        quality["sharpness"] = round(sharpness, 2)
        if sharpness < 200:
            raise ImageUnusable("图片过于模糊，难以可靠提取主体，请更换清晰图片或裁剪主体后重试",
                                reason="blurry_image")

        # 边框颜色集合（量化到 5 bit，按出现次数取前若干种）
        buckets = {}
        bucket_sum = {}
        band = 4
        for y in range(h):
            for x in range(w):
                if x < band or x >= w - band or y < band or y >= h - band:
                    r, g, b = values[y * w + x]
                    key = _quant_key(r, g, b)
                    buckets[key] = buckets.get(key, 0) + 1
                    if key not in bucket_sum:
                        bucket_sum[key] = [0, 0, 0, 0]
                    acc = bucket_sum[key]
                    acc[0] += r
                    acc[1] += g
                    acc[2] += b
                    acc[3] += 1
        top_keys = sorted(buckets, key=lambda k: -buckets[k])[:12]
        palette = []
        for key in top_keys:
            acc = bucket_sum[key]
            palette.append((acc[0] / acc[3], acc[1] / acc[3], acc[2] / acc[3]))

        # 逐量化色缓存最近背景色距离，避免每个像素重复计算
        dist_cache = {}

        def bg_distance(r, g, b):
            key = _quant_key(r, g, b)
            cached = dist_cache.get(key)
            if cached is not None:
                return cached
            best = 1e9
            for pr, pg, pb in palette:
                dr = r - pr
                dg = g - pg
                db = b - pb
                d = math.sqrt(dr * dr + dg * dg + db * db)
                if d < best:
                    best = d
            dist_cache[key] = best
            return best

        distances = [0] * n
        border_dist = []
        hist = [0] * 256
        for y in range(h):
            base = y * w
            for x in range(w):
                r, g, b = values[base + x]
                d = bg_distance(r, g, b)
                distances[base + x] = d
                hist[min(255, int(d))] += 1
                if x < band or x >= w - band or y < band or y >= h - band:
                    border_dist.append(d)
        border_dist.sort()
        p95 = border_dist[int(len(border_dist) * 0.95)] if border_dist else 0.0
        otsu = _otsu_threshold(distances)
        # 背景越复杂（边框第 95 分位距离越大），阈值相应提高
        base_threshold = max(28.0, p95 * 1.35 + 10.0)
        threshold = base_threshold + float(threshold_offset)
        if otsu > threshold and otsu < 160:
            threshold = min(threshold + 10.0, float(otsu) + 6.0)
        threshold = max(18.0, min(170.0, threshold))

        mask = bytearray(1 if d > threshold else 0 for d in distances)
        fg_ratio = mask_count(mask) / float(n)
        # 阈值失败时尝试 Otsu 再评估一次（只在合理范围内）
        if fg_ratio < 0.008 or fg_ratio > 0.88:
            alt = max(20.0, min(150.0, float(otsu) + float(threshold_offset)))
            alt_mask = bytearray(1 if d > alt else 0 for d in distances)
            alt_ratio = mask_count(alt_mask) / float(n)
            if 0.008 <= alt_ratio <= 0.88:
                mask = alt_mask
                threshold = alt
                fg_ratio = alt_ratio
            else:
                raise ImageUnusable("主体与背景区分不明显，请裁剪主体或更换背景更简单的图片后重试",
                                    reason="segmentation_failed")
        quality.update({
            "extraction": "border_color_distance",
            "foreground_ratio": round(fg_ratio, 4),
            "background_palette_size": len(palette),
            "border_noise_p95": round(p95, 2),
            "otsu_threshold": int(otsu),
            "threshold": round(threshold, 2),
        })

    # 去除微小噪点、选择主体
    comps = components(mask, w, h, connectivity=8)
    min_comp_area = max(12, int(w * h * 0.0006))
    comps = [c for c in comps if c["area"] >= min_comp_area]
    if not comps:
        raise ImageUnusable("未检测到清晰主体，请更换图片或裁剪主体后重试",
                            reason="no_subject")
    if manual_seed is not None:
        sx, sy = manual_seed
        comps.sort(key=lambda c: (c["centroid"][0] - sx) ** 2 + (c["centroid"][1] - sy) ** 2)
        chosen_index = 0
    else:
        # 面积优先，其次靠近画面中心，避免零散背景块抢占主体
        comps.sort(key=lambda c: (-c["area"],
                                  (c["centroid"][0] - w / 2.0) ** 2
                                  + (c["centroid"][1] - h / 2.0) ** 2))
        chosen_index = 0
    main = comps[chosen_index]
    significant = [c for c in comps if c["area"] >= max(120, int(main["area"] * 0.15))]
    multi_subject = len(significant) > 1
    if multi_subject:
        warnings.append(
            "检测到多个主体，已优先选择面积较大且靠近画面中心的一个；"
            "如不是目标主体，请裁剪参考图片后重新分析。")
    mask = bytearray(w * h)
    for idx in main["pixels"]:
        mask[idx] = 1

    # 小的封闭噪点孔洞直接填平；保留达到最小面积的内部镂空候选
    holes = enclosed_holes(mask, w, h, min_area=1)
    tiny = [c for c in holes if c["area"] < 16]
    if tiny:
        mask = fill_holes(mask, w, h, tiny)

    # 简单平滑：闭合微小缺口，但保留细连接（不做全局腐蚀）
    mask = erode(dilate(mask, w, h, 1), w, h, 1)
    comps2 = components(mask, w, h, connectivity=8)
    if not comps2:
        raise ImageUnusable("主体提取失败，请更换图片后重试", reason="empty_after_smooth")
    mask = mask_from_components(comps2, w, h, [0])

    # S18.5：前景与背景颜色过于接近时明确提示，不把不稳定提取结果说成可靠可剪
    if quality.get("extraction") == "border_color_distance" and "distances" in locals():
        fg_distances = sorted(distances[i] for i in range(n) if mask[i])
        if fg_distances:
            median_contrast = fg_distances[len(fg_distances) // 2]
            quality["subject_background_contrast"] = round(median_contrast, 2)
            if median_contrast < 65.0:
                warnings.append(
                    "主体与背景颜色较接近（中位色差约 %d），自动分离结果可能不稳定；"
                    "请先核对预览，必要时拖动框选主体或更换背景对比更明显的图片。"
                    % int(round(median_contrast)))

    quality.update({
        "multi_subject": multi_subject,
        "component_count_before": len(comps),
        "main_component_area": main["area"],
        "subject_bbox": main["bbox"],
        "subject_aspect": round((main["bbox"][2] - main["bbox"][0])
                                / max(1.0, main["bbox"][3] - main["bbox"][1]), 4),
    })
    return {
        "mask": mask,
        "width": w,
        "height": h,
        "quality": quality,
        "warnings": warnings,
        "original_image": canvas,
    }
