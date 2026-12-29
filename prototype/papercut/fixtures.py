"""S18.1 隔离验证用的输入图片生成器（确定性、可复现）。

所有输入均为本项目为测试自行生成的图案或模拟场景，不涉及真实用户图片、
不调用外部服务、不包含未授权的非遗实物图片。文件名与类别如下：
- symmetric_butterfly：左右对称蝴蝶（含内部镂空，适合对折剪纸）
- asymmetric_bird：非对称小鸟（JPEG，适合单张剪纸）
- leaf_cutouts：带多级大小内部镂空的树叶（难度参数影响输出）
- thin_connection：两个大小不等叶瓣由细颈连接（细连接检测与修正）
- complex_background：复杂纹样背景 + 鱼形主体（背景分离）
- transparent_flower：透明背景 PNG 对称花朵（alpha 提取）
- 失败/异常样本：pure_white / pure_black / blurry / multi_subject / corrupted / tiny / oversized_pixels
"""
import io
import math
import random

from PIL import Image, ImageDraw, ImageFilter


def _paper_bg(size, base, seed=1, amp=4):
    """生成带轻微纸纹噪声的纯色背景（确定性）。"""
    small = random.Random(seed)
    grid = 80
    noise = Image.new("L", (grid, grid))
    px = noise.load()
    for y in range(grid):
        for x in range(grid):
            px[x, y] = 128 + small.randint(-amp, amp)
    noise = noise.resize((size, size), Image.Resampling.BILINEAR)
    return _apply_noise(Image.new("RGB", (size, size), base), noise)


def _deterministic_noise_image(size, seed=5):
    rnd = random.Random(seed)
    small = Image.new("L", (80, 80))
    px = small.load()
    for y in range(80):
        for x in range(80):
            px[x, y] = 128 + rnd.randint(-40, 40)
    return small.resize((size, size), Image.Resampling.BILINEAR)


def _apply_noise(bg, noise_l, amount=5):
    w, h = bg.size
    data = list(bg.getdata())
    n = noise_l.load()
    out = Image.new("RGB", (w, h))
    op = out.load()
    for y in range(h):
        for x in range(w):
            r, g, b = data[y * w + x]
            d = int((n[x, y] - 128) * amount / 32.0)
            op[x, y] = (max(0, min(255, r + d)), max(0, min(255, g + d)), max(0, min(255, b + d)))
    return out


def _new_layer(size):
    return Image.new("RGBA", (size, size), (0, 0, 0, 0))


def _scale_points(points, scale, offset=(0, 0)):
    return [((x * scale) + offset[0], (y * scale) + offset[1]) for x, y in points]


def _mirror(points, cx):
    return [(2 * cx - x, y) for x, y in points]


def _save_png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _save_jpg(img, quality=88):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def make_butterfly():
    """左右对称蝴蝶：朱砂红主体、米白纸底、两对内部镂空。"""
    size = 640
    bg = _paper_bg(size, (243, 236, 220), seed=11, amp=5)
    S = 2
    layer = _new_layer(size * S)
    d = ImageDraw.Draw(layer)
    color = (178, 58, 46, 255)
    cx = 320
    upper_left = [(318, 262), (262, 190), (180, 150), (105, 175), (88, 250),
                  (118, 315), (190, 350), (296, 350), (320, 330), (320, 280)]
    lower_left = [(316, 336), (230, 345), (168, 385), (135, 455), (160, 515),
                  (225, 530), (285, 490), (316, 445), (320, 380)]
    for poly in (upper_left, lower_left):
        d.polygon(_scale_points(poly, S), fill=color)
        d.polygon(_scale_points(_mirror(poly, cx), S), fill=color)
    # 身体与头部（压在折痕上，保证对折连接）
    d.ellipse([300 * S, 225 * S, 340 * S, 490 * S], fill=color)
    d.ellipse([296 * S, 185 * S, 344 * S, 233 * S], fill=color)
    # 触角
    for pts in (
        [(312, 198), (280, 145), (242, 128)],
        [(328, 198), (360, 145), (398, 128)],
    ):
        d.line(_scale_points(pts, S), fill=color, width=7 * S, joint="curve")
    # 内部镂空（透明，露出背景）
    for bbox in ([205, 205, 285, 285], [355, 205, 435, 285],
                 [205, 390, 255, 440], [385, 390, 435, 440]):
        d.ellipse([bbox[0] * S, bbox[1] * S, bbox[2] * S, bbox[3] * S], fill=(0, 0, 0, 0))
    layer = layer.resize((size, size), Image.Resampling.LANCZOS)
    img = Image.alpha_composite(bg.convert("RGBA"), layer).convert("RGB")
    return {
        "id": "symmetric_butterfly",
        "category": "左右对称 / 内部镂空 / 智能推荐对折",
        "filename": "symmetric_butterfly.png",
        "mime": "image/png",
        "data": _save_png(img),
        "difficulty": "intermediate",
        "method": "auto",
        "expected": {"method": "fold", "has_inner_cutouts": True},
    }


