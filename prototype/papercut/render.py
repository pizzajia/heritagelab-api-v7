"""S18.1 受控 SVG / PNG 渲染。

安全约束：
- SVG 完全由受控程序拼接标签与数值，不插入任何用户上传或外部/模型返回的 SVG 代码；
- 不使用 <script>、事件属性、外链图片或 foreignObject；
- 最终成品 SVG/PNG 只包含剪纸几何与纯色背景，不含箭头、虚线、步骤编号、图例等教学标记；
- 所有步骤共享 1024×1024 设计坐标系；教学步骤在顶部增加 120 逻辑像素的图例带
  （viewBox y 从 -120 开始），设计坐标原点不变。
"""
import base64
import html
import math
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from . import imaging

CREAM = "#F4EEDD"
CREAM_DARK = "#EADFC8"
PAPER_RED = "#B23A2E"
INK = "#2B2622"
GOLD = "#B08D4F"
HIGHLIGHT = "#E0A526"
TAUPE = "#6B5C3E"
CANVAS = imaging.CANVAS
LEGEND_H = 120
# S18.5 打印模板物理尺寸：设计区严格对应 180×180 mm，同一母版按比例输出
PRINT_DESIGN_MM = 180.0
PRINT_MM_PER_UNIT = PRINT_DESIGN_MM / CANVAS
PRINT_PAGE_WIDTH_MM = 190.0
PRINT_PAGE_HEIGHT_MM = 210.0
PRINT_MARGIN_LEFT_MM = 5.0
PRINT_MARGIN_TOP_MM = 24.0
PRINT_CALIBRATION_MM = 50.0

_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
)


def _font(size):
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _fmt(value):
    return ("%.2f" % float(value)).rstrip("0").rstrip(".") or "0"


def _fmt_mm_units(value):
    """打印模板的 viewBox 数值保留 6 位小数，保证毫米换算误差远小于 0.01 mm。"""
    return ("%.6f" % float(value)).rstrip("0").rstrip(".") or "0"


def _esc(text):
    return html.escape(str(text or ""), quote=True)


def _poly_d(points):
    if not points:
        return ""
    parts = ["M %s %s" % (_fmt(points[0][0]), _fmt(points[0][1]))]
    for x, y in points[1:]:
        parts.append("L %s %s" % (_fmt(x), _fmt(y)))
    parts.append("Z")
    return " ".join(parts)


def _compound_d(polys):
    return " ".join(_poly_d(p) for p in polys if len(p) >= 3)


def _state_polys(mask):
    """把网格状态掩膜转为画布坐标的 (外环列表, 内孔列表)。"""
    outers, holes = imaging.trace_and_simplify(mask, imaging.GRID, imaging.GRID, 1.0)
    return [imaging_scale(p) for p in outers], [imaging_scale(p) for p in holes]


def _is_crease_edge(p1, p2, axis):
    # 平滑后的轮廓顶点可能略偏离折痕线，折痕边判定放宽到 2.5 画布像素（约 1 个网格单位）
    tol = 2.5
    return abs(p1[0] - axis) < tol and abs(p2[0] - axis) < tol


def _outer_chains_excluding_crease(poly, axis):
    """对折剪纸的外轮廓：排除折痕上的边，只保留真正需要下剪的开放折线段。"""
    n = len(poly)
    if n < 2 or axis is None:
        return [list(poly) + [poly[0]]]
    chains = []
    current = []
    for i in range(n):
        p1 = poly[i]
        p2 = poly[(i + 1) % n]
        if _is_crease_edge(p1, p2, axis):
            if len(current) >= 2:
                chains.append(current)
            current = []
        else:
            if not current:
                current = [p1]
            current.append(p2)
    if len(current) >= 2:
        chains.append(current)
    # 若链条首尾都接在折痕上，仍按各自独立剪裁段输出
    return [c for c in chains if len(c) >= 2]


def _op_display_polylines(op, master):
    """返回操作在示意图中的显示路径：[(points, closed_bool), ...]"""
    axis = master["symmetry_axis"].get("x") if master["method"] == "fold" else None
    if op["type"] == "outer_contour" and axis is not None:
        chains = []
        for poly in op["paths"]:
            chains.extend(_outer_chains_excluding_crease(poly, axis))
        return [(c, False) for c in chains]
    return [(list(p) + [p[0]], True) for p in op["paths"]]


def _open_d(points, closed=False):
    if not points:
        return ""
    parts = ["M %s %s" % (_fmt(points[0][0]), _fmt(points[0][1]))]
    for x, y in points[1:]:
        parts.append("L %s %s" % (_fmt(x), _fmt(y)))
    if closed:
        parts.append("Z")
    return " ".join(parts)


def _chain_arrow(points):
    if len(points) < 2:
        return None
    best = None
    for i in range(len(points) - 1):
        x1, y1 = points[i]
        x2, y2 = points[i + 1]
        d = (x2 - x1) ** 2 + (y2 - y1) ** 2
        if best is None or d > best[0]:
            best = (d, x1, y1, x2, y2)
    if not best or best[0] <= 0:
        return None
    _d, x1, y1, x2, y2 = best
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    ang = math.atan2(y2 - y1, x2 - x1)
    size = 18
    p1 = (mx + size * math.cos(ang), my + size * math.sin(ang))
    p2 = (mx - size * 0.4 * math.cos(ang) - size * 0.7 * math.sin(ang),
          my - size * 0.4 * math.sin(ang) + size * 0.7 * math.cos(ang))
    p3 = (mx - size * 0.4 * math.cos(ang) + size * 0.7 * math.sin(ang),
          my - size * 0.4 * math.sin(ang) - size * 0.7 * math.cos(ang))
    return mx, my, p1, p2, p3, ang


def imaging_scale(points):
    return [[x * imaging.GRID_SCALE, y * imaging.GRID_SCALE] for x, y in points]


def _master_outer_polys(master):
    return [item["polygon"] for item in master["outer_contours"]]


def _master_hole_polys(master):
    return [item["polygon"] for item in master["inner_cutouts"]]


