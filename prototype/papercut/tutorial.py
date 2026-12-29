"""S18.1 分步教学数据生成（规则化中文说明，全部绑定真实几何操作）。

S18.1 不调用 DeepSeek 或任何外部模型：教学文字由实际剪裁操作、难度和剪纸方式
生成，作为 S18.3 接入 AI 文案时的确定性降级方案，也便于独立验证
“文字中没有不存在的操作编号、没有擅自改变顺序、没有要求剪除保留区域”。
"""
from . import design
from . import imaging

REGION_WORDS = (
    ("左上", "左上方"), ("上方", "上方"), ("右上", "右上方"),
    ("左侧", "左侧"), ("中央", "画面中央"), ("右侧", "右侧"),
    ("左下", "左下方"), ("下方", "下方"), ("右下", "右下方"),
)


def _region_of(poly, w, h):
    cx, cy = imaging.polygon_centroid(poly)
    horizontal = "左" if cx < w / 3.0 else ("右" if cx > 2 * w / 3.0 else "中")
    vertical = "上" if cy < h / 3.0 else ("下" if cy > 2 * h / 3.0 else "中")
    mapping = {
        ("左", "上"): "画面左上方", ("中", "上"): "画面上方", ("右", "上"): "画面右上方",
        ("左", "中"): "画面左侧", ("中", "中"): "画面中央", ("右", "中"): "画面右侧",
        ("左", "下"): "画面左下方", ("中", "下"): "画面下方", ("右", "下"): "画面右下方",
    }
    return mapping[(horizontal, vertical)]


def _path_direction(poly):
    return "顺时针" if imaging.signed_area(poly) > 0 else "逆时针"


def _op_step_text(master, op, op_index, total_inner, w, h):
    grid_poly = design.scale_down(op["paths"][0])
    region = _region_of(grid_poly, w, h)
    direction = _path_direction(grid_poly)
    if op["type"] == "inner_cutout":
        title = "剪制内部镂空纹样（%d/%d）" % (op_index, total_inner)
        instruction = (
            "找到%s的高亮镂空区域，按%s方向沿描线剪出这块内部镂空。"
            % (region, direction))
        attention = op["attention"] + " " + op["method_note"]
    else:
        title = "剪制外部轮廓" + ("（保留折边连接）" if master["method"] == "fold" else "")
        if master["method"] == "fold":
            instruction = (
                "保持纸张对折，沿%s的半边外轮廓%s剪掉轮廓以外的纸张；"
                "剪到折边处只修外侧，不要把整条折边剪开。" % (region, direction))
        else:
            instruction = (
                "沿%s的主体外轮廓，从起点按%s方向剪掉轮廓以外的纸张。" % (region, direction))
        attention = op["attention"] + " " + op["method_note"]
    preserve = op["preserve"]
    return {
        "title": title,
        "instruction": instruction,
        "attention": attention,
        "preserve": preserve,
        "current_region": "%s（%s描线）" % (region, direction),
        "direction": "从高亮路径起点沿%s方向连续剪出；位置：%s" % (direction, region),
        "tool": op["tool"],
        "tool_label": op["tool_label"],
        "operation_ids": [op["id"]],
    }


