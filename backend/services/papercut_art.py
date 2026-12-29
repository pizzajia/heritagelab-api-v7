"""Original vector motifs fitted to silhouette geometry. No remote SVG or fonts."""
import math

import cv2
import numpy as np
import resvg_py

from prototype.papercut.render import _compound_d

PAPER = "#fff9e9"
RED = "#b91e24"
INK = "#281735"
DYES = """
<radialGradient id="peony"><stop stop-color="#ffdb56"/><stop offset=".48" stop-color="#fa572f"/><stop offset="1" stop-color="#bd0841"/></radialGradient>
<radialGradient id="jade"><stop stop-color="#b6df78"/><stop offset=".6" stop-color="#00a491"/><stop offset="1" stop-color="#155574"/></radialGradient>
<linearGradient id="blue" x2="0" y2="1"><stop stop-color="#13569d"/><stop offset=".52" stop-color="#182c60"/><stop offset="1" stop-color="#55154c"/></linearGradient>
<linearGradient id="fire" x2="0" y2="1"><stop stop-color="#ffce42"/><stop offset=".56" stop-color="#f76423"/><stop offset="1" stop-color="#bb1744"/></linearGradient>"""


def path(d, color=PAPER, extra=""):
    return f'<path d="{d}" fill="{color}" {extra}/>'


def circle(x, y, radius, color=PAPER):
    return f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{color}"/>'


def repeat(shape, count, offset=0):
    return "".join(f'<g transform="rotate({offset+i*360/count:.2f})">{shape}</g>'
                   for i in range(count))


def flower(dyed, fine, style):
    """Two layers of staggered petals and radial stamens in a radius-100 disc."""
    if style == "ansai":
        petal = path("M-7 -35 Q-62 -94 0 -97 Q62 -94 7 -35 Q0 -73 -7 -35")
        return repeat(petal, 6 if fine else 5) + circle(0, 0, 26) + circle(0, 0, 14, RED)
    if style == "yueqing":
        lattice = "".join(path(f"M0 -{r} L{r*.29} -{r*.64} L0 -{r*.28} L-{r*.29} -{r*.64} Z",
                               "none", f'stroke="{PAPER}" stroke-width="1.6"')
                          for r in range(38, 100, 6 if fine else 10))
        return repeat(lattice, 7) + circle(0, 0, 7)
    if style == "zhangpu":
        plume = "".join(path(f"M0 -{i} Q30 -{i+5} 30 -{i+27} Q25 -{i+11} 0 -{i}")
                        for i in range(15, 71, 6 if fine else 10))
        return repeat(plume, 7) + circle(0, 0, 10)
    if style == "guangling":
        petal = path("M0 -15 Q-33 -61 0 -99 Q33 -61 0 -15", "#f74379",
                     f'stroke="{PAPER}" stroke-width="2"')
        petal += path("M0 -30 Q-14 -58 0 -85 Q14 -58 0 -30", "#ffdc45")
        return repeat(petal, 10 if fine else 7) + repeat(circle(0,-26,8,"#15dbc6"), 8) + circle(0,0,16)
    if style == "foshan":
        bead = circle(0, -91, 6, "#702911") + circle(-1, -93, 4, "#ffe4a3")
        petal = path("M0 -12 Q-50 -61 0 -79 Q50 -61 0 -12", "#007d79",
                     'stroke="#ffcf71" stroke-width="5"')
        return (repeat(bead, 36 if fine else 24) + repeat(petal, 6)
                + repeat(circle(0,-53,7,"#ffd998"), 6) + circle(0,0,19,"#ee3725"))
    n = (8 if fine else 6) if dyed else (12 if fine else 9)
    if dyed:
        outer = path("M0 -29 C-42 -65 -29 -100 -10 -93 Q0 -87 10 -93 C29 -100 42 -65 0 -29",
                     "url(#fire)", f'stroke="{INK}" stroke-width="3"')
        outer += path("M-5 -44 Q-23 -66 -11 -83 Q-16 -64 -5 -44")
        outer += path("M1 -49 Q4 -76 15 -81 Z", "#a51444")
        inner = path("M0 -13 C-36 -44 -7 -69 0 -54 C7 -69 36 -44 0 -13",
                     "#eb2941", f'stroke="{INK}" stroke-width="2.4"')
        inner += path("M0 -26 Q-7 -45 0 -49 Q7 -45 0 -26")
        return (repeat(outer, n) + repeat(inner, n, 180/n) + circle(0, 0, 20, INK)
                + repeat(circle(0, -13, 3.6, "#ffce42"), 8) + circle(0, 0, 7))
    outer = path("M-6 -42 Q-24 -73 -2 -99 Q15 -67 -6 -42")
    outer += path("M8 -43 Q16 -69 11 -83 Q26 -62 8 -43")
    inner = path("M0 -15 C-17 -34 -4 -47 0 -44 C8 -43 13 -26 0 -15")
    return (repeat(outer, n) + repeat(inner, n, 180/n) + circle(0, 0, 9)
            + repeat(circle(0, -13, 1.7), n))