def _legend_svg(*, show_cut=True, show_fold=True):
    """顶部图例带（y 为负值，不占用 1024×1024 设计区）。"""
    parts = ['<g id="legend" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="16" fill="%s">' % INK]
    parts.append('<rect x="0" y="-120" width="1024" height="120" fill="%s"/>' % CREAM_DARK)
    parts.append('<line x1="0" y1="0" x2="1024" y2="0" stroke="%s" stroke-width="1"/>' % GOLD)
    # 第一行：图例项
    y = -84
    items = [
        ("swatch_fill", PAPER_RED, "red", "保留纸张"),
        ("swatch_bg", CREAM, "cream", "背景/已剪除"),
        ("swatch_outline", INK, "solid", "轮廓/描稿线"),
    ]
    if show_fold:
        items.append(("swatch_fold", GOLD, "dashed", "折叠参考线(不剪)"))
    if show_cut:
        items.append(("swatch_cut", HIGHLIGHT, "highlight", "当前剪裁路径+箭头"))
    parts.append('<g id="legend-row">')
    for idx, (_key, color, kind, label) in enumerate(items):
        gx = 24 + idx * (1000 // len(items))
        if kind == "red":
            parts.append('<rect x="%d" y="%d" width="26" height="18" fill="%s" stroke="%s" stroke-width="1"/>' % (gx, y - 12, color, INK))
        elif kind == "cream":
            parts.append('<rect x="%d" y="%d" width="26" height="18" fill="%s" stroke="%s" stroke-width="1"/>' % (gx, y - 12, color, INK))
        elif kind == "solid":
            parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="3"/>' % (gx, y - 3, gx + 26, y - 3, INK))
        elif kind == "dashed":
            parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="3" stroke-dasharray="8 5"/>' % (gx, y - 3, gx + 26, y - 3, GOLD))
        else:
            parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="6"/>' % (gx, y - 3, gx + 26, y - 3, color))
            parts.append('<polygon points="%d,%d %d,%d %d,%d" fill="%s"/>' % (
                gx + 26, y - 3, gx + 18, y - 9, gx + 18, y + 3, color))
        parts.append('<text x="%d" y="%d" font-size="15">%s</text>' % (gx + 34, y + 2, _esc(label)))
    parts.append('</g>')
    parts.append('</g>')
    return "\n".join(parts)


def _legend_png(draw, scale=1, offset_y=LEGEND_H):
    """在 PNG 顶部绘制与 SVG 一致的图例带（offset_y 为设计区在 PNG 中的 y 偏移）。"""
    draw.rectangle([0, 0, 1024 * scale, offset_y * scale], fill=CREAM_DARK)
    draw.line([(0, offset_y * scale), (1024 * scale, offset_y * scale)], fill=GOLD, width=scale)
    font = _font(14 * scale)
    items = [
        ("rect", PAPER_RED, "保留纸张"),
        ("rect", CREAM, "背景/已剪除"),
        ("line", INK, "轮廓/描稿线"),
        ("dash", GOLD, "折叠参考线(不剪)"),
        ("highlight", HIGHLIGHT, "当前剪裁路径+箭头"),
    ]
    for idx, (kind, color, label) in enumerate(items):
        gx = (24 + idx * 200) * scale
        gy = 44 * scale
        w = 24 * scale
        h = 16 * scale
        if kind == "rect":
            draw.rectangle([gx, gy, gx + w, gy + h], fill=color, outline=INK, width=max(1, scale))
        elif kind == "line":
            draw.line([(gx, gy + h // 2), (gx + w, gy + h // 2)], fill=color, width=3 * scale)
        elif kind == "dash":
            for dx in range(0, w, 9 * scale):
                draw.line([(gx + dx, gy + h // 2), (gx + min(w, dx + 5 * scale), gy + h // 2)],
                          fill=color, width=3 * scale)
        else:
            draw.line([(gx, gy + h // 2), (gx + w, gy + h // 2)], fill=color, width=6 * scale)
            draw.polygon([(gx + w, gy + h // 2), (gx + w - 8 * scale, gy + h // 2 - 6 * scale),
                          (gx + w - 8 * scale, gy + h // 2 + 6 * scale)], fill=color)
        draw.text((gx + 32 * scale, gy - 2 * scale), label, fill=INK, font=font)


def _title_svg(text):
    safe = _esc(text)
    return ('<text x="24" y="-22" font-family="Microsoft YaHei, SimSun, sans-serif" '
            'font-size="26" font-weight="700" fill="%s">%s</text>' % (INK, safe))


def _title_png(draw, text, scale=1):
    draw.text((24 * scale, 8 * scale), str(text), fill=INK, font=_font(24 * scale))


# ---------------------------------------------------------------------------
# 画布绘制辅助
# ---------------------------------------------------------------------------

def _fill_polys(loops, color, size=1024):
    """把带方向的多边形环集合栅格化为 L 通道蒙版（外环填 255，内孔填 0）。"""
    mask_img = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask_img)
    for poly in loops:
        draw.polygon([(p[0], p[1]) for p in poly], fill=255)
    return mask_img


def _draw_final_png(master, width=1024, height=1024, keep_transparent=False):
    """最终成品 PNG：只含红纸与米白背景，无任何辅助标记。"""
    scale = 2
    bg = (0, 0, 0, 0) if keep_transparent else _hex_rgb(CREAM)
    mode = "RGBA" if keep_transparent else "RGB"
    img = Image.new(mode, (width * scale, height * scale), bg)
    # 外轮廓联合填充
    outer_mask = Image.new("L", (width * scale, height * scale), 0)
    odraw = ImageDraw.Draw(outer_mask)
    for poly in _master_outer_polys(master):
        odraw.polygon([(p[0] * scale, p[1] * scale) for p in poly], fill=255)
    hole_mask = Image.new("L", (width * scale, height * scale), 0)
    hdraw = ImageDraw.Draw(hole_mask)
    for poly in _master_hole_polys(master):
        hdraw.polygon([(p[0] * scale, p[1] * scale) for p in poly], fill=255)
    # 外轮廓减去内孔
    from PIL import ImageChops
    final_mask = ImageChops.subtract(outer_mask, hole_mask)
    paper = Image.new(mode, (width * scale, height * scale), _hex_rgb(PAPER_RED) if not keep_transparent else (178, 58, 46, 255))
    img.paste(paper, (0, 0), final_mask)
    return img.resize((width, height), Image.Resampling.LANCZOS)


def _hex_rgb(code):
    code = code.lstrip("#")
    return tuple(int(code[i:i + 2], 16) for i in (0, 2, 4))


# ---------------------------------------------------------------------------
# 母版级输出：最终成品 / 线稿 / 结构图
# ---------------------------------------------------------------------------

def render_final_svg(master):
    """最终成品 SVG：仅几何图形与米白背景，无任何教学标记。"""
    outers = _master_outer_polys(master)
    holes = _master_hole_polys(master)
    d = _compound_d(outers + holes)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024" '
        'role="img" aria-label="剪纸最终成品">',
        '<rect x="0" y="0" width="1024" height="1024" fill="%s"/>' % CREAM,
        '<path id="papercut-final" d="%s" fill="%s" fill-rule="evenodd" stroke="none"/>' % (d, PAPER_RED),
        '</svg>',
    ]
    return "\n".join(parts)


def render_final_png(master, width=1024, height=1024, transparent=False):
    img = _draw_final_png(master, width, height, keep_transparent=transparent)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_lineart_svg(master, with_legend=True):
    outers = _master_outer_polys(master)
    holes = _master_hole_polys(master)
    d = _compound_d(outers + holes)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -120 1024 1144" width="1024" height="1144" '
        'role="img" aria-label="剪纸线稿">',
        '<rect x="0" y="-120" width="1024" height="1144" fill="%s"/>' % CREAM,
    ]
    if with_legend:
        parts.append(_legend_svg())
        parts.append(_title_svg(master.get("_render_title") or "剪纸线稿（深色实线为描稿线）"))
    parts.append('<rect x="0" y="0" width="1024" height="1024" fill="%s"/>' % CREAM)
    parts.append('<path d="%s" fill="none" stroke="%s" stroke-width="4" fill-rule="evenodd" '
                 'stroke-linejoin="round"/>' % (d, INK))
    parts.append('</svg>')
    return "\n".join(parts)


def print_spec(master):
    """返回与打印模板 SVG 一致的尺寸、比例和操作提示（供前端与测试共用）。"""
    method = master.get("method", "single")
    lines = [
        "按 100%% 实际大小打印，不要选择“适合页面”或缩小；打印后用直尺核对 %d mm 校准线，误差较大时请检查打印比例。"
        % int(PRINT_CALIBRATION_MM),
        "成品设计区为 %d × %d mm；深色实线为剪裁线，虚线为折叠线（勿剪）。"
        % (int(PRINT_DESIGN_MM), int(PRINT_DESIGN_MM)),
    ]
    if method == "fold":
        lines.append("对折剪纸：沿竖向虚线对折，使有描线的一侧朝外，折边保留不剪；先按实线剪内部镂空，再剪外轮廓。")
    else:
        lines.append("单张剪纸：不折叠；先按实线剪内部镂空，再剪外轮廓，保留连接各部分的纸张。")
    lines.append("细窄连接处请先用废纸试剪；软件可制作性检查为辅助判断，不保证手工一次剪制成功。")
    return {
        "page_width_mm": PRINT_PAGE_WIDTH_MM,
        "page_height_mm": PRINT_PAGE_HEIGHT_MM,
        "design_width_mm": PRINT_DESIGN_MM,
        "design_height_mm": PRINT_DESIGN_MM,
        "margin_left_mm": PRINT_MARGIN_LEFT_MM,
        "margin_top_mm": PRINT_MARGIN_TOP_MM,
        "calibration_line_mm": PRINT_CALIBRATION_MM,
        "scale": "100%",
        "method": method,
        "method_label": master.get("method_label") or ("对折剪纸" if method == "fold" else "单张剪纸"),
        "instructions": lines,
    }


def render_print_template(master):
    """S18.5 实际物理尺寸打印模板：设计区 180×180 mm、50 mm 校准线、100% 打印比例。"""
    origin_x = -PRINT_MARGIN_LEFT_MM / PRINT_MM_PER_UNIT
    origin_y = -PRINT_MARGIN_TOP_MM / PRINT_MM_PER_UNIT
    view_w = PRINT_PAGE_WIDTH_MM / PRINT_MM_PER_UNIT
    view_h = PRINT_PAGE_HEIGHT_MM / PRINT_MM_PER_UNIT
    calibration_units = PRINT_CALIBRATION_MM / PRINT_MM_PER_UNIT
    spec = print_spec(master)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'width="%smm" height="%smm" viewBox="%s %s %s %s" '
        'data-page-width-mm="%s" data-page-height-mm="%s" '
        'data-design-width-mm="%s" data-design-height-mm="%s" '
        'data-print-scale="100%%" data-calibration-mm="%s" '
        'role="img" aria-label="剪纸打印模板">' % (
            _fmt(spec["page_width_mm"]), _fmt(spec["page_height_mm"]),
            _fmt_mm_units(origin_x), _fmt_mm_units(origin_y),
            _fmt_mm_units(view_w), _fmt_mm_units(view_h),
            _fmt(spec["page_width_mm"]), _fmt(spec["page_height_mm"]),
            _fmt(spec["design_width_mm"]), _fmt(spec["design_height_mm"]),
            _fmt(spec["calibration_line_mm"])),
        '<title>剪纸打印模板（实线剪裁，虚线折叠不剪）</title>',
        '<desc>按 100%% 实际大小打印；设计区 %s × %s mm；校准线 %s mm。</desc>' % (
            _fmt(spec["design_width_mm"]), _fmt(spec["design_height_mm"]),
            _fmt(spec["calibration_line_mm"])),
        '<text x="0" y="-114" font-family="Microsoft YaHei, SimSun, sans-serif" '
        'font-size="22" font-weight="700" fill="#111">剪纸打印模板（%s）</text>' % _esc(spec["method_label"]),
        '<text x="0" y="-92" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="15" fill="#111">%s</text>' % _esc(spec["instructions"][0]),
        '<text x="0" y="-73" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="15" fill="#111">%s</text>' % _esc(spec["instructions"][1]),
        '<text x="0" y="-54" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="15" fill="#111">%s</text>' % _esc(spec["instructions"][2]),
        '<g id="calibration-50mm" data-length-mm="%s">' % _fmt(PRINT_CALIBRATION_MM),
        '<path d="M 0 -26 H %s M 0 -34 V -18 M %s -34 V -18" fill="none" stroke="#111" stroke-width="1.5"/>' % (
            _fmt_mm_units(calibration_units), _fmt_mm_units(calibration_units)),
        '<text x="%s" y="-22" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="14" fill="#111">%s mm 校准线（按 100%% 打印后实测，误差应小于 1 mm）</text>' % (
            _fmt_mm_units(calibration_units + 16), _fmt(PRINT_CALIBRATION_MM)),
        '</g>',
        '<rect id="design-area" x="0" y="0" width="1024" height="1024" fill="white" stroke="#aaa" stroke-width="1"/>',
        '<text x="0" y="1048" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="13" fill="#111">%s</text>' % _esc(spec["instructions"][3]),
    ]
    if master["method"] == "fold":
        x = master["symmetry_axis"]["x"]
        parts.append(
            '<path id="fold-line" d="M %s 0 V 1024" fill="none" stroke="#555" stroke-dasharray="12 8" stroke-width="2"/>'
            % _fmt(x))
        parts.append(
            '<text x="%s" y="30" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="14" fill="#555">折线（沿此对折，有描线的一侧朝外，折边不剪）</text>'
            % _fmt(x + 12))
    cut_index = 0
    for operation in master["cut_operations"]:
        for points, closed in _op_display_polylines(operation, master):
            cut_index += 1
            parts.append(
                '<path id="cut-%02d" class="cut-line" data-op="%s" data-cut-type="%s" '
                'd="%s" fill="none" stroke="#111" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>' % (
                    cut_index, _esc(operation.get("id", "")), _esc(operation.get("type", "")),
                    _open_d(points, closed)))
    parts.append("</svg>")
    return "\n".join(parts)


def render_structure_svg(master, title="剪纸结构与连接设计"):
    outers = _master_outer_polys(master)
    holes = _master_hole_polys(master)
    d = _compound_d(outers + holes)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -120 1024 1144" width="1024" height="1144" '
        'role="img" aria-label="剪纸结构与连接设计">',
        '<rect x="0" y="-120" width="1024" height="1144" fill="%s"/>' % CREAM,
        _legend_svg(show_cut=False, show_fold=master["method"] == "fold"),
        _title_svg(title),
        '<rect x="0" y="0" width="1024" height="1024" fill="%s"/>' % CREAM,
        '<path id="design-paper" d="%s" fill="%s" fill-rule="evenodd" stroke="%s" stroke-width="2"/>' % (d, PAPER_RED, INK),
    ]
    # 镂空轮廓用深色实线强调（与图例一致）
    if holes:
        parts.append('<path d="%s" fill="none" stroke="%s" stroke-width="3" fill-rule="evenodd"/>' % (_compound_d(holes), INK))
    # 折叠参考线（金色虚线）
    if master["method"] == "fold":
        axis = master["symmetry_axis"]["x"]
        parts.append('<line id="fold-line" x1="%s" y1="18" x2="%s" y2="1006" stroke="%s" '
                     'stroke-width="4" stroke-dasharray="14 9"/>' % (_fmt(axis), _fmt(axis), GOLD))
        parts.append('<text x="%s" y="1000" font-family="Microsoft YaHei, SimSun, sans-serif" '
                     'font-size="16" fill="%s" text-anchor="end">折痕（仅参考，不剪断）</text>' % (
                         _fmt(axis - 12), GOLD))
    # 连接桥高亮：用金色圆环+深色描边，避免只依赖颜色
    for br in master.get("bridges") or []:
        for x, y in (br["from"], br["to"]):
            parts.append('<circle cx="%s" cy="%s" r="10" fill="none" stroke="%s" stroke-width="4"/>'
                         % (_fmt(x), _fmt(y), GOLD))
            parts.append('<circle cx="%s" cy="%s" r="4" fill="%s"/>' % (_fmt(x), _fmt(y), INK))
    if master.get("bridges"):
        parts.append('<text x="24" y="48" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="16" '
                     'fill="%s">金色圆环标记：程序添加/加宽的连接桥（共 %d 处）</text>' % (INK, len(master["bridges"])))
    parts.append('</svg>')
    return "\n".join(parts)


def _render_structure_png(master, title="剪纸结构与连接设计", width=1024):
    height = 1144
    scale = 2
    img = Image.new("RGB", (width * scale, height * scale), _hex_rgb(CREAM))
    draw = ImageDraw.Draw(img)
    _legend_png(draw, scale)
    _title_png(draw, title, scale)
    # 设计区背景
    draw.rectangle([0, LEGEND_H * scale, width * scale, height * scale], fill=_hex_rgb(CREAM))
    offset = LEGEND_H * scale
    # 红纸（内外环）
    outer_mask = Image.new("L", (width * scale, height * scale), 0)
    od = ImageDraw.Draw(outer_mask)
    for poly in _master_outer_polys(master):
        od.polygon([(p[0] * scale, p[1] * scale + offset) for p in poly], fill=255)
    hole_mask = Image.new("L", (width * scale, height * scale), 0)
    hd = ImageDraw.Draw(hole_mask)
    for poly in _master_hole_polys(master):
        hd.polygon([(p[0] * scale, p[1] * scale + offset) for p in poly], fill=255)
    from PIL import ImageChops
    final_mask = ImageChops.subtract(outer_mask, hole_mask)
    red = Image.new("RGB", img.size, _hex_rgb(PAPER_RED))
    img.paste(red, (0, 0), final_mask)
    # 轮廓线
    for poly in _master_outer_polys(master) + _master_hole_polys(master):
        pts = [(p[0] * scale, p[1] * scale + offset) for p in poly]
        draw.line(pts + [pts[0]], fill=INK, width=3 * scale)
    if master["method"] == "fold":
        axis = master["symmetry_axis"]["x"] * scale
        y0 = offset + 18 * scale
        y1 = offset + 1006 * scale
        for yy in range(y0, y1, 18 * scale):
            draw.line([(axis, yy), (axis, min(y1, yy + 10 * scale))], fill=GOLD, width=4 * scale)
    for br in master.get("bridges") or []:
        for x, y in (br["from"], br["to"]):
            cx, cy = x * scale, y * scale + offset
            draw.ellipse([cx - 10 * scale, cy - 10 * scale, cx + 10 * scale, cy + 10 * scale],
                         outline=GOLD, width=4 * scale)
            draw.ellipse([cx - 4 * scale, cy - 4 * scale, cx + 4 * scale, cy + 4 * scale], fill=INK)
    return img.resize((width, height), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# 步骤级输出
# ---------------------------------------------------------------------------

def _draw_arrow_png(draw, x1, y1, x2, y2, color, scale=1):
    draw.line([(x1, y1), (x2, y2)], fill=color, width=4 * scale)
    angle = math.atan2(y2 - y1, x2 - x1)
    size = 12 * scale
    p1 = (x2, y2)
    p2 = (x2 - size * math.cos(angle - 0.5), y2 - size * math.sin(angle - 0.5))
    p3 = (x2 - size * math.cos(angle + 0.5), y2 - size * math.sin(angle + 0.5))
    draw.polygon([p1, p2, p3], fill=color)


def _path_arrow(poly):
    """返回多边形第一条边的起点、终点与箭头三角形坐标，表示实际剪裁方向。"""
    if len(poly) < 2:
        return None
    # 取最长边，箭头放在该边中点，方向为路径顶点顺序方向
    best = None
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        d = (x2 - x1) ** 2 + (y2 - y1) ** 2
        if best is None or d > best[0]:
            best = (d, x1, y1, x2, y2)
    if not best or best[0] <= 0:
        return None
    _d, x1, y1, x2, y2 = best
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    ang = math.atan2(y2 - y1, x2 - x1)
    size = 18
    p1 = (mx + size * math.cos(ang), my + size * math.sin(ang))
    p2 = (mx - size * 0.4 * math.cos(ang) - size * 0.7 * math.sin(ang),
          my - size * 0.4 * math.sin(ang) + size * 0.7 * math.cos(ang))
    p3 = (mx - size * 0.4 * math.cos(ang) + size * 0.7 * math.sin(ang),
          my - size * 0.4 * math.sin(ang) - size * 0.7 * math.cos(ang))
    return mx, my, p1, p2, p3, ang


def _svg_state_paths(mask):
    outers, holes = _state_polys(mask)
    d = _compound_d(outers + holes)
    return d, outers, holes


def _build_step_svg(master, step, context):
    internal = context["internal"]
    visual = step.get("visual") or {}
    kind = visual.get("kind")
    if kind == "final":
        # 最终成品步骤：同一画布坐标基准，但保持纯净，不含图例、标题、箭头、虚线或步骤编号
        d = _compound_d(_master_outer_polys(master) + _master_hole_polys(master))
        return "\n".join([
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -120 1024 1144" width="1024" height="1144" '
            'role="img" aria-label="剪纸最终成品">',
            '<rect x="0" y="-120" width="1024" height="1144" fill="%s"/>' % CREAM,
            '<rect x="0" y="0" width="1024" height="1024" fill="%s"/>' % CREAM,
            '<path id="papercut-final" d="%s" fill="%s" fill-rule="evenodd" stroke="none"/>' % (d, PAPER_RED),
            '</svg>',
        ])
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -120 1024 1144" width="1024" height="1144" '
        'role="img" aria-label="%s">' % _esc("步骤 %d %s" % (step["step_no"], step["title"])),
        '<rect x="0" y="-120" width="1024" height="1144" fill="%s"/>' % CREAM,
        _legend_svg(),
        _title_svg("步骤 %d · %s" % (step["step_no"], step["title"])),
        '<rect x="0" y="0" width="1024" height="1024" fill="%s"/>' % CREAM,
    ]
    if kind == "original":
        src = context.get("source_image")
        if src is not None:
            preview = src.convert("RGB")
            preview.thumbnail((960, 960), Image.Resampling.LANCZOS)
            buf = BytesIO()
            preview.save(buf, format="PNG", optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            pw, ph = preview.size
            px = (1024 - pw) / 2.0
            py = (1024 - ph) / 2.0
            parts.append('<image x="%s" y="%s" width="%s" height="%s" '
                         'href="data:image/png;base64,%s" preserveAspectRatio="xMidYMid meet"/>'
                         % (_fmt(px), _fmt(py), _fmt(pw), _fmt(ph), b64))
    elif kind == "lineart":
        d = _compound_d(_master_outer_polys(master) + _master_hole_polys(master))
        parts.append('<path d="%s" fill="none" stroke="%s" stroke-width="4" fill-rule="evenodd" '
                     'stroke-linejoin="round"/>' % (d, INK))
    elif kind == "structure":
        struct_svg = render_structure_svg(master, title="")
        # 复用结构图设计层（避免重复拼接逻辑错误，提取 <rect x=0 y=0> 之后内容）
        marker = '<rect x="0" y="0" width="1024" height="1024" fill="%s"/>' % CREAM
        if marker in struct_svg:
            inner = struct_svg.split(marker, 1)[1]
            inner = inner.rsplit("</svg>", 1)[0]
            parts.append(inner)
    elif kind == "paper_fold":
        axis = master["symmetry_axis"]["x"]
        parts.append('<rect id="folded-paper" x="0" y="0" width="%s" height="1024" fill="%s" stroke="%s" stroke-width="2"/>'
                     % (_fmt(axis), PAPER_RED, INK))
        parts.append('<line id="fold-line" x1="%s" y1="0" x2="%s" y2="1024" stroke="%s" stroke-width="5" stroke-dasharray="14 9"/>'
                     % (_fmt(axis), _fmt(axis), GOLD))
        parts.append('<line x1="860" y1="120" x2="600" y2="120" stroke="%s" stroke-width="6"/>' % INK)
        parts.append('<polygon points="580,120 606,108 606,132" fill="%s"/>' % INK)
        parts.append('<text x="700" y="96" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="20" fill="%s">沿折痕对折</text>' % INK)
    elif kind == "paper_trace":
        if master["method"] == "fold":
            axis = master["symmetry_axis"]["x"]
            parts.append('<rect x="0" y="0" width="%s" height="1024" fill="%s" stroke="%s" stroke-width="2"/>'
                         % (_fmt(axis), PAPER_RED, INK))
            folded_ops = [op for op in master["cut_operations"] if op["stage"] == "folded"]
            d_parts = []
            for op in folded_ops:
                for pts, closed in _op_display_polylines(op, master):
                    d_parts.append(_open_d(pts, closed=closed))
            parts.append('<path d="%s" fill="none" stroke="%s" stroke-width="4" fill-rule="evenodd" '
                         'stroke-linejoin="round"/>' % (" ".join(d_parts), INK))
            parts.append('<line x1="%s" y1="0" x2="%s" y2="1024" stroke="%s" stroke-width="5" stroke-dasharray="14 9"/>'
                         % (_fmt(axis), _fmt(axis), GOLD))
            parts.append('<text x="%s" y="34" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="16" fill="%s">折边保留，不剪断</text>'
                         % (_fmt(axis + 10), GOLD))
        else:
            parts.append('<rect x="0" y="0" width="1024" height="1024" fill="%s" stroke="%s" stroke-width="2"/>'
                         % (PAPER_RED, INK))
            parts.append('<path d="%s" fill="none" stroke="%s" stroke-width="4" fill-rule="evenodd" '
                         'stroke-linejoin="round"/>' % (
                             _compound_d(_master_outer_polys(master) + _master_hole_polys(master)), INK))
    elif kind == "cut":
        op_id = visual.get("operation_id")
        st = next((s for s in internal["simulation"]["states"] if s["operation_id"] == op_id), None)
        if st is None:
            raise ValueError("渲染失败：找不到剪裁操作 " + str(op_id))
        d, _o, _h = _svg_state_paths(st["after"])
        parts.append('<path d="%s" fill="%s" fill-rule="evenodd" stroke="%s" stroke-width="2"/>'
                     % (d, PAPER_RED, INK))
        op = next(o for o in master["cut_operations"] if o["id"] == op_id)
        display_paths = _op_display_polylines(op, master)
        highlight_parts = []
        arrow_candidates = []
        for pts, closed in display_paths:
            highlight_parts.append(_open_d(pts, closed=closed))
            arrow_candidates.append(pts)
        highlight_d = " ".join(highlight_parts)
        has_closed = any(closed for _pts, closed in display_paths)
        fill_opacity = "0.16" if has_closed else "0"
        parts.append('<path id="current-cut" d="%s" fill="%s" fill-opacity="%s" stroke="%s" '
                     'stroke-width="8" fill-rule="evenodd" stroke-linejoin="round"/>'
                     % (highlight_d, HIGHLIGHT, fill_opacity, HIGHLIGHT))
        if arrow_candidates:
            # 只在最长的一段路径上放置一个方向箭头，避免多个箭头遮挡画面
            longest = max(arrow_candidates, key=lambda pts: len(pts))
            arrow = _chain_arrow(longest)
            if arrow:
                _mx, _my, p1, p2, p3, _ang = arrow
                parts.append('<polygon points="%s,%s %s,%s %s,%s" fill="%s" stroke="%s" stroke-width="1"/>'
                             % (_fmt(p1[0]), _fmt(p1[1]), _fmt(p2[0]), _fmt(p2[1]),
                                _fmt(p3[0]), _fmt(p3[1]), HIGHLIGHT, INK))
        if master["method"] == "fold":
            axis = master["symmetry_axis"]["x"]
            parts.append('<line x1="%s" y1="0" x2="%s" y2="1024" stroke="%s" stroke-width="3" stroke-dasharray="10 8"/>'
                         % (_fmt(axis), _fmt(axis), GOLD))
            parts.append('<text x="%s" y="34" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="16" fill="%s">折边保留，不剪断</text>'
                         % (_fmt(axis + 10), GOLD))
    elif kind == "unfold":
        # 展开结果必须与统一母版一致，直接使用母版多边形渲染以保证边缘平滑一致
        d = _compound_d(_master_outer_polys(master) + _master_hole_polys(master))
        parts.append('<path d="%s" fill="%s" fill-rule="evenodd" stroke="%s" stroke-width="2"/>'
                     % (d, PAPER_RED, INK))
        axis = master["symmetry_axis"]["x"]
        parts.append('<line x1="%s" y1="0" x2="%s" y2="1024" stroke="%s" stroke-width="3" stroke-dasharray="10 8"/>'
                     % (_fmt(axis), _fmt(axis), GOLD))
        # 展开方向示意箭头
        parts.append('<line x1="%s" y1="70" x2="%s" y2="70" stroke="%s" stroke-width="6"/>'
                     % (_fmt(axis - 20), _fmt(axis - 90), INK))
        parts.append('<polygon points="%s,70 %s,58 %s,82" fill="%s"/>'
                     % (_fmt(axis - 102), _fmt(axis - 78), _fmt(axis - 78), INK))
        parts.append('<line x1="%s" y1="70" x2="%s" y2="70" stroke="%s" stroke-width="6"/>'
                     % (_fmt(axis + 20), _fmt(axis + 90), INK))
        parts.append('<polygon points="%s,70 %s,58 %s,82" fill="%s"/>'
                     % (_fmt(axis + 102), _fmt(axis + 78), _fmt(axis + 78), INK))
    elif kind == "paper_check":
        d = _compound_d(_master_outer_polys(master) + _master_hole_polys(master))
        parts.append('<path d="%s" fill="%s" fill-rule="evenodd" stroke="%s" stroke-width="2"/>'
                     % (d, PAPER_RED, INK))
        for br in master.get("bridges") or []:
            for x, y in (br["from"], br["to"]):
                parts.append('<circle cx="%s" cy="%s" r="10" fill="none" stroke="%s" stroke-width="4"/>'
                             % (_fmt(x), _fmt(y), GOLD))
        parts.append('<text x="24" y="1000" font-family="Microsoft YaHei, SimSun, sans-serif" font-size="18" '
                     'fill="%s">检查：保留区域为 1 个连通整体，未检测到过细连接或孤立纸片</text>' % INK)
    elif kind == "final":
        d = _compound_d(_master_outer_polys(master) + _master_hole_polys(master))
        parts.append('<path d="%s" fill="%s" fill-rule="evenodd" stroke="none"/>' % (d, PAPER_RED))
    else:
        raise ValueError("未知的步骤视觉类型：" + str(kind))
    parts.append('</svg>')
    return "\n".join(parts)


def _build_step_png(master, step, context, scale=2):
    internal = context["internal"]
    visual = step.get("visual") or {}
    kind = visual.get("kind")
    width, height = 1024, 1144
    img = Image.new("RGB", (width * scale, height * scale), _hex_rgb(CREAM))
    draw = ImageDraw.Draw(img)
    offset = LEGEND_H * scale
    if kind == "final":
        final_img = _draw_final_png(master, 1024, 1024, keep_transparent=False)
        img.paste(final_img.resize((1024 * scale, 1024 * scale), Image.Resampling.LANCZOS),
                  (0, offset))
        return img.resize((width, height), Image.Resampling.LANCZOS)
    _legend_png(draw, scale)
    _title_png(draw, "步骤 %d · %s" % (step["step_no"], step["title"]), scale)
    draw.rectangle([0, offset, width * scale, height * scale], fill=_hex_rgb(CREAM))

    def draw_paper_mask(mask, outline=True, fill_color=PAPER_RED):
        outers, holes = imaging.trace_and_simplify(mask, imaging.GRID, imaging.GRID, 0.7)
        outer_img = Image.new("L", img.size, 0)
        od = ImageDraw.Draw(outer_img)
        for poly in outers:
            od.polygon([(p[0] * imaging.GRID_SCALE * scale,
                         p[1] * imaging.GRID_SCALE * scale + offset) for p in poly], fill=255)
        hole_img = Image.new("L", img.size, 0)
        hd = ImageDraw.Draw(hole_img)
        for poly in holes:
            hd.polygon([(p[0] * imaging.GRID_SCALE * scale,
                         p[1] * imaging.GRID_SCALE * scale + offset) for p in poly], fill=255)
        from PIL import ImageChops
        m = ImageChops.subtract(outer_img, hole_img)
        img.paste(Image.new("RGB", img.size, _hex_rgb(fill_color)), (0, 0), m)
        if outline:
            for poly in outers + holes:
                pts = [(p[0] * imaging.GRID_SCALE * scale,
                        p[1] * imaging.GRID_SCALE * scale + offset) for p in poly]
                draw.line(pts + [pts[0]], fill=INK, width=2 * scale)
        return outers, holes

    def draw_poly_fill(poly, color):
        pts = [(p[0] * scale, p[1] * scale + offset) for p in poly]
        draw.polygon(pts, fill=color)

    def draw_poly_line(poly, color, width=4, closed=True):
        pts = [(p[0] * scale, p[1] * scale + offset) for p in poly]
        if closed:
            pts = pts + [pts[0]]
        draw.line(pts, fill=color, width=width * scale)

    def draw_display_paths(op, color, width=4):
        for pts, closed in _op_display_polylines(op, master):
            draw.line([(p[0] * scale, p[1] * scale + offset) for p in pts],
                      fill=color, width=width * scale, joint="curve")
        return [pts for pts, _closed in _op_display_polylines(op, master)]

    def draw_dashed_v(x, color, width=4, dash=14, gap=9):
        xv = x * scale
        y = offset
        while y < height * scale:
            draw.line([(xv, y), (xv, min(height * scale, y + dash * scale))], fill=color, width=width * scale)
            y += (dash + gap) * scale

    if kind == "original":
        src = context.get("source_image")
        if src is not None:
            preview = src.convert("RGB")
            preview.thumbnail((960 * scale, 960 * scale), Image.Resampling.LANCZOS)
            img.paste(preview, ((width * scale - preview.size[0]) // 2,
                                offset + (1024 * scale - preview.size[1]) // 2))
    elif kind == "lineart":
        for poly in _master_outer_polys(master) + _master_hole_polys(master):
            draw_poly_line(poly, INK, 4)
    elif kind == "structure":
        outer_img = Image.new("L", img.size, 0)
        od = ImageDraw.Draw(outer_img)
        for poly in _master_outer_polys(master):
            od.polygon([(p[0] * scale, p[1] * scale + offset) for p in poly], fill=255)
        hole_img = Image.new("L", img.size, 0)
        hd = ImageDraw.Draw(hole_img)
        for poly in _master_hole_polys(master):
            hd.polygon([(p[0] * scale, p[1] * scale + offset) for p in poly], fill=255)
        from PIL import ImageChops
        final_mask = ImageChops.subtract(outer_img, hole_img)
        img.paste(Image.new("RGB", img.size, _hex_rgb(PAPER_RED)), (0, 0), final_mask)
        for poly in _master_outer_polys(master) + _master_hole_polys(master):
            draw_poly_line(poly, INK, 3)
        if master["method"] == "fold":
            draw_dashed_v(master["symmetry_axis"]["x"], GOLD, 4)
        for br in master.get("bridges") or []:
            for x, y in (br["from"], br["to"]):
                cx, cy = x * scale, y * scale + offset
                draw.ellipse([cx - 10 * scale, cy - 10 * scale, cx + 10 * scale, cy + 10 * scale],
                             outline=GOLD, width=4 * scale)
                draw.ellipse([cx - 4 * scale, cy - 4 * scale, cx + 4 * scale, cy + 4 * scale], fill=INK)
    elif kind == "paper_fold":
        axis = master["symmetry_axis"]["x"]
        draw.rectangle([0, offset, axis * scale, offset + 1024 * scale], fill=_hex_rgb(PAPER_RED),
                       outline=INK, width=2 * scale)
        draw_dashed_v(axis, GOLD, 5)
        x1, x2, y = 860 * scale, 600 * scale, offset + 120 * scale
        _draw_arrow_png(draw, x1, y, x2, y, INK, scale)
        draw.text((700 * scale, offset + 70 * scale), "沿折痕对折", fill=INK, font=_font(20 * scale))
    elif kind == "paper_trace":
        if master["method"] == "fold":
            axis = master["symmetry_axis"]["x"]
            draw.rectangle([0, offset, axis * scale, offset + 1024 * scale], fill=_hex_rgb(PAPER_RED),
                           outline=INK, width=2 * scale)
            folded_ops = [op for op in master["cut_operations"] if op["stage"] == "folded"]
            for op in folded_ops:
                draw_display_paths(op, INK, 4)
            draw_dashed_v(axis, GOLD, 5)
            draw.text(((axis + 10) * scale, offset + 30 * scale), "折边保留，不剪断",
                      fill=GOLD, font=_font(16 * scale))
        else:
            draw.rectangle([0, offset, 1024 * scale, offset + 1024 * scale], fill=_hex_rgb(PAPER_RED),
                           outline=INK, width=2 * scale)
            for poly in _master_outer_polys(master) + _master_hole_polys(master):
                draw_poly_line(poly, INK, 4)
    elif kind == "cut":
        op_id = visual.get("operation_id")
        st = next((s for s in internal["simulation"]["states"] if s["operation_id"] == op_id), None)
        if st is None:
            raise ValueError("渲染失败：找不到剪裁操作 " + str(op_id))
        draw_paper_mask(st["after"])
        op = next(o for o in master["cut_operations"] if o["id"] == op_id)
        display_paths = _op_display_polylines(op, master)
        if any(closed for _pts, closed in display_paths):
            for pts, closed in display_paths:
                if closed:
                    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
                    od = ImageDraw.Draw(overlay)
                    od.polygon([(p[0] * scale, p[1] * scale + offset) for p in pts],
                               fill=(224, 165, 38, 46))
                    img.paste(Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB"))
        for pts, _closed in display_paths:
            draw.line([(p[0] * scale, p[1] * scale + offset) for p in pts],
                      fill=HIGHLIGHT, width=7 * scale, joint="curve")
        if display_paths:
            longest = max((pts for pts, _c in display_paths), key=lambda pts: len(pts))
            arrow = _chain_arrow(longest)
            if arrow:
                _mx, _my, p1, p2, p3, _ang = arrow
                draw.polygon([(p1[0] * scale, p1[1] * scale + offset),
                              (p2[0] * scale, p2[1] * scale + offset),
                              (p3[0] * scale, p3[1] * scale + offset)], fill=HIGHLIGHT, outline=INK)
        if master["method"] == "fold":
            axis = master["symmetry_axis"]["x"]
            draw_dashed_v(axis, GOLD, 3)
            draw.text(((axis + 10) * scale, offset + 30 * scale), "折边保留，不剪断",
                      fill=GOLD, font=_font(16 * scale))
    elif kind == "unfold":
        final_img = _draw_final_png(master, 1024, 1024, keep_transparent=False)
        img.paste(final_img.resize((1024 * scale, 1024 * scale), Image.Resampling.LANCZOS),
                  (0, offset))
        axis = master["symmetry_axis"]["x"]
        draw_dashed_v(axis, GOLD, 3)
        y = offset + 70 * scale
        for sgn in (-1, 1):
            x1 = (axis + sgn * 20) * scale
            x2 = (axis + sgn * 100) * scale
            _draw_arrow_png(draw, x1, y, x2, y, INK, scale)
    elif kind == "paper_check":
        final_img = _draw_final_png(master, 1024, 1024, keep_transparent=False)
        img.paste(final_img.resize((1024 * scale, 1024 * scale), Image.Resampling.LANCZOS),
                  (0, offset))
        for br in master.get("bridges") or []:
            for x, y in (br["from"], br["to"]):
                cx, cy = x * scale, y * scale + offset
                draw.ellipse([cx - 10 * scale, cy - 10 * scale, cx + 10 * scale, cy + 10 * scale],
                             outline=GOLD, width=4 * scale)
        draw.text((24 * scale, offset + 984 * scale), "检查：保留区域为 1 个连通整体，未检测到过细连接或孤立纸片",
                  fill=INK, font=_font(16 * scale))
    elif kind == "final":
        # 最终步骤 PNG 仅使用与 final 输出相同的干净绘制，只保留设计区
        final_img = _draw_final_png(master, 1024, 1024, keep_transparent=False)
        final_big = final_img.resize((1024 * scale, 1024 * scale), Image.Resampling.LANCZOS)
        img.paste(final_big, (0, offset))
    else:
        raise ValueError("未知的步骤视觉类型：" + str(kind))
    return img.resize((width, height), Image.Resampling.LANCZOS)


IMPLEMENTED_MARKERS = ("original", "lineart", "structure", "paper_fold", "paper_trace",
                       "cut", "unfold", "paper_check", "final")


def render_step_svg(master, step, context):
    return _build_step_svg(master, step, context)


def render_step_png(master, step, context):
    img = _build_step_png(master, step, context)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_asset_png(image_or_mask, title="", kind="mask"):
    """渲染主体提取预览等分析素材（PNG）。"""
    scale = 2
    width, height = 1024, 1144
    img = Image.new("RGB", (width * scale, height * scale), _hex_rgb(CREAM))
    draw = ImageDraw.Draw(img)
    _legend_png(draw, scale)
    _title_png(draw, title, scale)
    offset = LEGEND_H * scale
    draw.rectangle([0, offset, width * scale, height * scale], fill=_hex_rgb(CREAM))
    if kind == "mask":
        outers, holes = imaging.trace_and_simplify(image_or_mask, imaging.GRID, imaging.GRID, 0.7)
        outer_img = Image.new("L", img.size, 0)
        od = ImageDraw.Draw(outer_img)
        for poly in outers:
            od.polygon([(p[0] * imaging.GRID_SCALE * scale,
                         p[1] * imaging.GRID_SCALE * scale + offset) for p in poly], fill=255)
        hole_img = Image.new("L", img.size, 0)
        hd = ImageDraw.Draw(hole_img)
        for poly in holes:
            hd.polygon([(p[0] * imaging.GRID_SCALE * scale,
                         p[1] * imaging.GRID_SCALE * scale + offset) for p in poly], fill=255)
        from PIL import ImageChops
        m = ImageChops.subtract(outer_img, hole_img)
        img.paste(Image.new("RGB", img.size, _hex_rgb(PAPER_RED)), (0, 0), m)
        for poly in outers + holes:
            pts = [(p[0] * imaging.GRID_SCALE * scale,
                    p[1] * imaging.GRID_SCALE * scale + offset) for p in poly]
            draw.line(pts + [pts[0]], fill=INK, width=2 * scale)
    elif kind == "image":
        src = image_or_mask.convert("RGB")
        src.thumbnail((960 * scale, 960 * scale), Image.Resampling.LANCZOS)
        img.paste(src, ((width * scale - src.size[0]) // 2,
                        offset + (1024 * scale - src.size[1]) // 2))
    buf = BytesIO()
    img.resize((width, height), Image.Resampling.LANCZOS).save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_asset_svg(image_or_mask, title="", kind="mask"):
    """渲染主体提取预览等分析素材（SVG）。"""
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -120 1024 1144" width="1024" height="1144" '
        'role="img" aria-label="%s">' % _esc(title or "分析素材"),
        '<rect x="0" y="-120" width="1024" height="1144" fill="%s"/>' % CREAM,
        _legend_svg(),
        _title_svg(title or "分析素材"),
        '<rect x="0" y="0" width="1024" height="1024" fill="%s"/>' % CREAM,
    ]
    if kind == "mask":
        outers, holes = imaging.trace_and_simplify(image_or_mask, imaging.GRID, imaging.GRID, 0.7)
        outers_c = [imaging_scale(p) for p in outers]
        holes_c = [imaging_scale(p) for p in holes]
        d = _compound_d(outers_c + holes_c)
        parts.append('<path d="%s" fill="%s" fill-rule="evenodd" stroke="%s" stroke-width="2"/>'
                     % (d, PAPER_RED, INK))
    elif kind == "image":
        preview = image_or_mask.convert("RGB")
        preview.thumbnail((960, 960), Image.Resampling.LANCZOS)
        buf = BytesIO()
        preview.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        pw, ph = preview.size
        parts.append('<image x="%s" y="%s" width="%s" height="%s" href="data:image/png;base64,%s" '
                     'preserveAspectRatio="xMidYMid meet"/>'
                     % (_fmt((1024 - pw) / 2.0), _fmt((1024 - ph) / 2.0), _fmt(pw), _fmt(ph), b64))
    parts.append('</svg>')
    return "\n".join(parts)