def build_steps(master, internal):
    """基于统一母版与操作序列生成分步教学数据（不虚构不存在的剪裁步骤）。"""
    w = internal["grid_w"]
    h = internal["grid_h"]
    ops = master["cut_operations"]
    inner_ops = [op for op in ops if op["type"] == "inner_cutout"]
    outer_ops = [op for op in ops if op["type"] == "outer_contour"]
    state_by_op = {st["operation_id"]: st for st in internal["simulation"]["states"]}
    method = master["method"]
    diff_label = master["difficulty"]["label"]
    sym = master["symmetry_axis"]
    bridges = master.get("bridges") or []
    holes_kept = master["validation"]["cutouts"]["kept_count"]
    steps = []

    def add_step(**kwargs):
        kwargs["step_no"] = len(steps) + 1
        kwargs["id"] = "step_%02d" % kwargs["step_no"]
        kwargs.setdefault("operation_ids", [])
        kwargs.setdefault("state", None)
        kwargs.setdefault("highlight_op", None)
        steps.append(kwargs)

    # 1. 认识原始图案
    add_step(
        phase="analysis",
        title="认识原始图案",
        instruction=(
            "先观察参考图片，确认核心主体的外形、比例和主要纹样。"
            "主体宽高比约为 %.2f；%s"
            % (master["subject"]["aspect_ratio"] or 0,
               "该图案左右对称度约 %d%%，推荐对折剪纸。" % int(round(sym["score"] * 100))
               if sym["detected_score"] >= design.FOLD_SCORE_THRESHOLD
               else "该图案左右差异较大，推荐单张剪纸。")),
        attention="请根据原图核对主体是否选择正确，如有偏差可返回调整选区。",
        preserve="保留主体的主要外轮廓、长宽比例和朝向。",
        current_region="整张参考图片",
        direction="先观察主体外形与主要特征",
        tool="",
        tool_label="",
        visual={"kind": "original"},
    )

    # 2. 提取主体轮廓
    add_step(
        phase="analysis",
        title="提取主体轮廓",
        instruction=(
            "观察提取后的线稿：外轮廓 %d 条、内部镂空 %d 处。"
            "沿深色实线核对主体外形和主要纹样。"
            % (len(master["outer_contours"]), len(master["inner_cutouts"]))),
        attention="如果主要特征缺失或局部过细，先调整图案简化程度，再进行剪制。",
        preserve="保持主体原有比例，不改变物种、类型或朝向。",
        current_region="主体全部轮廓",
        direction="沿深色实线查看外轮廓与内部纹样",
        tool="",
        tool_label="",
        visual={"kind": "lineart"},
    )

    # 3. 设计剪纸结构与连接
    bridge_note = ("检测到 %d 处过细/孤立结构，并已做局部连接修正；" % len(bridges)
                   if bridges else "未检测到需要补桥的过细或孤立结构；")
    add_step(
        phase="analysis",
        title="设计剪纸结构与连接",
        instruction=(
            "朱砂红为保留纸张，米白为将剪除区域。当前%s难度保留了 %d 处内部镂空；"
            "%s%s"
            % (diff_label, holes_kept, bridge_note,
               "金色虚线为对折参考线，展开后左右两半沿折边相连。"
               if method == "fold" else "本图案采用单张剪纸，不强制改为左右对称。")),
        attention=("如结构修正明显改变了参考主体，请先对比确认再继续生成教程。"
                   if master["validation"].get("needs_user_confirmation")
                   else "连接桥由程序按当前输出尺寸评估添加，属于算法辅助建议。"),
        preserve="不要剪掉连接各个部分的纸张；金色虚线只是折叠参考，不是剪裁线。",
        current_region="全部保留区域、镂空与连接桥",
        direction="先认清保留红色区域，再开始描稿",
        tool="",
        tool_label="",
        visual={"kind": "structure"},
    )

    if method == "fold":
        add_step(
            phase="preparation",
            title="准备纸张并沿对称轴对折",
            instruction=(
                "取一张单色正方形纸（建议约 %d×%d 毫米，与红色剪纸同色系或浅色纸均可），"
                "沿画面中央的金色虚线对折，折边对齐并压平。本母版只使用折痕左侧半边图形。"
                % (int(master["physical_size_mm"]["width"]),
                   int(master["physical_size_mm"]["height"]))),
            attention="只显示对折后的半边纸张；没有折到的空白区域不要误当作保留图案。",
            preserve="保留折边的连续性，尤其注意折痕与主体接触的一段。",
            current_region="折叠后的左半张纸",
            direction="从右向左沿金色虚线折叠，折痕在右侧",
            tool="",
            tool_label="",
            visual={"kind": "paper_fold"},
        )
        crease = sym.get("crease_contact_final") or {}
        add_step(
            phase="preparation",
            title="描绘半边剪纸图样",
            instruction=(
                "在折好的半边纸上，按深色描线描出半边外轮廓与 %d 处内部镂空。"
                "折边接触长度约 %d 个网格单位（%.0f 毫米），这一段必须保持不断开。"
                % (len(inner_ops),
                   crease.get("contact_length_px", 0),
                   crease.get("contact_length_px", 0) * design.MM_PER_PX)),
            attention="只需画半边图案；展开后右侧图案由真实镜像关系自动得到，不要重复画两遍。",
            preserve="折边接触处不要画成剪断的线。",
            current_region="折痕左侧半边纸张",
            direction="先画外轮廓，再描内部镂空",
            tool="pencil",
            tool_label="铅笔与橡皮（可选）",
            visual={"kind": "paper_trace"},
        )
    else:
        extra = ("本图案没有保留内部镂空，可直接进入外轮廓剪制。"
                 if not inner_ops else
                 "先在完整纸张上描出外轮廓，再依次描出 %d 处内部镂空。" % len(inner_ops))
        add_step(
            phase="preparation",
            title="准备单张纸并描绘完整图样",
            instruction=(
                "取一张单色纸（建议约 %d×%d 毫米），把完整图样描在纸上。%s"
                % (int(master["physical_size_mm"]["width"]),
                   int(master["physical_size_mm"]["height"]), extra)),
            attention="单张剪纸不需要对折，请按原图左右不对称的真实构图描绘，不要自行改成对称。",
            preserve="保留连接各个部分的纸张，描线时不要漏掉连接处。",
            current_region="整张纸",
            direction="按深色描线从外到内描稿",
            tool="pencil",
            tool_label="铅笔与橡皮（可选）",
            visual={"kind": "paper_trace"},
        )

    # 4. 内部镂空逐个剪制
    for idx, op in enumerate(inner_ops, start=1):
        txt = _op_step_text(master, op, idx, len(inner_ops), w, h)
        st = state_by_op[op["id"]]
        add_step(
            phase="cutting",
            title=txt["title"],
            instruction=txt["instruction"],
            attention=txt["attention"],
            preserve=txt["preserve"],
            current_region=txt["current_region"],
            direction=txt["direction"],
            tool=txt["tool"],
            tool_label=txt["tool_label"],
            operation_ids=txt["operation_ids"],
            highlight_op=op["id"],
            state={
                "before_sha256": st["before_sha256"],
                "after_sha256": st["after_sha256"],
                "after_pixels": st["after_pixels"],
                "removed_pixels": st["removed_pixels"],
            },
            visual={"kind": "cut", "operation_id": op["id"]},
        )

    # 5. 外轮廓剪制
    for op in outer_ops:
        txt = _op_step_text(master, op, 0, len(inner_ops), w, h)
        st = state_by_op[op["id"]]
        add_step(
            phase="cutting",
            title=txt["title"],
            instruction=txt["instruction"],
            attention=txt["attention"],
            preserve=txt["preserve"],
            current_region=txt["current_region"],
            direction=txt["direction"],
            tool=txt["tool"],
            tool_label=txt["tool_label"],
            operation_ids=txt["operation_ids"],
            highlight_op=op["id"],
            state={
                "before_sha256": st["before_sha256"],
                "after_sha256": st["after_sha256"],
                "after_pixels": st["after_pixels"],
                "removed_pixels": st["removed_pixels"],
            },
            visual={"kind": "cut", "operation_id": op["id"]},
        )

    # 6. 展开 / 连接检查
    if method == "fold":
        add_step(
            phase="unfold",
            title="展开检查",
            instruction=(
                "沿折痕把纸轻轻展开：左侧剪纸按折痕真实镜像到右侧，"
                "镜像后的完整图案应与第 3 步母版一致。检查折痕处是否完整相连，"
                "内部镂空是否成对出现。"),
            attention="展开后不要用力拉扯折痕；若折边处断开，说明外轮廓剪到了折边连接段。",
            preserve="保留折边连接段与左右两侧的纸张连续性。",
            current_region="展开后的完整纸张",
            direction="从折边向左翻回另一半，对称展开",
            tool="",
            tool_label="",
            visual={"kind": "unfold"},
        )
    else:
        add_step(
            phase="unfold",
            title="检查连接部位",
            instruction=(
                "展开整张作品并检查保留区域是否连成一片：当前完整图案为 %d 个连通区域，"
                "未检测到过细连接或孤立纸片。轻轻拿起作品，确认没有快要脱落的局部。"
                % master["retained_regions"][0]["component_count"]),
            attention="如发现局部连接过细，请回到步骤 3 的难度设置改选更宽连接后重新生成。",
            preserve="保持整张作品连成一片，不要剪断最后连接各部分的纸张。",
            current_region="完整作品连接处",
            direction="沿作品边缘轻抬检查",
            tool="",
            tool_label="",
            visual={"kind": "paper_check"},
        )

    add_step(
        phase="finish",
        title="完成剪纸作品",
        instruction=(
            "完成！这是一张由参考图片转换为%s、%s难度、单色整体连接的剪纸作品。"
            "可把作品夹在书本中压平，或粘贴在浅色底纸上展示。"
            % (master["method_label"], diff_label)),
        attention="本教程由程序根据实际几何操作生成，属于非遗技艺辅助教学与创作体验，不代表权威传承技法。",
        preserve="成品图案与统一剪纸母版一致，不包含教学箭头、虚线和步骤编号。",
        current_region="最终剪纸成品",
        direction="整理并压平作品",
        tool="",
        tool_label="",
        visual={"kind": "final"},
    )

    problems = validate_steps(master, steps)
    if problems:
        raise ValueError("教学步骤校验失败：" + "；".join(problems))
    master["steps"] = steps
    master["tutorial"] = {
        "generation_mode": "rule_based_bound_to_operations",
        "ai_text_used": False,
        "text_source_note": "S18.1 原型使用与实际剪裁操作绑定的规则化中文说明；AI 文案与真实模型调用留待 S18.3 授权后实现。",
        "step_count": len(steps),
        "cut_operation_count": len(ops),
        "inner_cutout_step_count": len(inner_ops),
        "validation_passed": True,
    }
    return steps


