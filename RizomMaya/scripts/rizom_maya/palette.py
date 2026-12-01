"""Compact Qt controls shared by Maya's docked and floating UV tool panel."""

from pathlib import Path

try:
    from PySide6 import QtCore as C, QtWidgets as W
except ImportError:
    from PySide2 import QtCore as C, QtWidgets as W

from . import arrangement as ar, autoseams, glyphs, mark_display, scope


# The visible names double as undo/status labels. Tooltips describe the actual scope.
ACTIONS = {
    "unfold": ("展开", "沿现有接缝展开。组件模式只写回选中的 UV。"),
    "optimize": ("优化", "松弛选中的 UV，减少拉伸。求解时使用已设置的边约束和固定点。"),
    "pack": ("排布", "按像素间距排布 UV 壳。选中一个面即可排布它所在的壳。"),
    "sharp": ("按锐边展开", "按锐边角度重新切开整个模型并展开。"),
    "mosaic": ("马赛克展开", "用 RizomUV 马赛克算法为整个模型自动切缝并展开。"),
    "macro": ("运行 Lua 宏", "在当前模型上运行自己的 RizomUV Lua 文件。"),
    "sample": ("拾取", "读取所选壳的纹素密度，填入左侧数值。多个壳按面积加权。"),
    "density": ("应用", "分别缩放每个选中的 UV 壳，使其达到左侧的目标密度。"),
    "cut": ("切开", "沿所选边切开当前 UV 集。可在设置中开启切缝后展开。"),
    "weld": ("焊接", "自动将对侧 UV 壳对齐贴合后焊接；先选中的壳保持不动（3D 选边默认保留较大壳，也可点「取源」指定固定壳）。"),
    "edge_h": ("水平约束", "给所选边添加水平约束。UV 编辑器用青蓝线标出，展开和优化时生效。"),
    "edge_v": ("垂直约束", "给所选边添加垂直约束。UV 编辑器用橙线标出，展开和优化时生效。"),
    "edge_a": ("沿线约束", "给所选边链添加对齐约束。UV 编辑器用紫线标出，展开和优化时生效。"),
    "edge_clear": ("解除约束", "解除所选边的方向约束，并清除对应的彩色标记。"),
    "pin": ("固定点", "固定所选 UV 在展开、优化时的位置。UV 编辑器用红点标出。"),
    "unpin": ("解除固定", "解除所选 UV 上的固定点。"),
    "unpin_all": ("清除全部固定点", "清除所选模型当前 UV 集上的全部固定点。可撤销。"),
    "straight_h": ("水平拉直", "将每段相连的选中边沿 U 水平拉直。"),
    "straight_v": ("垂直拉直", "将每段相连的选中边沿 V 垂直拉直。"),
    "straight": ("沿线拉直", "将每段相连的选中边沿自身方向拉成直线。"),
    "parallel": ("平行", "使用 RizomUV 平行算法整理选中的边链。"),
    "grid": ("四边格", "将所选四边面网格整理为规则格子。"),
    "align_u": ("对齐 U", "让所选 UV 使用同一 U 坐标。按壳操作时对齐各壳的 U 中心。"),
    "align_v": ("对齐 V", "让所选 UV 使用同一 V 坐标。按壳操作时对齐各壳的 V 中心。"),
    "dist_u": ("均分 U", "沿 U 等距分布三个或更多 UV 点或壳的中心。"),
    "dist_v": ("均分 V", "沿 V 等距分布三个或更多 UV 点或壳的中心。"),
    "flip_u": ("翻转 U", "绕选区中心镜像 U 坐标。"),
    "flip_v": ("翻转 V", "绕选区中心镜像 V 坐标。"),
    "left": ("左转 90°", "以选区包围盒中心逆时针旋转 90°。"),
    "right": ("右转 90°", "以选区包围盒中心顺时针旋转 90°。"),
    "half": ("转 180°", "以选区包围盒中心旋转半圈。"),
    "custom": ("旋转", "应用左侧角度。正值逆时针，负值顺时针。"),
}

DEFAULTS = dict(scope="auto", density=512.0, resolution=2048, spacing=8, margin=4,
                rotation=45.0, iterations=2, angle=55.0, columns=1, rows=1,
                pack_after=True, unfold_after_cut=False)
ACTIONS.update(ar.LABELS)
ACTIONS.update(autoseams.ACTIONS)
DEFAULTS.update(ar.DEFAULTS)
DEFAULTS.update(autoseams.DEFAULTS)
SCOPE = (("auto","当前选择","按 Maya 当前选中的物体或组件操作"),
         ("shell","UV 壳","把点、边或面扩展为它们所在的完整 UV 壳"),
         ("object","整个模型","把所选组件扩展为整个模型"))


def hbox(parent=None, spacing=4):
    row = W.QHBoxLayout(parent)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(spacing)
    return row