def make_bird():
    """非对称小鸟侧影（JPEG，渐变背景）。"""
    size = 640
    # 纵向渐变背景
    bg = Image.new("RGB", (size, size), (244, 239, 226))
    px = bg.load()
    for y in range(size):
        t = y / float(size - 1)
        r = int(246 - 10 * t)
        g = int(240 + 2 * t)
        b = int(228 + 8 * t)
        for x in range(size):
            px[x, y] = (r, g, b)
    bg = _apply_noise(bg, _deterministic_noise_image(size, seed=17), amount=2)
    S = 2
    layer = _new_layer(size * S)
    d = ImageDraw.Draw(layer)
    ink = (45, 54, 64, 255)
    polys = [
        [(250, 300), (315, 255), (390, 245), (455, 270), (492, 318), (470, 380),
         (420, 420), (330, 430), (260, 398), (228, 352)],
        [(196, 238), (130, 262), (196, 284)],
        [(455, 330), (580, 285), (612, 335), (565, 395), (468, 392)],
        [(300, 305), (375, 215), (455, 245), (468, 310), (390, 345), (322, 342)],
    ]
    for poly in polys:
        d.polygon(_scale_points(poly, S), fill=ink)
    d.ellipse([190 * S, 205 * S, 280 * S, 295 * S], fill=ink)
    # 眼睛镂空
    d.ellipse([224 * S, 234 * S, 252 * S, 262 * S], fill=(0, 0, 0, 0))
    layer = layer.resize((size, size), Image.Resampling.LANCZOS)
    img = Image.alpha_composite(bg.convert("RGBA"), layer).convert("RGB")
    return {
        "id": "asymmetric_bird",
        "category": "非对称小鸟 / JPEG / 单张剪纸",
        "filename": "asymmetric_bird.jpg",
        "mime": "image/jpeg",
        "data": _save_jpg(img, 88),
        "difficulty": "intermediate",
        "method": "auto",
        "expected": {"method": "single", "asymmetric": True},
    }


def make_leaf():
    """倾斜树叶：4 个不同大小的内部镂空，用于验证难度参数真实生效。"""
    size = 640
    bg = _paper_bg(size, (245, 239, 225), seed=23, amp=4)
    S = 2
    layer = _new_layer(size * S)
    d = ImageDraw.Draw(layer)
    color = (36, 108, 76, 255)
    angle = math.radians(-28)
    cx, cy = 328, 322

    def rot(x, y):
        return (cx + x * math.cos(angle) - y * math.sin(angle),
                cy + x * math.sin(angle) + y * math.cos(angle))

    outline_local = [(-190, 0), (-150, -48), (-85, -82), (-10, -96), (70, -86),
                     (135, -58), (190, 0), (135, 60), (70, 88), (-10, 96),
                     (-85, 84), (-150, 50)]
    outline = [rot(x, y) for x, y in outline_local]
    d.polygon(_scale_points(outline, S), fill=color)
    # 叶柄
    stem = [rot(-190, 0), rot(-238, 18)]
    d.line(_scale_points(stem, S), fill=color, width=7 * S)
    # 内部镂空：大 / 中 / 小 / 极小
    for (lx, ly), radius in (((60, 0), 32), ((-45, -25), 18),
                             ((-115, 20), 12), ((8, 38), 8)):
        hx, hy = rot(lx, ly)
        d.ellipse([(hx - radius) * S, (hy - radius) * S,
                   (hx + radius) * S, (hy + radius) * S], fill=(0, 0, 0, 0))
    layer = layer.resize((size, size), Image.Resampling.LANCZOS)
    img = Image.alpha_composite(bg.convert("RGBA"), layer).convert("RGB")
    return {
        "id": "leaf_cutouts",
        "category": "内部镂空分级 / 非对称树叶 / 难度参数验证",
        "filename": "leaf_cutouts.png",
        "mime": "image/png",
        "data": _save_png(img),
        "difficulty": "intermediate",
        "method": "single",
        "expected": {"difficulty_changes_holes": True},
    }


