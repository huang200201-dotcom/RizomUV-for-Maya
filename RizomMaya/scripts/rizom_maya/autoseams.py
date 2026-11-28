"""Auto Seams toolbar and parameters of the installed RizomUV selection solver."""

TOOLS = (
    ("pelt", "Hierarchical Pelt", "沿骨架末端生成接缝，可分别切开主干、分支和叶端。", (7,9)),
    ("mosaic", "Mosaic", "按曲面可展开程度分岛，或指定每个输入壳的分块数。", (5,9)),
    ("sharp", "Sharp Edges", "按相邻面的法线夹角选缝。", (8,10)),
    ("box", "Box", "使用虚拟盒的十二组棱方向寻找接缝。", (6,11)),
    ("gaps", "Link Gaps", "用边路径连接开口和孔洞的边界。", (3,8)),
    ("handles", "Cut Handles", "在环形把手等有洞贯穿的结构上寻找切缝。", (0,11)),
)
ACTIONS = {
    "seam_select": ("选择切缝边", "只在 Maya 中选中算法找到的边，可先检查或手动修剪选区。"),
    "seam_unfold": ("切缝并展开", "用当前算法选边、切开并展开。"),
    "seam_pack": ("切缝、展开并排布", "执行完整自动 UV，并使用上方的分辨率、壳距、边距与 UDIM 设置。"),
}
CELLS = {"seam_"+key:cell for key, _, _, cell in TOOLS}
CELLS.update(seam_select=(6,12), seam_unfold=(7,12), seam_pack=(8,12))
BOX_EDGES = ("XPYP","XPZP","XPYM","XPZM","YPZP","YMZP",
             "YMZM","YPZM","XMYP","XMZP","XMYM","XMZM")
FORCE_PRESETS = (("Low",.25),("Normal",.5),("High",.75),("Very High",.90),("Extreme",1.0))

DEFAULTS = dict(
    seam_tool="pelt", seam_open=True, seam_trunk=False, seam_branch=False, seam_leaf=False,
    seam_angle=70.0, seam_force=.5, seam_manual=False, seam_count=2, seam_min_faces=1,
    seam_fit_cones=False, seam_straighten=True, seam_box_mask=(1<<len(BOX_EDGES))-1,
    seam_check=False, seam_quality=.25, seam_advanced=False, seam_smooth="Off",
    seam_mix=.5, seam_iterations=4, seam_handles=True, seam_gaps=False, seam_cylinders=True,
    seam_reweld=False, seam_threshold=.01, seam_polymax=30, seam_lengthmax=1.0,
    seam_limit=False, seam_ratio=5.0, seam_flatten="Auto", seam_fill=True, seam_prevent=True,
)


def unfold_options(s):
    return dict(Iterations=s["iterations"], FillHoles=s["seam_fill"],
                TriangleFlips=s["seam_prevent"], BorderIntersections=s["seam_prevent"])


def options(s):
    tool = s["seam_tool"]
    auto = {}
    if tool == "pelt":
        levels = [i for i,key in enumerate(("seam_leaf","seam_branch","seam_trunk"), 1) if s[key]]
        if levels or s["seam_open"]:
            auto["Skeleton"] = dict(Open=s["seam_open"])
            if levels:
                auto["Skeleton"]["SegLevels"] = levels
    elif tool == "mosaic":
        mosaic = dict(Developability=0.0 if s["seam_manual"] else s["seam_force"],
                      IslandPolyNBMin=s["seam_min_faces"], FitCones=s["seam_fit_cones"],
                      Straighten=s["seam_straighten"])
        if s["seam_manual"]:
            mosaic["IslandsNB"] = s["seam_count"]
        auto["QuasiDevelopable"] = mosaic
    elif tool == "sharp":
        auto["SharpEdges"] = dict(AngleMin=s["seam_angle"])
    elif tool == "box":
        edges = [edge for i,edge in enumerate(BOX_EDGES) if s["seam_box_mask"] & (1<<i)]
        if edges:
            auto["Box"] = dict(ActiveEdges=edges)
    elif tool not in ("gaps", "handles"):
        raise ValueError("请选择一个自动切缝算法。")
    if tool == "handles" or s["seam_handles"]:
        auto["HandleCutter"] = True
    if tool == "gaps" or s["seam_gaps"]:
        auto["PipesCutter"] = True
    if s["seam_cylinders"]:
        auto["QuadLoopCutter"] = True
    if s["seam_smooth"] != "Off":
        auto["Smooth"] = dict(Iterations=s["seam_iterations"], Force=s["seam_mix"])
        if s["seam_smooth"] == "Map":
            auto["Smooth"]["MapName"] = "MayaAutoSmooth"
    if s["seam_check"]:
        flatten = s["seam_flatten"]
        flat_mode = {"Unfold":0, "Average":1, "Box":2, "Auto":2 if tool=="box" else 0}[flatten]
        auto.update(Quality=s["seam_quality"], StretchLimiter={}, SkeletonUnoverlap={}, BooleanUnoverlap={},
                    FlatteningMode=flat_mode, FlatteningUnfoldParams=unfold_options(s), OutputCoordsUVW=True)
    if s["seam_reweld"]:
        # The 2022.1 Lua API spells this member "LenghtMax".
        auto["ReWeld"] = dict(Threshold=s["seam_threshold"], PolyMax=s["seam_polymax"], LenghtMax=s["seam_lengthmax"])
    if s["seam_limit"]:
        auto["SizeLimiter"] = dict(LengthRatio=s["seam_ratio"])
    return auto