def label(text, name=""):
    widget = W.QLabel(text)
    widget.setObjectName(name)
    if name in ("stripTitle","nativeHeader"):
        widget.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
    return widget


def button(text, tip, callback, name=""):
    widget = W.QPushButton(text)
    widget.setObjectName(name)
    widget.setToolTip(tip)
    widget.setAccessibleName(text or tip)
    widget.setCursor(C.Qt.PointingHandCursor)
    widget.clicked.connect(lambda _checked=False: callback())
    return widget


class _WheelFocus:
    def wheelEvent(self, event):
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class IntBox(_WheelFocus, W.QSpinBox):
    pass


class FloatBox(_WheelFocus, W.QDoubleSpinBox):
    pass


class ChoiceBox(_WheelFocus, W.QComboBox):
    pass


class StripRow(W.QWidget):
    """Keep toolbar lines compact; wrap whole labelled groups in a narrow Maya dock."""
    def __init__(self):
        super().__init__()
        self.groups = []
        self.line = W.QBoxLayout(W.QBoxLayout.LeftToRight, self)
        self.line.setContentsMargins(0,0,0,0)
        self.line.setSpacing(5)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)

    def add_group(self, group, weight):
        self.groups.append((group, weight))
        self.line.addWidget(group, weight)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        required = sum(group.minimumSizeHint().width() for group,_ in self.groups) + 5*(len(self.groups)-1)
        vertical = len(self.groups)>1 and self.width()<required
        direction = W.QBoxLayout.TopToBottom if vertical else W.QBoxLayout.LeftToRight
        if self.line.direction() != direction:
            self.line.setDirection(direction)
            for i,(_,weight) in enumerate(self.groups):
                self.line.setStretch(i, 0 if vertical else weight)
            self.updateGeometry()


def number(value, low, high, tip, suffix="", decimals=None):
    box = IntBox() if decimals is None else FloatBox()
    if decimals is not None:
        box.setDecimals(decimals)
    box.setRange(low, high)
    box.setValue(value)
    box.setSuffix(suffix)
    box.setToolTip(tip)
    box.setAccessibleName(tip)
    box.setKeyboardTracking(False)
    box.setFocusPolicy(C.Qt.StrongFocus)
    box.setAlignment(C.Qt.AlignCenter)
    box.setButtonSymbols(W.QAbstractSpinBox.NoButtons)
    # Numeric input also works in a narrow dock. Arrow keys step the value.
    box.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
    return box