def make_thin_connection():
    """大小不等的两个叶瓣由一条细颈连接，用于验证细连接检测与补桥。"""
    size = 640
    bg = _paper_bg(size, (243, 237, 224), seed=31, amp=4)
    S = 2
    layer = _new_layer(size * S)
    d = ImageDraw.Draw(layer)
    color = (58, 84, 128, 255)
    # 细颈宽度约 5px（缩到 256 网格后约 2px）
    d.line(_scale_points([(275, 332), (385, 350)], S), fill=color, width=5 * S)
    d.ellipse([105 * S, 235 * S, 295 * S, 425 * S], fill=color)
    d.ellipse([365 * S, 285 * S, 495 * S, 415 * S], fill=color)
    layer = layer.resize((size, size), Image.Resampling.LANCZOS)
    img = Image.alpha_composite(bg.convert("RGBA"), layer).convert("RGB")
    return {
        "id": "thin_connection",
        "category": "细连接 / 非对称双叶瓣",
        "filename": "thin_connection.png",
        "mime": "image/png",
        "data": _save_png(img),
        "difficulty": "beginner",
        "method": "single",
        "expected": {"thin_links_before": True, "thin_links_after": False},
    }


def make_complex_background():
    """复杂纹样背景 + 鱼形主体（JPEG），验证背景分离与主体保持。"""
    size = 640
    bg = Image.new("RGB", (size, size), (226, 214, 190))
    d0 = ImageDraw.Draw(bg)
    palette = [(226, 214, 190), (205, 196, 172), (186, 200, 186),
               (218, 197, 178), (196, 188, 168)]
    # 斜向条纹
    for i in range(-size, size * 2, 46):
        d0.polygon([(i, 0), (i + 22, 0), (i + 22 - size, size), (i - size, size)],
                   fill=palette[(i // 46) % len(palette)])
    # 波浪带
    for k in range(6):
        pts = []
        for x in range(0, size + 1, 20):
            pts.append((x, 60 + k * 95 + int(24 * math.sin(x / 55.0 + k))))
        d0.line(pts, fill=palette[(k + 1) % len(palette)], width=9)
    # 斑点
    rnd = random.Random(47)
    for _ in range(130):
        x = rnd.randint(0, size)
        y = rnd.randint(0, size)
        r = rnd.randint(4, 13)
        d0.ellipse([x - r, y - r, x + r, y + r], fill=palette[rnd.randint(0, len(palette) - 1)])
    bg = _apply_noise(bg, _deterministic_noise_image(size, seed=53), amount=3)
    S = 2
    layer = _new_layer(size * S)
    d = ImageDraw.Draw(layer)
    teal = (22, 112, 134, 255)
    polys = [
        [(250, 300), (300, 240), (370, 215), (440, 225), (485, 265), (490, 320),
         (465, 375), (410, 415), (345, 425), (290, 400), (250, 350)],
        [(250, 315), (170, 250), (120, 290), (160, 355), (120, 420), (175, 450), (258, 380)],
        [(330, 220), (370, 160), (420, 175), (445, 225)],
        [(360, 340), (320, 405), (365, 430), (400, 370)],
    ]
    for poly in polys:
        d.polygon(_scale_points(poly, S), fill=teal)
    # 眼睛镂空
    d.ellipse([416 * S, 271 * S, 444 * S, 299 * S], fill=(0, 0, 0, 0))
    layer = layer.resize((size, size), Image.Resampling.LANCZOS)
    img = Image.alpha_composite(bg.convert("RGBA"), layer).convert("RGB")
    return {
        "id": "complex_background",
        "category": "复杂背景 / 鱼形主体 / JPEG",
        "filename": "complex_background.jpg",
        "mime": "image/jpeg",
        "data": _save_jpg(img, 87),
        "difficulty": "intermediate",
        "method": "auto",
        "expected": {"background_separated": True},
    }


def make_transparent_flower():
    """透明背景 PNG 的左右对称花朵，验证 alpha 通道提取。"""
    size = 640
    S = 2
    layer = _new_layer(size * S)
    d = ImageDraw.Draw(layer)
    color = (176, 56, 62, 255)
    # 6 个重叠圆形花瓣 + 中心圆盘，关于垂直轴对称，保证整体相连
    for (cx, cy, r) in ((320, 165, 70), (228, 252, 56), (412, 252, 56),
                        (238, 382, 56), (402, 382, 56), (320, 455, 68),
                        (320, 320, 96)):
        d.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], fill=color)
    d.ellipse([(320 - 34) * S, (320 - 34) * S, (320 + 34) * S, (320 + 34) * S],
              fill=(0, 0, 0, 0))
    layer = layer.resize((size, size), Image.Resampling.LANCZOS)
    return {
        "id": "transparent_flower",
        "category": "透明背景 PNG / 对称花朵 / alpha 提取",
        "filename": "transparent_flower.png",
        "mime": "image/png",
        "data": _save_png(layer),
        "difficulty": "beginner",
        "method": "auto",
        "expected": {"method": "fold", "alpha_extraction": True},
    }


def make_failures():
    """可预期无法可靠处理的图片，用于验证拒绝行为与提示。"""
    cases = []
    # 纯白
    white = Image.new("RGB", (320, 320), (255, 255, 255))
    cases.append({
        "id": "pure_white", "category": "纯白图片", "filename": "pure_white.png",
        "mime": "image/png", "data": _save_png(white),
        "expected_error": "uniform_image",
    })
    # 纯黑
    black = Image.new("RGB", (320, 320), (0, 0, 0))
    cases.append({
        "id": "pure_black", "category": "纯黑图片", "filename": "pure_black.png",
        "mime": "image/png", "data": _save_png(black),
        "expected_error": "uniform_image",
    })
    # 严重模糊
    blur_bg = _paper_bg(640, (244, 238, 225), seed=71, amp=3)
    blur_layer = _new_layer(640)
    bd = ImageDraw.Draw(blur_layer)
    bd.ellipse([190, 210, 450, 430], fill=(60, 70, 84, 255))
    blur_img = Image.alpha_composite(blur_bg.convert("RGBA"), blur_layer).convert("RGB")
    blur_img = blur_img.filter(ImageFilter.GaussianBlur(14))
    cases.append({
        "id": "blurry", "category": "模糊图片", "filename": "blurry.png",
        "mime": "image/png", "data": _save_png(blur_img),
        "expected_error": "blurry_image",
    })
    # 多主体（应保留一个并给出提示）
    multi_bg = _paper_bg(640, (243, 236, 222), seed=73, amp=3)
    ml = _new_layer(640)
    md = ImageDraw.Draw(ml)
    md.ellipse([70, 220, 270, 420], fill=(170, 58, 48, 255))
    md.polygon([(455, 230), (520, 320), (490, 430), (420, 430), (390, 320)],
               fill=(60, 90, 130, 255))
    multi_img = Image.alpha_composite(multi_bg.convert("RGBA"), ml).convert("RGB")
    cases.append({
        "id": "multi_subject", "category": "多个主体", "filename": "multi_subject.png",
        "mime": "image/png", "data": _save_png(multi_img),
        "expected_error": None,
        "expected_warning": "多主体",
    })
    # 损坏图片
    cases.append({
        "id": "corrupted", "category": "损坏图片", "filename": "corrupted.png",
        "mime": "image/png", "data": b"not a real png file \x00\x01\x02",
        "expected_error": "decode_error",
    })
    # 尺寸过小
    tiny = Image.new("RGB", (8, 8), (200, 50, 40))
    cases.append({
        "id": "tiny", "category": "尺寸小于最小值", "filename": "tiny.png",
        "mime": "image/png", "data": _save_png(tiny),
        "expected_error": "size_error",
    })
    # 超过字节上限（构造 5MB+ 的伪 PNG 头，先触发大小检查）
    cases.append({
        "id": "oversized_bytes", "category": "超过 5MB 文件上限", "filename": "oversized.png",
        "mime": "image/png", "data": b"\x89PNG\r\n\x1a\n" + b"0" * (5 * 1024 * 1024 + 8),
        "expected_error": "size_error",
    })
    # 像素数超过 2500 万（压缩后体积很小）
    huge = Image.new("L", (6200, 4200), 255)
    cases.append({
        "id": "oversized_pixels", "category": "像素总数超过 2500 万",
        "filename": "oversized_pixels.png", "mime": "image/png",
        "data": _save_png(huge), "expected_error": "size_error",
    })
    return cases


def main_cases():
    return [
        make_butterfly(),
        make_bird(),
        make_leaf(),
        make_thin_connection(),
        make_complex_background(),
        make_transparent_flower(),
    ]


def all_cases():
    return main_cases() + make_failures()