def place(x, y, scale, content, angle=0):
    return (f'<g transform="translate({x:.2f} {y:.2f}) rotate({angle:.2f}) '
            f'scale({scale:.4f})">{content}</g>')


def wing(dyed, fine, style):
    """Half of an ornamental wing in local coordinates, fitted on both sides."""
    color = INK if dyed else RED
    parts = []
    if dyed:
        parts += [path("M29 84 Q247 -19 471 142 Q292 69 149 201 L44 265Z", "url(#jade)"),
                  path("M38 312 Q162 169 419 193 Q323 265 253 378 L92 453 Q43 395 38 312", "url(#peony)"),
                  path("M65 357 Q196 208 370 226 Q248 256 205 354 Q146 438 65 357", "url(#jade)")]
    # Curved veins framing the main bloom.
    parts += [path("M27 116 Q95 54 221 69 Q87 74 27 148"),
              path("M35 163 Q75 103 152 91 Q64 119 35 204"),
              path("M29 245 Q66 180 124 157 Q69 190 32 277"),
              path("M34 317 Q101 229 167 248 Q101 251 34 339"),
              path("M49 364 Q64 413 161 414 Q65 437 49 364"),
              path("M243 272 Q301 241 337 185 Q317 247 243 272")]
    # A comb of tapered saw cuts follows the leading edge.
    count = 21 if fine else 15
    for i in range(count):
        t = i / count
        x, y = 80 + 320*t, 66 - 36*t + 100*t*t
        tooth = "M-5 0 Q0 -11 4 -18 L5 0Z"
        if dyed:
            tooth = "M0 1 Q-12 -14 0 -20 Q10 -11 0 1"
        parts.append(place(x, y, .82, path(tooth, "#ffc84e" if dyed else PAPER), 32*t+20))
    # Individual leaf blades, with a second vein in each dyed leaf.
    for i, (x, y, a, r) in enumerate([(51,281,-52,1.02),(85,251,-49,.86),
                                      (103,225,-67,.62),(274,228,-47,1.04),
                                      (308,207,-33,.72),
                                      (172,373,-48,.69),(154,390,-34,.65),
                                      (136,402,-18,.62)]):
        leaf = path("M0 0 Q32 -40 101 0 Q44 -15 0 0")
        if dyed:
            leaf = path("M0 0 Q30 -47 101 0 Q52 18 0 0", "url(#fire)" if i<3 else "url(#jade)",
                        f'stroke="{color}" stroke-width="3"')
            leaf += path("M9 -2 Q40 -19 89 -3 Q42 -12 9 -2")
        parts.append(place(x, y, r, leaf, a))
    parts.append(place(219, 163, .84, flower(dyed, fine, style), -12))
    parts.append(place(116, 329, .68, flower(dyed, False, style), 20))
    # Eye spots trail along the tip.
    for i in range(10):
        t = i/9
        x, y = 222+217*t, 335-122*t-14*math.sin(t*math.pi)
        spot = path("M0 -13 Q23 0 0 17 Q-23 0 0 -13", "#febf40" if dyed else PAPER)
        spot += circle(0, 2, 5, color)
        parts.append(place(x, y, .65+.30*math.sin(t*math.pi), spot, -28))
    parts.append(place(380, 166, .29, flower(dyed, False, style)))
    # Lower wing margin, alternating plumes and seed cuts.
    for i in range(14):
        t = i/13
        plume = path("M0 0 Q-25 24 0 58 Q24 18 0 0", "url(#jade)" if dyed else PAPER)
        plume += path("M0 0 Q-10 15 0 44 Q7 24 0 0", PAPER if dyed else RED)
        parts.append(place(211+229*t, 364-127*t-14*math.sin(t*math.pi),
                           .69+.10*math.cos(t*math.pi*2), plume, -37))
    parts.append(path("M65 428 Q123 480 183 400 Q122 454 65 428", "#ffb12d" if dyed else PAPER))
    return "".join(parts)


def butterfly(mask, x, y, w, h, dyed, fine, style):
    half = wing(dyed, fine, style)
    body = path("M0 14 Q-41 91 -17 240 Q-12 349 0 399 Q12 349 17 240 Q41 91 0 14",
                INK if dyed else RED, f'stroke="{PAPER}" stroke-width="5"')
    for i in range(9):
        body += place(0, 80+i*31, 1.1-.072*i, path("M-14 0 Q0 11 14 0 L0 18Z",
                                                      "#ffba36" if dyed else PAPER))
    # Align the body to the head and compensate for tilted photographs.
    region = mask[y:y+h, x:x+w]
    top = np.argmax(region > 0, axis=0)
    center = np.arange(w)
    crown = center[(top < h*.06) & (abs(center-w/2) < w*.08)]
    cx = float(crown.mean()) if crown.size else w/2
    a, b = int(w*.18), int(w*.35)
    slope = float(np.clip((top[w-b:w-a].mean()-top[a:b].mean())/h, -.16, .16))
    halves = []
    for sign, width in ((1, w-cx), (-1, cx)):
        halves.append(f'<g transform="matrix({sign*width/500} {sign*slope*.83} 0 .90 0 43)">{half}</g>')
    body = f'<g transform="scale({w/1000} .94)">{body}</g>'
    pattern = f'<g transform="translate({x+cx} {y}) scale(1 {h/500})">{"".join(halves)}{body}</g>'
    antenna = ""
    if crown.size and y > h*.20:
        for sign in (-1, 1):
            antenna += (f'<g transform="translate({x+cx} {y+9}) scale({sign*w/1000} {h/500})">'
                        f'<path d="M0 0 Q58 -98 110 -92 C144 -88 127 -49 108 -66" '
                        f'fill="none" stroke="{INK if dyed else RED}" stroke-width="5" stroke-linecap="round"/>'
                        + circle(108, -66, 6, INK if dyed else RED) + '</g>')
    return pattern, antenna