class Palette(W.QWidget):
    def __init__(self, prefs, parent, executable=""):
        super().__init__(parent)
        self.setObjectName("rizomMayaPalette")
        self.setAttribute(C.Qt.WA_StyledBackground)
        self.setStyleSheet(Path(__file__).with_name("palette.qss").read_text(encoding="utf-8"))
        self.prefs = prefs
        self.atlas = glyphs.Atlas(executable)
        self.actions, self.fields, self.scopes = {}, {}, {}
        outer = W.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = W.QWidget()
        head.setObjectName("head")
        header = W.QVBoxLayout(head)
        header.setContentsMargins(12, 7, 12, 8)
        header.setSpacing(6)
        row = hbox()
        self.link_button = button("○  连接", "连接并预热本机 RizomUV", self.toggle_link, "link")
        row.addWidget(self.link_button)
        row.addStretch()
        row.addWidget(button("UV 编辑器", "打开 Maya UV 编辑器", self.uv_editor, "quiet"))
        self.settings_button = button("设置", "RizomUV 路径、网格与对称面设置", self.settings, "quiet")
        row.addWidget(self.settings_button)
        header.addLayout(row)

        self.selection_label = label("选择模型、边、面或 UV", "selection")
        self.selection_label.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        header.addWidget(self.selection_label)
        seg = W.QWidget()
        seg.setObjectName("segment")
        selectors = hbox(seg, 2)
        self.scope_group = W.QButtonGroup(self)
        for key, title, tip in SCOPE:
            item = button(title, tip, lambda k=key: self.set_scope(k), "scope")
            item.setCheckable(True)
            item.setChecked(key == prefs["scope"])
            self.scope_group.addButton(item)
            self.scopes[key] = item
            selectors.addWidget(item, 1)
        header.addWidget(seg)
        outer.addWidget(head)

        self.scroll = W.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.body = W.QWidget()
        self.body.setObjectName("body")
        self.stack = W.QVBoxLayout(self.body)
        self.stack.setContentsMargins(7, 6, 7, 8)
        self.stack.setSpacing(4)
        self.folds = {}
        self.scroll.setWidget(self.body)
        outer.addWidget(self.scroll, 1)
        self.flow, title = self.fold("basic", "展开与排布")
        self.auto_menu = W.QPushButton("快捷切缝")
        self.auto_menu.setObjectName("quiet")
        self.auto_menu.setToolTip("重新切缝并展开所选模型")
        menu = W.QMenu(self.auto_menu)
        for mode in ("sharp", "mosaic"):
            act = menu.addAction(ACTIONS[mode][0])
            act.triggered.connect(lambda _checked=False, m=mode: self.start(m))
        self.auto_menu.setMenu(menu)
        title.addWidget(self.auto_menu)
        self.action_row(("unfold", "optimize", "pack"), "primary")
        row = hbox(spacing=4)
        res = ChoiceBox()
        res.setFocusPolicy(C.Qt.StrongFocus)
        for power in (128, 256, 512, 1024, 2048, 4096, 8192, 16384):
            res.addItem(str(power), power)
        res.setCurrentIndex(res.findData(prefs["resolution"]))
        res.setToolTip("纹素密度与像素间距共用的贴图分辨率")
        res.setAccessibleName("贴图分辨率")
        res.currentIndexChanged.connect(lambda _: self.save_field("resolution", res.currentData()))
        self.fields["resolution"] = res
        row.addWidget(label("分辨率", "muted"))
        row.addWidget(res, 4)
        for key,title,tip in (("spacing","壳距","UV 壳之间的像素间距"),("margin","边距","UV 壳与图块边界的像素间距")):
            row.addWidget(label(title, "muted"))
            row.addWidget(self.field(key, 0, 1024, tip, " px"), 3)
        self.flow.addLayout(row)

        self.section("纹素密度")
        row = hbox()
        self.density_box = self.field("density", 0.001, 1000000, "目标纹素密度", "  px/cm", 3)
        row.addWidget(self.density_box, 4)
        for mode in ("sample", "density"):
            row.addWidget(self.action(mode), 3)
        self.flow.addLayout(row)

        title = self.section("接缝与约束")
        self.mark_menu = W.QPushButton("查看标记")
        self.mark_menu.setObjectName("quiet")
        mark_actions = W.QMenu(self.mark_menu)
        for kind, name in (("pins","选中固定点"), ("edges","选中约束边")):
            entry = mark_actions.addAction(name)
            entry.triggered.connect(lambda _checked=False, k=kind: self.select_marks(k))
        select_grp = mark_actions.addAction("选中同组壳")
        select_grp.setIcon(self.atlas.icon("group_new"))
        select_grp.triggered.connect(lambda _checked=False: self.select_group())
        select_lock = mark_actions.addAction("选中锁定壳")
        select_lock.setIcon(self.atlas.icon("lock_toggle"))
        select_lock.triggered.connect(lambda _checked=False: self.select_locked())
        mark_actions.addSeparator()
        clear = mark_actions.addAction(ACTIONS["unpin_all"][0])
        clear.setIcon(self.atlas.icon("unpin_all"))
        clear.triggered.connect(lambda: self.start("unpin_all"))
        self.actions["unpin_all"] = clear
        clear_grp = mark_actions.addAction(ACTIONS["group_clear"][0])
        clear_grp.setIcon(self.atlas.icon("group_ungroup"))
        clear_grp.triggered.connect(lambda: self.start("group_clear"))
        self.actions["group_clear"] = clear_grp
        clear_lock = mark_actions.addAction(ACTIONS["lock_clear"][0])
        clear_lock.setIcon(self.atlas.icon("lock_toggle"))
        clear_lock.triggered.connect(lambda: self.start("lock_clear"))
        self.actions["lock_clear"] = clear_lock
        self.mark_menu.setMenu(mark_actions)
        title.addWidget(self.mark_menu)
        self.action_row(("cut", "weld", "pin", "unpin"))
        self.action_row(("edge_h", "edge_v", "edge_a", "edge_clear"))

        self.section("分组与锁定")
        self.strips((("分组操作", ar.GROUP_ACTIONS), ("分组模式", ar.GROUP_MODES), ("锁定选项", ar.LOCKING)))
        self.group_bar = W.QWidget()
        self.group_bar.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
        self.group_bar_layout = W.QVBoxLayout(self.group_bar)
        self.group_bar_layout.setContentsMargins(0, 2, 0, 0)
        self.group_bar_layout.setSpacing(3)
        self.group_bar.hide()
        self._group_chip_sig = ()
        self.flow.addWidget(self.group_bar)

        title = self.section("旋转")
        angle = self.field("rotation", -360, 360, "自定义旋转角度", "°", 1)
        angle.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Fixed)
        angle.setFixedWidth(60)
        title.addWidget(angle)
        rotate = self.action("custom", "small")
        rotate.setFixedWidth(40)
        title.addWidget(rotate)
        self.action_row(("left", "right", "half"), "rotation")
        self.flow, _ = self.fold("arrange", "对齐与堆叠")
        self.arrangement_page()
        self.flow, _ = self.fold("seams", "自动切缝")
        self.seam_page()
        self.stack.addStretch(1)

        foot = W.QWidget()
        foot.setObjectName("footer")
        bottom = hbox(foot, 5)
        bottom.setContentsMargins(12, 4, 9, 4)
        self.status_label = label("就绪", "status")
        self.status_label.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        bottom.addWidget(self.status_label, 1)
        self.cancel_button = button("取消", "取消这次计算", self.cancel, "quiet")
        self.cancel_button.hide()
        bottom.addWidget(self.cancel_button)
        bottom.addWidget(button("记录", "查看完整操作记录与错误信息", self.history, "quiet"))
        outer.addWidget(foot)

    def fold(self, key, title):
        band = W.QWidget()
        band.setObjectName("foldBand")
        band.setSizePolicy(W.QSizePolicy.Preferred, W.QSizePolicy.Fixed)
        header = hbox(band)
        toggle = W.QToolButton()
        toggle.setObjectName("fold")
        toggle.setText(title)
        toggle.setAccessibleName(title)
        toggle.setToolButtonStyle(C.Qt.ToolButtonTextBesideIcon)
        toggle.setArrowType(C.Qt.DownArrow)
        toggle.setCheckable(True)
        toggle.setChecked(True)
        toggle.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
        header.addWidget(toggle, 1)
        self.stack.addWidget(band)
        page = W.QWidget()
        page.setSizePolicy(W.QSizePolicy.Preferred, W.QSizePolicy.Fixed)
        flow = W.QVBoxLayout(page)
        flow.setContentsMargins(0, 0, 0, 3)
        flow.setSpacing(4)
        self.stack.addWidget(page)
        def opened(checked):
            toggle.setArrowType(C.Qt.DownArrow if checked else C.Qt.RightArrow)
            page.setVisible(checked)
        toggle.toggled.connect(opened)
        self.folds[key] = (toggle, page)
        return flow, header

    def choice(self, key, options, tip):
        box = ChoiceBox()
        for title, value in options:
            box.addItem(title, value)
        box.setCurrentIndex(max(0, box.findData(self.prefs[key])))
        box.setToolTip(tip)
        box.setAccessibleName(tip)
        box.currentIndexChanged.connect(lambda _: self.save_field(key, box.currentData()))
        self.fields[key] = box
        return box

    def toggle(self, key, title, tip):
        item = W.QPushButton(title)
        item.setObjectName("switch")
        item.setFocusPolicy(C.Qt.NoFocus)
        item.setCheckable(True)
        item.setChecked(self.prefs[key])
        item.setToolTip(tip)
        item.setAccessibleName(tip)
        item.toggled.connect(lambda checked: self.save_field(key, checked))
        self.fields[key] = item
        return item

    def strips(self, sections):
        line = StripRow()
        for title, entries in sections:
            group = W.QWidget()
            group.setSizePolicy(W.QSizePolicy.Preferred,W.QSizePolicy.Fixed)
            strip = W.QVBoxLayout(group)
            strip.setContentsMargins(0,0,0,0)
            strip.setSpacing(1)
            strip.addWidget(label(title, "stripTitle"))
            row = hbox(spacing=1)
            for entry in entries:
                widget = self.action(entry, "sprite") if isinstance(entry, str) else entry
                row.addWidget(widget, 1 if isinstance(entry, str) else 0)
            strip.addLayout(row)
            line.add_group(group, len(entries))
        self.flow.addWidget(line)

    def native_header(self, title, help_text):
        band = W.QWidget()
        band.setObjectName("nativeBand")
        row = hbox(band, spacing=0)
        row.addWidget(label(title, "nativeHeader"), 1)
        help_button = W.QPushButton("?")
        help_button.setObjectName("contextHelp")
        help_button.setFixedWidth(24)
        help_button.setAccessibleName(title+" 使用说明")
        help_button.setToolTip(help_text)
        help_button.clicked.connect(lambda: W.QWhatsThis.showText(
            help_button.mapToGlobal(help_button.rect().bottomLeft()), help_text, help_button))
        row.addWidget(help_button)
        self.flow.addWidget(band)

    def arrangement_page(self):
        self.native_header("对齐 · 拉直 · 翻转 · 贴合",
                           "在 Maya 选一条边链可拉直，选四边面可整理网格。要保持壳形状并对齐或分布，"
                           "请使用上方的「UV 壳」。按接缝对齐时，请在 UV 编辑器选择接缝一侧的两个相邻 UV。")
        px = self.toggle("fit_pixels", "像素", "按像素网格贴合；关闭时使用设置里的 U/V 网格细分。")
        multi = self.toggle("fit_multi", "逐壳", "为每个壳或独立选区分别贴合网格。")
        self.strips((("拉直与网格", ar.STRAIGHT), ("贴合网格", (px, multi) + ar.FIT)))
        flip = self.choice("flip_space", (("局部","Local"),("逐壳","Multi"),("图块","Tile"),("世界","World")),
                           "翻转基准：选区局部、每个壳、所在图块或世界 UV 原点")
        self.strips((("翻转", (flip,) + ar.FLIP), ("对称堆叠", ar.SYMMETRY)))
        crush = self.toggle("crush", "压平", "将元素压到对齐线；关闭时保留每个元素的形状。")
        self.strips((("对齐", (crush,) + ar.ALIGN), ("按边对齐壳", ar.ISLAND_ALIGN)))
        gap = self.choice("gap_mode", (("像素","Pixel"),("UV","Real"),("自动","Available")),
                          "相邻元素净间距：像素、UV 单位或现有可用空间")
        gap_value = W.QStackedWidget()
        gap_value.setFixedWidth(42)
        gap_value.addWidget(self.field("gap_px", 0, 65536, "间距（像素）"))
        gap_value.addWidget(self.field("gap_uv", 0.0, 1000.0, "间距（UV 单位）", decimals=4))
        gap_value.addWidget(label("自动", "muted"))
        gap_value.setCurrentIndex(gap.currentIndex())
        gap_value.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Fixed)
        gap_value.setFixedHeight(max(gap_value.widget(i).sizeHint().height() for i in range(gap_value.count())))
        gap.currentIndexChanged.connect(gap_value.setCurrentIndex)
        group = self.toggle("group_mode", "启用", "分布时将已分组的壳作为整体。")
        self.strips((("均分分布", ar.DISTRIBUTE), ("等距间距", (gap, gap_value) + ar.GAP),
                     ("按组", (group,))))
        self.native_header("相似拓扑复制与堆叠",
                           "先选源壳，再加选目标壳。需要固定参考时点「取源」。底部图标从左到右是选择相似、"
                           "更新 UV、堆叠、堆叠并分组。「全部可见」指已选模型中的所有壳，相似度容差越小匹配越严格。")
        self.flow.addWidget(label("匹配设置", "stripTitle"))
        for title, key, choices, tip in (
            ("拓扑基准","topology",(("切缝后","Cut"),("原始三维","Uncut")), "按已切 UV 拓扑或原始三维拓扑比较"),
            ("对称匹配","orientation",(("同向与镜像","Both"),("仅同向","Straight"),("仅镜像","Symmetric")),
             "匹配同向、镜像或两种方向"),
            ("源壳范围","source_mode",(("首壳 → 当前选区","first"),
             ("首壳 → 全部可见","visible"),("选区 → 全部可见","sources"),("选区内互配","auto")),
             "指定源壳与候选范围。「全部可见」指已选模型内的所有壳。")):
            row = hbox()
            prompt = label(title)
            prompt.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
            row.addWidget(prompt, 3)
            if key == "source_mode":
                self.source_button = button("取源", "记住所选的一个 UV 壳。再次点击可清除固定源。", self.pick_source, "quiet")
                row.addWidget(self.source_button)
            choice = self.choice(key, choices, tip)
            if key == "source_mode":
                choice.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
                choice.setMinimumContentsLength(6)
                choice.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
                row.addWidget(choice, 5)
            else:
                row.addWidget(choice)
            self.flow.addLayout(row)
        row = hbox()
        row.addWidget(label("相似度容差"))
        slider = W.QSlider(C.Qt.Horizontal)
        slider.setMinimumWidth(30)
        slider.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
        slider.setRange(0, 10000)
        slider.setValue(round(self.prefs["similarity"]*10000))
        slider.setAccessibleName("相似度容差")
        slider.setToolTip("面积差异容差。0 为严格匹配。")
        field = self.field("similarity", 0., 1., "面积差异容差", decimals=4)
        field.setFixedWidth(67)
        field.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Fixed)
        field.setSingleStep(.001)
        slider.valueChanged.connect(lambda value: field.setValue(value/10000.))
        field.valueChanged.connect(lambda value: slider.setValue(round(value*10000)))
        row.addWidget(slider, 1)
        row.addWidget(field)
        self.flow.addLayout(row)
        self.strips((("操作", ar.TOPO),))

    def seam_page(self):
        self.flow.addWidget(label("自动切缝算法", "stripTitle"))
        row = hbox(spacing=2)
        self.algorithm_group = W.QButtonGroup(self)
        self.algorithms, self.algorithm_pages = {}, {}
        for key, title, tip, _ in autoseams.TOOLS:
            item = W.QToolButton()
            item.setObjectName("algorithm")
            item.setFocusPolicy(C.Qt.NoFocus)
            item.setCheckable(True)
            item.setText(title)
            item.setAccessibleName(title)
            item.setToolTip(title + " · " + tip)
            item.setIcon(self.atlas.icon("seam_"+key))
            item.setIconSize(C.QSize(27,27))
            item.setToolButtonStyle(C.Qt.ToolButtonIconOnly if self.atlas.path else C.Qt.ToolButtonTextOnly)
            item.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
            item.clicked.connect(lambda checked=False, k=key: self.choose_algorithm(k))
            self.algorithm_group.addButton(item)
            self.algorithms[key] = item
            row.addWidget(item,1)
        self.flow.addLayout(row)
        self.flow.addWidget(label("算法参数", "stripTitle"))
        for key, _, _, _ in autoseams.TOOLS:
            page = W.QWidget()
            opts = W.QVBoxLayout(page)
            opts.setContentsMargins(0,0,0,0)
            opts.setSpacing(3)
            self.algorithm_pages[key] = page
            self.flow.addWidget(page)
            self.algorithm_options(key, opts)
        self.flow.addWidget(label("重叠检测与拉伸限制", "stripTitle"))
        row = hbox()
        check = self.toggle("seam_check","启用","检测重叠与拉伸，必要时增补切线。")
        row.addWidget(check)
        stretch_label = label("拉伸限制")
        stretch_label.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
        row.addWidget(stretch_label,1)
        quality = self.field("seam_quality",0.,1.,"拉伸限制强度",decimals=3)
        quality.setFixedWidth(65)
        quality.setSizePolicy(W.QSizePolicy.Fixed,W.QSizePolicy.Fixed)
        quality.setSingleStep(.05)
        row.addWidget(quality)
        check.toggled.connect(quality.setEnabled)
        quality.setEnabled(check.isChecked())
        self.flow.addLayout(row)
        show = W.QCheckBox("显示高级选项")
        show.setToolTip("显示自动切缝高级选项")
        show.setChecked(self.prefs["seam_advanced"])
        show.toggled.connect(lambda on: self.save_field("seam_advanced",on))
        self.fields["seam_advanced"] = show
        self.flow.addWidget(show,0,C.Qt.AlignRight)
        advanced = W.QWidget()
        advanced.setSizePolicy(W.QSizePolicy.Preferred,W.QSizePolicy.Fixed)
        layout = W.QVBoxLayout(advanced)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(4)
        self.advanced_options(layout)
        self.flow.addWidget(advanced)
        advanced.setVisible(show.isChecked())
        show.toggled.connect(advanced.setVisible)
        self.strips((("执行自动切缝",tuple(autoseams.ACTIONS)),))
        current = self.prefs["seam_tool"]
        self.choose_algorithm(current if current in self.algorithms else "pelt", save=False)

    def choose_algorithm(self, key, save=True):
        self.algorithms[key].setChecked(True)
        for name, page in self.algorithm_pages.items():
            page.setVisible(name == key)
        if save:
            self.save_field("seam_tool",key)

    def algorithm_options(self, key, layout):
        row = hbox()
        if key == "pelt":
            row.addWidget(self.toggle("seam_open","骨架开口","连接骨架末端，生成开口切线。"))
            row.addStretch()
            for name, text in (("trunk","主干"),("branch","分支"),("leaf","叶端")):
                row.addWidget(self.toggle("seam_"+name,text,"选择骨架的"+text+"截面。"))
        elif key == "sharp":
            row.addWidget(label("夹角阈值"),1)
            field = self.field("seam_angle",0.,180.,"相邻面法线夹角阈值","°",1)
            field.setFixedWidth(76)
            field.setSizePolicy(W.QSizePolicy.Fixed,W.QSizePolicy.Fixed)
            row.addWidget(field)
        elif key == "mosaic":
            row.addWidget(label("分割强度"))
            force = self.field("seam_force",0.,1.,"马赛克分割强度",decimals=3)
            force.setSingleStep(.05)
            row.addWidget(force,1)
            presets = W.QPushButton("强度预设")
            menu = W.QMenu(presets)
            for title,value in autoseams.FORCE_PRESETS:
                menu.addAction(title).triggered.connect(lambda checked=False,v=value: force.setValue(v))
            presets.setMenu(menu)
            row.addWidget(presets)
            row.addWidget(self.toggle("seam_fit_cones","锥面拟合","拟合圆柱面和锥面。"))
            row.addWidget(self.toggle("seam_straighten","直边","拉直分区的边界。"))
            layout.addLayout(row)
            row = hbox()
            manual = self.toggle("seam_manual","指定壳数","按每个输入壳的指定分块数进行马赛克分割。")
            row.addWidget(manual)
            count = self.field("seam_count",1,65536,"每个输入壳的目标分块数")
            row.addWidget(count,1)
            row.addWidget(label("最小面数"))
            row.addWidget(self.field("seam_min_faces",1,1000000,"允许继续分割的最小面数"),1)
            def manual_count(on):
                count.setEnabled(on)
                force.setEnabled(not on)
                presets.setEnabled(not on)
            manual.toggled.connect(manual_count)
            manual_count(manual.isChecked())
        elif key == "box":
            grid = W.QGridLayout()
            grid.setContentsMargins(0,0,0,0)
            grid.setSpacing(2)
            for i,edge in enumerate(autoseams.BOX_EDGES):
                short = edge.replace("P","+").replace("M","−")
                item = W.QPushButton(short)
                item.setObjectName("switch")
                item.setFocusPolicy(C.Qt.NoFocus)
                item.setToolTip("选择虚拟盒 "+short+" 两面的交界。")
                item.setCheckable(True)
                item.setChecked(bool(self.prefs["seam_box_mask"] & (1<<i)))
                item.toggled.connect(lambda checked, bit=1<<i: self.save_field("seam_box_mask",
                                     self.prefs["seam_box_mask"] | bit if checked else self.prefs["seam_box_mask"] & ~bit))
                grid.addWidget(item,i//4,i%4)
            layout.addLayout(grid)
            return
        else:
            row.addWidget(label("沿边路径连接孔洞边界" if key=="gaps" else "沿贯穿孔洞生成切线","muted"))
        layout.addLayout(row)

    def advanced_options(self, layout):
        row = hbox()
        row.addWidget(label("细节降噪"))
        choice = self.choice("seam_smooth",(("关闭","Off"),("开启","On"),("顶点色 R","Map")),
                             "顶点色模式使用所选模型当前颜色集的红通道控制降噪权重。")
        row.addWidget(choice)
        row.addWidget(label("混合"))
        mix = self.field("seam_mix",0.,1.,"降噪强度",decimals=2)
        mix.setSingleStep(.05)
        row.addWidget(mix,1)
        row.addWidget(label("迭代"))
        iters = self.field("seam_iterations",1,100,"降噪迭代次数")
        row.addWidget(iters,1)
        def smoothing(index):
            mix.setEnabled(index>0)
            iters.setEnabled(index>0)
        choice.currentIndexChanged.connect(smoothing)
        smoothing(choice.currentIndex())
        layout.addLayout(row)
        row = hbox()
        for key, title, tip in (("seam_handles","切开环柄","切开环柄"),
                               ("seam_gaps","连接开口","连接开口"),("seam_cylinders","切开圆柱","沿四边环线打开圆柱和挤出结构")):
            row.addWidget(self.toggle(key,title,tip),1)
        layout.addLayout(row)
        for key,title,tip,controls in (
            ("seam_reweld","自动回焊","在满足阈值时重新焊接多余切线。",
             (("seam_threshold","阈值",0.,100.,3),("seam_polymax","面数",1,1000000,None),("seam_lengthmax","长度",0.,10000.,3))),
            ("seam_limit","尺寸切分","再次切分相对长度过大的壳。",
             (("seam_ratio","长度比",.01,10000.,2),))):
            row = hbox()
            toggle = self.toggle(key,title,tip)
            row.addWidget(toggle)
            for field_key,text,low,high,decimals in controls:
                row.addWidget(label(text))
                field = self.field(field_key,low,high,title+" "+text,decimals=decimals)
                row.addWidget(field,1)
                field.setEnabled(toggle.isChecked())
                toggle.toggled.connect(field.setEnabled)
            layout.addLayout(row)
        row = hbox()
        row.addWidget(label("检测展开"))
        row.addWidget(self.choice("seam_flatten",(("自动","Auto"),("展开","Unfold"),("平均法线","Average"),("盒式投影","Box")),
                                  "检测重叠与拉伸时的展开方式。"))
        row.addWidget(self.toggle("seam_fill","补孔","展开计算时临时填补边界孔洞。"),1)
        row.addWidget(self.toggle("seam_prevent","防翻转与重叠","展开时防止三角翻转和边界自交。"),1)
        layout.addLayout(row)

    def reload_icons(self, executable):
        self.atlas = glyphs.Atlas(executable)
        for key, item in self.actions.items():
            item.setIcon(self.atlas.icon(key))
            if item.objectName() == "sprite":
                item.setText(ACTIONS[key][0] if self.atlas.path else ACTIONS[key][0][:2])
                item.setToolButtonStyle(C.Qt.ToolButtonIconOnly if self.atlas.path else C.Qt.ToolButtonTextOnly)
        for key,item in self.algorithms.items():
            item.setIcon(self.atlas.icon("seam_"+key))
            item.setToolButtonStyle(C.Qt.ToolButtonIconOnly if self.atlas.path else C.Qt.ToolButtonTextOnly)

    def section(self, text):
        row = hbox()
        row.setContentsMargins(0, 4, 0, 0)
        row.addWidget(label(text, "sectionTitle"))
        rule = W.QFrame()
        rule.setObjectName("rule")
        rule.setFixedHeight(1)
        row.addWidget(rule, 1)
        self.flow.addLayout(row)
        return row

    def field(self, key, low, high, tip, suffix="", decimals=None):
        field = number(self.prefs[key], low, high, tip, suffix, decimals)
        self.fields[key] = field
        field.valueChanged.connect(lambda value: self.save_field(key, value))
        return field

    def action(self, key, style="action"):
        title, tip = ACTIONS[key]
        item = W.QToolButton()
        item.setObjectName(style)
        item.setFocusPolicy(C.Qt.NoFocus)
        mark_color = mark_display.MARK_COLORS.get(scope.MARKS.get(key))
        if mark_color:
            item.setStyleSheet("QToolButton:enabled { border-bottom: 2px solid %s; }" % mark_color)
        item.setText(title)
        item.setToolTip(tip)
        item.setAccessibleName(title)
        item.setCursor(C.Qt.PointingHandCursor)
        item.setIcon(self.atlas.icon(key))
        item.setIconSize(C.QSize(21, 21) if style in ("primary","tile") else C.QSize(15, 15))
        if style == "sprite":
            item.setText(title[:2] if not self.atlas.path else title)
            item.setIconSize(C.QSize(25, 25))
            item.setToolButtonStyle(C.Qt.ToolButtonIconOnly if self.atlas.path else C.Qt.ToolButtonTextOnly)
            item.setMinimumWidth(23)
        elif style == "rotation":
            item.setIconSize(C.QSize(20,20))
            item.setToolButtonStyle(C.Qt.ToolButtonTextBesideIcon)
        elif style in ("primary", "tile"):
            item.setToolButtonStyle(C.Qt.ToolButtonTextUnderIcon)
        elif style == "small":
            item.setToolButtonStyle(C.Qt.ToolButtonTextOnly)
        else:
            item.setToolButtonStyle(C.Qt.ToolButtonTextBesideIcon)
        item.setSizePolicy(W.QSizePolicy.Ignored if style != "small" else W.QSizePolicy.Fixed, W.QSizePolicy.Fixed)
        item.clicked.connect(lambda _checked=False: self.start(key))
        self.actions[key] = item
        return item

    def action_row(self, modes, style="action"):
        row = hbox()
        for mode in modes:
            row.addWidget(self.action(mode, style), 1)
        self.flow.addLayout(row)

    def set_group_chips(self, groups):
        sig = tuple((g["token"], g["label"], g["color"], g["count"], g["selected"], g["locked"], g["mode"])
                    for g in groups)
        if sig == self._group_chip_sig:
            return
        self._group_chip_sig = sig
        while self.group_bar_layout.count():
            item = self.group_bar_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not groups:
            self.group_bar.hide()
            return
        per_row = 4
        for start in range(0, len(groups), per_row):
            chunk = groups[start:start + per_row]
            row_widget = W.QWidget(self.group_bar)
            row = hbox(row_widget, 3)
            for g in chunk:
                color = g["color"]
                selected = g["selected"]
                mode_name = "已锁定" if g["locked"] else ar.GROUP_MODE_NAMES.get(g["mode"], g["mode"])
                tip = "%s · %s · %d 个壳\n点击选中整组（Shift 加选/切换 · Ctrl 减选）" % (
                    g["label"], mode_name, g["count"]
                )
                chip = W.QToolButton(row_widget)
                chip.setFocusPolicy(C.Qt.NoFocus)
                chip.setText("%s · %d" % (g["label"], g["count"]))
                chip.setToolTip(tip)
                chip.setAccessibleName(g["label"])
                chip.setCursor(C.Qt.PointingHandCursor)
                chip.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
                if selected:
                    chip.setStyleSheet(
                        "QToolButton { color: #ffffff; font-size: 11px; font-weight: 600; "
                        "background: #3d484d; border: 1.5px solid %s; border-left: 5px solid %s; "
                        "border-radius: 3px; min-height: 21px; padding: 0px 4px; }"
                        "QToolButton:hover { background: #4b585e; }" % (color, color)
                    )
                else:
                    chip.setStyleSheet(
                        "QToolButton { color: #dfe4e4; font-size: 11px; "
                        "background: #2c3134; border: 1px solid #41484b; border-left: 4px solid %s; "
                        "border-radius: 3px; min-height: 21px; padding: 0px 4px; }"
                        "QToolButton:hover { background: #3b4246; border-color: %s; }" % (color, color)
                    )
                tok = g["token"]
                lbl = g["label"]
                chip.clicked.connect(lambda _checked=False, t=tok, lb=lbl: self._click_group_chip(t, lb))
                row.addWidget(chip, 1)
            for _ in range(per_row - len(chunk)):
                row.addStretch(1)
            self.group_bar_layout.addWidget(row_widget)
        self.group_bar.show()

    def _click_group_chip(self, token, label):
        mods = W.QApplication.keyboardModifiers()
        shift = bool(mods & C.Qt.ShiftModifier)
        ctrl = bool(mods & C.Qt.ControlModifier)
        sel_mode = "add" if (shift and ctrl) else "deselect" if ctrl else "toggle" if shift else "replace"
        self.select_group_token(token, sel_mode, label)
