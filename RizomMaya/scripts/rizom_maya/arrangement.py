"""RizomUV's arrangement panel in display order. Atlas addresses are (column, row)."""

STRAIGHT = ("straight", "straight_h", "straight_v", "parallel", "grid_h", "grid_v", "grid")
FIT = ("fit_larger", "fit_smaller", "fit_closest")
FLIP = ("flip_left", "flip_u", "flip_right", "flip_top", "flip_v", "flip_bottom")
SYMMETRY = ("sym_master", "sym_slave")
ALIGN = ("align_left", "align_u", "align_right", "align_top", "align_v", "align_bottom")
ISLAND_ALIGN = ("island_pair", "island_h", "island_v")
DISTRIBUTE = ("dist_left", "dist_u", "dist_right", "dist_top", "dist_v", "dist_bottom")
GAP = ("gap_h", "gap_v")
TOPO = ("topo_select", "topo_update", "topo_stack", "topo_group")

CELLS = dict(zip(STRAIGHT, ((7,2),(6,2),(5,2),(10,2),(10,7),(9,7),(11,7))))
CELLS.update(zip(FIT, ((3,11),(4,11),(5,11))))
CELLS.update(zip(FLIP, ((i,12) for i in range(6))))
CELLS.update(zip(SYMMETRY, ((10,5),(11,5))))
CELLS.update(zip(ALIGN, ((8,8),(0,9),(9,8),(8,9),(1,9),(9,9))))
CELLS.update(zip(ISLAND_ALIGN, ((9,12),(11,12),(10,12))))
CELLS.update(zip(DISTRIBUTE, ((i,13) for i in range(6))))
CELLS.update(zip(GAP, ((7,13),(6,13))))
CELLS.update(zip(TOPO, ((0,7),(4,10),(10,11),(13,9))))
CELLS.update(unfold=(6,0), optimize=(4,0), pack=(2,1), cut=(0,1), weld=(3,1),
             edge_h=(1,4), edge_v=(0,4), edge_a=(10,8), edge_clear=(3,4),
             pin=(4,4), unpin=(5,4), unpin_all=(6,4), sample=(7,11), density=(10,13))

NATIVE = dict(zip(STRAIGHT, ("Align","Horizontalize","Verticalize","Parallelize",
                             "Horizontalize","Verticalize","Parallelize")))
NATIVE.update(zip(FIT, ("FitToGridLarger","FitToGridSmaller","FitToGridClosest")))
NATIVE.update(zip(FLIP, ("FlipHorizontalLeft","FlipHorizontal","FlipHorizontalRight",
                         "FlipVerticalTop","FlipVertical","FlipVerticalBottom")))
NATIVE.update(zip(SYMMETRY, ("StackSymmetricalMaster","StackSymmetricalSlave")))
NATIVE.update(zip(ALIGN, ("AlignLeft","AlignHorizontal","AlignRight","AlignTop","AlignVertical","AlignBottom")))
NATIVE.update(zip(ISLAND_ALIGN, ("TransformIslandsByEdgePairs","AlignIslandToSelection","AlignIslandToSelection")))
NATIVE.update(zip(DISTRIBUTE, ("DistributeLeft","DistributeCenterHorizontally","DistributeRight",
                               "DistributeTop","DistributeCenterVertically","DistributeBottom")))
NATIVE.update(zip(GAP, ("DistributeSpaceHorizontally","DistributeSpaceVertically")))

LABELS = {}
def _labels(keys, names, description):
    for key, name in zip(keys, names):
        LABELS[key] = (name, name + " · " + description)

_labels(STRAIGHT[:4], ("沿线拉直","水平拉直","垂直拉直","平行边链"), "选择 UV 边或连续的 UV 点。")
_labels(STRAIGHT[4:], ("水平四边格","垂直四边格","沿向四边格"), "选择一片相连的四边面，或选择四边面组成的壳。")
_labels(FIT, ("向外贴合","向内贴合","就近贴合"), "将选区包围盒贴合网格。Px 使用单个纹素的尺寸，M 分别处理各岛。")
_labels(FLIP, ("沿左边翻转","沿水平中心翻转","沿右边翻转","沿顶边翻转","沿垂直中心翻转","沿底边翻转"),
        "镜像选中的 UV，左侧选项指定翻转基准。")
_labels(SYMMETRY, ("保留主侧堆叠","保留从侧堆叠"), "按模型的三维对称面叠合镜像壳。在设置中指定轴、位置与容差。")
_labels(ALIGN, ("左对齐","水平居中","右对齐","顶部对齐","垂直居中","底部对齐"),
        "按包围盒对齐。Crush 可把选区压到同一条线。")
_labels(ISLAND_ALIGN, ("按接缝对齐对侧壳","按边水平对齐壳","按边垂直对齐壳"),
        "在当前选择模式选取壳的边界 UV 边。沿接缝对齐时选单侧的两个 UV。")
_labels(DISTRIBUTE, ("均分左边界","均分水平中心","均分右边界","均分上边界","均分垂直中心","均分下边界"),
        "沿所选基准等距排列至少三个元素。")
_labels(GAP, ("水平等间距","垂直等间距"), "按可用空间、像素或 UV 距离设置相邻元素之间的净间隙。")
_labels(TOPO, ("选择相似","更新相似壳","堆叠相似壳","堆叠并分组"),
        "按上方拓扑、方向、源壳和相似度匹配。")

DEFAULTS = dict(fit_pixels=False, fit_multi=True, grid_u=10, grid_v=10, crush=False,
                flip_space="Local", gap_mode="Pixel", gap_px=4, gap_uv=0.01,
                group_mode=True, topology="Cut", orientation="Both", source_mode="first",
                similarity=0.07, sym_axis="X", sym_origin=0.0, sym_tolerance=0.0001)