def validate_steps(master, steps):
    """校验步骤与操作序列一致性，返回问题列表（空列表表示通过）。"""
    problems = []
    ops = {op["id"]: op for op in master["cut_operations"]}
    referenced = []
    for step in steps:
        for oid in step.get("operation_ids") or []:
            if oid not in ops:
                problems.append("步骤 %s 引用了不存在的操作编号 %s" % (step.get("id"), oid))
            else:
                referenced.append(oid)
    if sorted(referenced) != sorted(ops.keys()):
        problems.append("剪裁操作必须全部且仅被引用一次：实际引用 %s" % sorted(referenced))
    if len(referenced) != len(set(referenced)):
        problems.append("同一剪裁操作在多个步骤中重复出现")
    # 顺序必须与 master.cut_operations.sequence 一致
    op_step_order = []
    for step in steps:
        for oid in step.get("operation_ids") or []:
            op_step_order.append(oid)
    expected_order = [op["id"] for op in sorted(ops.values(), key=lambda o: o["sequence"])]
    if op_step_order != expected_order:
        problems.append("步骤中的剪裁顺序与母版操作序列不一致")
    # 没有内部镂空时不得生成虚假镂空步骤
    inner_count = sum(1 for op in ops.values() if op["type"] == "inner_cutout")
    inner_steps = [s for s in steps if any(ops.get(o, {}).get("type") == "inner_cutout"
                                           for o in (s.get("operation_ids") or []))]
    if len(inner_steps) != inner_count:
        problems.append("内部镂空步骤数量与实际镂空操作不一致")
    for step in steps:
        if inner_count == 0 and step.get("phase") == "cutting" and "镂空" in step.get("title", ""):
            problems.append("无内部镂空时出现了虚假镂空步骤")
    # 操作后进行状态：后一步 before 必须等于前一步 after（只比较剪裁步骤）
    last_after = None
    for step in steps:
        if step.get("phase") == "cutting" and step.get("state"):
            if last_after is not None and step["state"]["before_sha256"] != last_after:
                problems.append("步骤 %s 的操作前状态与上一步操作后状态不一致" % step.get("id"))
            last_after = step["state"]["after_sha256"]
    if last_after is not None and not master["validation"]["final_state_matches_master"]:
        problems.append("最后一步操作结果与母版不一致")
    # 禁止要求剪除保留区域的文案
    for step in steps:
        instruction = step.get("instruction") or ""
        if "剪掉保留区域" in instruction or "把保留的纸张剪掉" in instruction:
            problems.append("步骤 %s 的说明要求剪除保留区域" % step.get("id"))
    final_steps = [s for s in steps if s.get("visual", {}).get("kind") == "final"]
    if len(final_steps) != 1 or final_steps[0] is not steps[-1]:
        problems.append("必须有且仅有一个最终成品步骤，且位于最后一步")
    return problems