def bouquets(mask, dyed, fine, fold_axis, style):
    # Pack flowers in the remaining paper, respecting interior openings.
    free = mask.copy()
    if fold_axis is not None:
        free[:, round(fold_axis):] = 0
    pieces = []
    for i in range(26 if fine else 16):
        distance = cv2.distanceTransform(free, cv2.DIST_L2, 5)
        _, radius, _, (x, y) = cv2.minMaxLoc(distance)
        if radius < 14:
            break
        r = min(radius * .91, 185)
        if r > 46:
            motif = flower(dyed, fine and r > 75, style)
        else:
            motif = path("M-96 34 Q-76 -92 95 -36 Q58 95 -96 34",
                         "url(#jade)" if dyed else PAPER)
            motif += path("M-96 34 Q-39 -24 68 -29 Q-28 -10 -96 34", PAPER if dyed else RED)
        pieces.append(place(x, y, r/100, motif, math.degrees(math.atan2(y-512,x-512))))
        cv2.circle(free, (x, y), int(r+6), 0, -1)
    art = "".join(pieces)
    if fold_axis is not None:
        art += f'<g transform="translate({2*fold_axis} 0) scale(-1 1)">{art}</g>'
    return art


def compose(master, reference, layout):
    outer = [p["polygon"] for p in master["outer_contours"]]
    holes = [p["polygon"] for p in master["inner_cutouts"]]
    mask = np.zeros((1024, 1024), np.uint8)
    for poly in outer:
        cv2.fillPoly(mask, [np.rint(poly).astype(np.int32)], 255)
    x, y, w, h = cv2.boundingRect(mask)
    # Auto is a geometry heuristic, not species classification.
    left = cv2.resize(mask[y:y+h, x:x+w], (128, 128), interpolation=cv2.INTER_AREA)
    overlap = np.minimum(left, left[:, ::-1]).sum() / max(1, left.sum())
    wing_like = (w > 1.27*h and overlap > .76 and left[:27, 60:68].mean() > 85
                 and left[:25, :25].mean() < 100 and left[-25:, -25:].mean() < 100)
    wings = layout == "wings" or (layout == "auto" and wing_like)
    style = reference["key"]
    dyed = "dye" in reference["features"]
    fine = master["difficulty"]["key"] != "beginner"
    base = "url(#blue)" if dyed else RED
    # Transform small image markings into drawn motifs on wing compositions.
    antenna = ""
    if wings and min(w, h) >= 12:
        holes = [p for p in holes if cv2.contourArea(np.float32(p)) > w*h*.045]
        art, antenna = butterfly(mask, x, y, w, h, dyed, fine, style)
    else:
        for poly in holes:
            cv2.fillPoly(mask, [np.rint(poly).astype(np.int32)], 0)
        axis = master["symmetry_axis"]["x"] if master["method"] == "fold" else None
        art = bouquets(mask, dyed, fine, axis, style)
    d = _compound_d(outer + holes)
    stroke = INK if dyed else RED
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">'
           f'<defs>{DYES if dyed else ""}<clipPath id="paper"><path d="{d}" clip-rule="evenodd"/></clipPath></defs>'
           f'<rect width="1024" height="1024" fill="{PAPER}"/>{antenna}'
           f'<g id="papercut-final" clip-path="url(#paper)">'
           f'<rect width="1024" height="1024" fill="{base}"/>{art}'
           f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="10"/></g></svg>')
    # Apply each palette to the contour, veins and motif together.
    palettes = {
        "ansai": {RED: "#ae161b"},
        "yueqing": {RED: "#801437"},
        "zhangpu": {RED: "#dc4415"},
        "guangling": {"#13569d": "#00a7a6", "#182c60": "#422383", "#55154c": "#ac1161"},
        "foshan": {"#13569d": "#ffcf70", "#182c60": "#ad5022", "#55154c": "#632515",
                   INK: "#793517", PAPER: "#fff0cb"},
    }
    for source, target in palettes.get(style, {}).items():
        svg = svg.replace(source, target)
    png = resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True)
    return svg, png, "蝶翼对花" if wings else "随形团花"
