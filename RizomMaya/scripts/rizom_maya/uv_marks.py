"""Draw directional edge constraints over Maya's native UV editor."""
import math
import re
import time
from maya import cmds, OpenMaya as om1, OpenMayaMPx as mpx, OpenMayaUI as mui
from maya.api import OpenMaya as om

try:
    from PySide6 import QtCore, QtGui, QtWidgets as QtW
    from shiboken6 import isValid, wrapInstance
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets as QtW
    from shiboken2 import isValid, wrapInstance

from . import arrangement as ar, mark_display, scope
from .mark_display import (EDGE_COLORS, PIN_COLOR, SOLID_GROUP_MODES,
                           fast_mark_geometry, mark_geometry)

_COMMAND = "rizomUVMarkViewContext"
_TOOLS = {"selectSuperContext", "moveSuperContext", "RotateSuperContext", "scaleSuperContext"}
_service = None


class _ContextCommand(mpx.MPxContextCommand):
    instance = None

    def makeObj(self):
        _ContextCommand.instance = mpx.MPxTexContext()
        return mpx.asMPxPtr(_ContextCommand.instance)


def _command(text):
    om1.MGlobal.executeCommand(text, False, False)


def _editor_objects(editor):
    connection = cmds.textureWindow(editor, query=True, mainListConnection=True)
    if connection:
        objects = cmds.selectionConnection(connection, query=True, object=True) or []
    else:
        objects = cmds.ls(selection=True, objectsOnly=True, long=True) or []
        if cmds.selectMode(query=True, component=True):
            objects += cmds.ls(hilite=True, long=True) or []
    if not objects:
        return ()
    return tuple(sorted(set(cmds.ls(objects, dag=True, type="mesh", long=True,
                                    noIntermediate=True, visible=True) or [])))


def _sources(editor):
    shapes = _editor_objects(editor)
    if not cmds.textureWindow(editor, query=True, useFaceGroup=True):
        return tuple((shape, None) for shape in shapes)
    if cmds.optionVar(query="textureWindowShaderFacesMode") != 2:
        return ()
    visible = mark_display.isolated_faces()
    return tuple((shape, visible[shape]) for shape in shapes if shape in visible)


class _Layer(QtW.QWidget):
    def __init__(self, canvas):
        # An ordinary child widget replaces the Maya GPU canvas's backing store on Windows.
        # A transparent owned tool window is composed over it without receiving input.
        flags = (QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint |
                 QtCore.Qt.WindowTransparentForInput | QtCore.Qt.WindowDoesNotAcceptFocus)
        super().__init__(canvas, flags)
        self.setObjectName("rizomConstraintUVLines")
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(QtCore.Qt.NoFocus)
        self.lines = {}
        self.pins = ()
        self.groups = ()
        self.hover_token = None
        self.bounds = None
        self.clip = None
        self._pens = {}
        for kind, color in EDGE_COLORS.items():
            pen = QtGui.QPen(QtGui.QColor(color))
            pen.setWidthF(2.5)
            self._pens[kind] = pen
        self._pin_pen = QtGui.QPen(QtGui.QColor("#181A1F"))
        self._pin_pen.setWidthF(1.25)
        self._pin_brush = QtGui.QBrush(QtGui.QColor(PIN_COLOR))
        self._group_styles = {}
        self._badge_font = QtGui.QFont()
        self._badge_font.setPointSizeF(7.5)
        self._badge_font.setBold(True)
        self._badge_text_pen = QtGui.QPen(QtGui.QColor("#111317"))
        self._badge_hi_pen = QtGui.QPen(QtGui.QColor("#FFFFFF"))
        self._badge_hi_pen.setWidthF(1.4)

    def _style_for(self, color_hex, solid, selected, hovered):
        key = (color_hex, solid, selected, hovered)
        style = self._group_styles.get(key)
        if style is None:
            qc = QtGui.QColor(color_hex)
            pen = QtGui.QPen(qc.lighter(115) if (selected or hovered) else qc)
            pen.setWidthF(2.4 if selected else (1.9 if (solid or hovered) else 1.5))
            pen.setStyle(QtCore.Qt.SolidLine if solid else QtCore.Qt.DashLine)
            fill = QtGui.QColor(qc)
            fill.setAlpha(42 if selected else (28 if (solid or hovered) else 16))
            badge = QtGui.QColor(qc.lighter(112) if (selected or hovered) else qc)
            badge.setAlpha(240 if (selected or hovered) else 225)
            style = (pen, QtGui.QBrush(fill), QtGui.QBrush(badge))
            self._group_styles[key] = style
        return style

    def _group_geometry(self, item, left, top, sx, sy):
        token, mode, locked, color_hex, label, selected, u0, v0, u1, v1 = item
        pad = 3.0
        x0 = (u0 - left) * sx - pad
        y0 = (top - v1) * sy - pad
        x1 = (u1 - left) * sx + pad
        y1 = (top - v0) * sy + pad
        rect = QtCore.QRectF(x0, y0, max(6.0, x1 - x0), max(6.0, y1 - y0))
        bw = max(18.0, len(label) * 7.2 + 8.0)
        bh = 15.0
        by = rect.top() - bh - 1.0
        if by < 2.0:
            by = rect.top() + 2.0
        badge = QtCore.QRectF(rect.left(), by, bw, bh)
        return rect, badge

    def badge_at(self, px, py):
        if not self.bounds or not self.groups or self.width() <= 0 or self.height() <= 0:
            return None
        left, right, bottom, top = self.bounds
        sx, sy = self.width() / (right - left), self.height() / (top - bottom)
        pt = QtCore.QPointF(px, py)
        for item in reversed(self.groups):
            _, badge = self._group_geometry(item, left, top, sx, sy)
            if badge.adjusted(-2.0, -2.0, 2.0, 2.0).contains(pt):
                return item[0]
        return None

    def place(self, canvas):
        rect = QtCore.QRect(canvas.mapToGlobal(QtCore.QPoint(0, 0)), canvas.size())
        if self.geometry() != rect:
            self.setGeometry(rect)
        # A sibling Maya tool/dialog may overlap a docked canvas. Restrict the
        # independent compositor surface to the part of the editor still exposed.
        visible = canvas.visibleRegion()
        owner = canvas.window()
        for window in (QtW.QApplication.activeWindow(), QtW.QApplication.activePopupWidget(),
                       QtW.QApplication.activeModalWidget()):
            if (window is not None and window not in (self, owner) and window.isVisible()
                    and not window.isAncestorOf(canvas)):
                cover = rect.intersected(window.frameGeometry())
                if not cover.isEmpty():
                    # Maya can activate its main window while a floating UV editor
                    # stays in front of it (for example when reopening a scene).
                    hit = QtW.QApplication.widgetAt(cover.center())
                    if hit is not None and hit.window() == window:
                        visible -= QtGui.QRegion(cover.translated(-rect.topLeft()))
        if visible.isEmpty():
            self.hide()
            return
        if self.clip != visible:
            self.clip = visible
            if visible == QtGui.QRegion(canvas.rect()):
                self.clearMask()
            else:
                self.setMask(visible)
        if not self.isVisible():
            self.show()

    def paintEvent(self, event):
        if not self.bounds or (not self.lines and not self.pins and not self.groups):
            return
        left, right, bottom, top = self.bounds
        sx, sy = self.width() / (right - left), self.height() / (top - bottom)
        QLineF = QtCore.QLineF
        QPointF = QtCore.QPointF
        QRectF = QtCore.QRectF
        p = QtGui.QPainter(self)
        try:
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            if self.groups:
                p.setFont(self._badge_font)
                for item in self.groups:
                    token, mode, locked, color_hex, label, selected, _u0, _v0, _u1, _v1 = item
                    hovered = token == self.hover_token
                    solid = locked or mode in SOLID_GROUP_MODES
                    pen, fill_brush, badge_brush = self._style_for(color_hex, solid, selected, hovered)
                    rect, badge = self._group_geometry(item, left, top, sx, sy)
                    p.setPen(pen)
                    p.setBrush(fill_brush)
                    p.drawRoundedRect(rect, 3.0, 3.0)
                    p.setPen(self._badge_hi_pen if (selected or hovered) else QtCore.Qt.NoPen)
                    p.setBrush(badge_brush)
                    p.drawRoundedRect(badge, 3.0, 3.0)
                    p.setPen(self._badge_text_pen)
                    p.drawText(badge, QtCore.Qt.AlignCenter, label)
            for kind, lines in self.lines.items():
                p.setPen(self._pens[kind])
                p.drawLines([QLineF((u - left) * sx, (top - v) * sy, (x - left) * sx, (top - y) * sy)
                             for u, v, x, y in lines])
            if self.pins:
                p.setPen(self._pin_pen)
                p.setBrush(self._pin_brush)
                r = 4.0
                for u, v in self.pins:
                    p.drawEllipse(QPointF((u - left) * sx, (top - v) * sy), r, r)
        finally:
            p.end()


class _CanvasFilter(QtCore.QObject):
    """Synchronize the overlay with the UV editor's live paint/drag/wheel events."""

    def __init__(self, service, view):
        super().__init__()
        self._service = service
        self._view = view
        self._swallow_release = False
        self._press_info = None

    def eventFilter(self, obj, event):
        etype = event.type()
        if (etype == QtCore.QEvent.MouseButtonPress and obj is self._view.canvas
                and event.button() == QtCore.Qt.LeftButton
                and not (event.modifiers() & QtCore.Qt.AltModifier)):
            pos = event.position() if hasattr(event, "position") else event.localPos()
            hit = self._view.layer.badge_at(pos.x(), pos.y()) if isValid(self._view.layer) else None
            if hit is not None:
                self._swallow_release = True
                mods = event.modifiers()
                shift = bool(mods & QtCore.Qt.ShiftModifier)
                ctrl = bool(mods & QtCore.Qt.ControlModifier)
                sel_mode = "add" if (shift and ctrl) else "deselect" if ctrl else "toggle" if shift else "replace"
                self._service.select_group_badge(self._view, hit, sel_mode)
                return True
            bounds = self._view.bounds()
            w, h = obj.width(), obj.height()
            if bounds is not None and w > 0 and h > 0:
                left, right, bottom, top = bounds
                px_u = (right - left) / w
                px_v = (top - bottom) / h
                u = left + pos.x() * px_u
                v = top - pos.y() * px_v
                mods = event.modifiers()
                shift = bool(mods & QtCore.Qt.ShiftModifier)
                ctrl = bool(mods & QtCore.Qt.ControlModifier)
                is_replace = not (shift or ctrl)
                self._service.record_uv_click(u, v, is_replace)
                if not (ctrl and not shift):
                    self._service.begin_uv_gesture(("click", u, v, px_u, px_v), is_replace)
                    self._press_info = (pos.x(), pos.y(), u, v, px_u, px_v, is_replace)
                else:
                    self._service.touch_uv_gesture()
                    self._press_info = None
            elif w > 0 and h > 0:
                mods = event.modifiers()
                shift = bool(mods & QtCore.Qt.ShiftModifier)
                ctrl = bool(mods & QtCore.Qt.ControlModifier)
                is_replace = not (shift or ctrl)
                self._service.touch_uv_gesture()
                self._press_info = ("pending", pos.x(), pos.y(), w, h, is_replace, ctrl and not shift)
        elif (etype == QtCore.QEvent.MouseButtonDblClick and obj is self._view.canvas
                and event.button() == QtCore.Qt.LeftButton
                and not (event.modifiers() & QtCore.Qt.AltModifier)):
            self._service.touch_uv_gesture()
        elif (etype == QtCore.QEvent.MouseButtonRelease and obj is self._view.canvas
                and event.button() == QtCore.Qt.LeftButton):
            if self._swallow_release:
                self._swallow_release = False
                return True
            if self._press_info is not None:
                info = self._press_info
                self._press_info = None
                pos = event.position() if hasattr(event, "position") else event.localPos()
                if info[0] == "pending":
                    _, x0, y0, w0, h0, is_rep, is_desel = info
                    x1, y1 = pos.x(), pos.y()
                    self._service.touch_uv_gesture()
                    if not is_desel:
                        view, svc = self._view, self._service
                        def _resolve_cold():
                            svc.tick()
                            b = view.bounds()
                            if b is None or not isValid(view.canvas):
                                return
                            cw, ch = view.canvas.width() or w0, view.canvas.height() or h0
                            if cw <= 0 or ch <= 0:
                                return
                            left, right, bottom, top = b
                            pu = (right - left) / cw
                            pv = (top - bottom) / ch
                            u0 = left + x0 * pu
                            v0 = top - y0 * pv
                            svc.record_uv_click(u0, v0, is_rep)
                            if math.hypot(x1 - x0, y1 - y0) > 6.0:
                                u1 = left + x1 * pu
                                v1 = top - y1 * pv
                                svc.begin_uv_gesture(("box", min(u0, u1), min(v0, v1), max(u0, u1), max(v0, v1), pu, pv), is_rep)
                            else:
                                svc.begin_uv_gesture(("click", u0, v0, pu, pv), is_rep)
                        QtCore.QTimer.singleShot(0, _resolve_cold)
                else:
                    x0, y0, u0, v0, px_u, px_v, _is_rep = info
                    bounds = self._view.bounds()
                    w, h = obj.width(), obj.height()
                    if bounds is not None and w > 0 and h > 0 and math.hypot(pos.x() - x0, pos.y() - y0) > 6.0:
                        left, right, bottom, top = bounds
                        u1 = left + (pos.x() / w) * (right - left)
                        v1 = top - (pos.y() / h) * (top - bottom)
                        self._service.update_last_uv_gesture(
                            ("box", min(u0, u1), min(v0, v1), max(u0, u1), max(v0, v1), px_u, px_v)
                        )
                    else:
                        self._service.touch_uv_gesture()
        if etype in (QtCore.QEvent.Move, QtCore.QEvent.Resize):
            self._view.needs_place = True
            self._service.request_fast_sync()
        elif etype == QtCore.QEvent.Paint:
            self._service.sync_now()
            self._service.request_fast_sync()
        elif etype in (QtCore.QEvent.Wheel, QtCore.QEvent.MouseButtonRelease):
            self._service.request_fast_sync()
        elif etype == QtCore.QEvent.MouseMove:
            if event.buttons():
                self._service.request_fast_sync()
            elif obj is self._view.canvas and isValid(self._view.layer) and self._view.layer.groups:
                pos = event.position() if hasattr(event, "position") else event.localPos()
                hit = self._view.layer.badge_at(pos.x(), pos.y())
                if hit != self._view.layer.hover_token:
                    self._view.layer.hover_token = hit
                    if self._view.layer.isVisible():
                        self._view.layer.repaint()
        return False


class _View:
    def __init__(self, editor, stack, canvas, service):
        self.editor, self.stack, self.canvas = editor, stack, canvas
        self.window = canvas.window()
        self.layer = _Layer(canvas)
        self.context = None
        self.context_name = None
        self.uv_rect = [om1.MScriptUtil() for _ in range(4)]
        for ptr in self.uv_rect:
            ptr.createFromDouble(float("nan"))
        self.pointers = [ptr.asDoublePtr() for ptr in self.uv_rect]
        self.shapes = None
        self.needs_place = True
        self._filter = _CanvasFilter(service, self)
        self.canvas.installEventFilter(self._filter)
        if self.window is not None and self.window is not self.canvas:
            self.window.installEventFilter(self._filter)

    def bounds(self):
        if self.context is None:
            return None
        for ptr in self.pointers:
            om1.MScriptUtil.setDouble(ptr, float("nan"))
        self.context.viewRect(*self.pointers)
        rect = tuple(om1.MScriptUtil.getDouble(ptr) for ptr in self.pointers)
        if all(map(math.isfinite, rect)) and rect[1] > rect[0] and rect[3] > rect[2]:
            return rect
        return None

    def bind(self):
        tool = cmds.currentCtx()
        app = QtW.QApplication
        if (tool not in _TOOLS or app.mouseButtons() or app.activeModalWidget() or app.activePopupWidget()
                or not re.fullmatch(r"[A-Za-z0-9_]+", self.editor)):
            return
        if cmds.getPanel(withFocus=True) != self.editor:
            return
        if self.context_name is None:
            self.context_name = om1.MGlobal.executeCommandStringResult(_COMMAND, False, False)
            self.context = _ContextCommand.instance
            _ContextCommand.instance = None
        # The SDK associates a texture context with its editor on first activation.
        # The association survives restoring the original tool, as well as pan and zoom.
        try:
            _command("setToolTo " + self.context_name)
        finally:
            if cmds.currentCtx() != tool:
                _command("setToolTo " + tool)

    def dispose(self):
        if isValid(self.canvas):
            self.canvas.removeEventFilter(self._filter)
        if self.window is not None and self.window is not self.canvas and isValid(self.window):
            self.window.removeEventFilter(self._filter)
        if isValid(self.layer):
            self.layer.hide()
            self.layer.deleteLater()
        self.context = None
        if self.context_name and cmds.contextInfo(self.context_name, exists=True):
            _command("deleteUI -toolContext " + self.context_name)


def _merge_group_boxes(box_lists, selected_tokens=()):
    merged = {}
    for boxes in box_lists:
        for token, mode, locked, color_hex, u0, v0, u1, v1 in boxes:
            prev = merged.get(token)
            if prev is None:
                merged[token] = [mode, locked, color_hex, u0, v0, u1, v1]
            else:
                prev[1] = prev[1] and locked
                if u0 < prev[3]: prev[3] = u0
                if v0 < prev[4]: prev[4] = v0
                if u1 > prev[5]: prev[5] = u1
                if v1 > prev[6]: prev[6] = v1
    out = []
    idx = 0
    for token, (mode, locked, color_hex, u0, v0, u1, v1) in merged.items():
        if token.startswith("__lock_"):
            label = "L"
        else:
            idx += 1
            label = ar.group_badge_text(idx, mode, locked)
        out.append((token, mode, locked, color_hex, label, token in selected_tokens, u0, v0, u1, v1))
    return tuple(out)


class _Service:
    def __init__(self):
        self.views = {}
        self.cache = {}
        self.nodes = {}
        self.callbacks = []
        self.refreshing = False
        self.scan_after = 0
        self.dirty_shapes = set()
        self.selected_tokens = frozenset()
        self._fast_scheduled = False
        self.last_uv_click = None
        self.last_replace_click = None
        self.uv_gestures = []
        self.last_uv_gesture_ts = 0.0
        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self.tick)
        self.registered = False
        self.timer.start(250)
        event_names = set(om.MEventMessage.getEventNames())
        for event in ("SelectionChanged", "Undo", "Redo", "polyUVSetChanged"):
            if event in event_names:
                cb = self._on_selection_changed if event == "SelectionChanged" else self.invalidate
                self.callbacks.append(om.MEventMessage.addEventCallback(event, cb))
        for event in (om.MSceneMessage.kBeforeNew, om.MSceneMessage.kBeforeOpen):
            self.callbacks.append(om.MSceneMessage.addCallback(event, self.scene_change))

    def _on_selection_changed(self, *_):
        if time.monotonic() - self.last_uv_gesture_ts > 0.45:
            self.uv_gestures = []
        self.invalidate()

    def record_uv_click(self, u, v, is_replace=True):
        now = time.monotonic()
        self.last_uv_click = (now, u, v)
        if is_replace:
            self.last_replace_click = (now, u, v)

    def begin_uv_gesture(self, gesture, is_replace=True):
        self.last_uv_gesture_ts = time.monotonic()
        if is_replace:
            self.uv_gestures = [gesture]
        else:
            self.uv_gestures.append(gesture)
            if len(self.uv_gestures) > 64:
                del self.uv_gestures[:-64]

    def update_last_uv_gesture(self, gesture):
        self.last_uv_gesture_ts = time.monotonic()
        if self.uv_gestures:
            self.uv_gestures[-1] = gesture
        else:
            self.uv_gestures = [gesture]

    def touch_uv_gesture(self):
        self.last_uv_gesture_ts = time.monotonic()

    def select_group_badge(self, view, token, mode="replace"):
        shapes = [shape for shape, _ in (view.shapes or ())]
        try:
            if scope.select_group_by_token(token, shapes=shapes, mode=mode):
                self.invalidate()
        except (RuntimeError, ValueError, TypeError):
            pass

    def _selected_tokens_for(self, shapes):
        if not shapes:
            return frozenset()
        try:
            groups = scope.list_groups_for_shapes([s for s, _ in shapes])
            return frozenset(g["token"] for g in groups if g["selected"])
        except (RuntimeError, ValueError, TypeError):
            return frozenset()

    def sync_now(self):
        if self.refreshing or not self.views:
            return
        self.refreshing = True
        try:
            self._sync_live()
        except (RuntimeError, ValueError, TypeError):
            pass
        finally:
            self.refreshing = False

    def request_fast_sync(self):
        if self._fast_scheduled or not self.views:
            return
        self._fast_scheduled = True
        QtCore.QTimer.singleShot(0, self._fast_tick)

    def _fast_tick(self):
        self._fast_scheduled = False
        self.sync_now()

    def _sync_live(self):
        """Zero-delay interactive refresh invoked right after canvas paint/drag/wheel/dirty."""
        dragging = bool(QtW.QApplication.mouseButtons())
        dirty, self.dirty_shapes = self.dirty_shapes, set()
        for shape in dirty:
            self.cache.pop(shape, None)
        for view in tuple(self.views.values()):
            if not isValid(view.canvas) or not isValid(view.layer):
                continue
            canvas, layer = view.canvas, view.layer
            if not canvas.isVisible() or canvas.window().isMinimized():
                if layer.isVisible():
                    layer.hide()
                continue
            if view.context is None or not view.shapes:
                continue
            need_marks = any(shape in dirty or shape not in self.cache for shape, _ in view.shapes)
            if not need_marks and dragging and (layer.lines or layer.pins or layer.groups):
                # During continuous UV drags, DG dirty may already be set; re-reading cached
                # UV coordinates takes ~0.03 ms and guarantees zero dropped drag frames.
                need_marks = True
            changed = False
            if need_marks:
                groups = {}
                pins = []
                box_lists = []
                for shape, faces in view.shapes:
                    edges, pts, boxes = fast_mark_geometry(shape, faces)
                    self.cache.setdefault(shape, {})[faces] = (edges, pts, boxes)
                    for kind, lines in edges.items():
                        groups.setdefault(kind, []).extend(lines)
                    if pts:
                        pins.extend(pts)
                    if boxes:
                        box_lists.append(boxes)
                pins_tuple = tuple(pins)
                group_boxes = _merge_group_boxes(box_lists, self.selected_tokens)
                if groups != layer.lines or pins_tuple != layer.pins or group_boxes != layer.groups:
                    layer.lines = groups
                    layer.pins = pins_tuple
                    layer.groups = group_boxes
                    changed = True
            if not layer.lines and not layer.pins and not layer.groups:
                if layer.isVisible():
                    layer.hide()
                continue
            bounds = view.bounds()
            if bounds is None:
                if layer.isVisible():
                    layer.hide()
                continue
            if bounds != layer.bounds:
                layer.bounds = bounds
                changed = True
            if view.needs_place or not layer.isVisible():
                layer.place(canvas)
                view.needs_place = False
            if changed and layer.isVisible():
                layer.repaint()

    def _forget(self, shape):
        handle, callback = self.nodes.pop(shape)
        try:
            om.MMessage.removeCallback(callback)
        except RuntimeError:
            pass  # Maya can already have removed a callback on a deleted node.
        self.cache.pop(shape, None)
        mark_display.clear_cache(shape)

    def scene_change(self, *_):
        self.uv_gestures = []
        self.last_uv_gesture_ts = 0.0
        for shape in list(self.nodes):
            self._forget(shape)
        self.invalidate()

    def invalidate(self, *_):
        self.cache.clear()
        mark_display.clear_cache()
        self.scan_after = 0
        for view in self.views.values():
            view.shapes = None
        if self.views:
            QtCore.QTimer.singleShot(0, self.tick)
        elif self.timer.isActive() and self.timer.interval() > 40:
            self.timer.start(40)

    def _marks(self, shape, faces, coords_only=False):
        if shape in self.nodes and not self.nodes[shape][0].isValid():
            self._forget(shape)
        if shape not in self.nodes:
            node = om.MSelectionList().add(shape).getDependNode(0)
            def dirty(*unused):
                self.dirty_shapes.add(shape)
                self.request_fast_sync()
            self.nodes[shape] = (om.MObjectHandle(node), om.MNodeMessage.addNodeDirtyCallback(node, dirty))
        cached = self.cache.setdefault(shape, {})
        if faces not in cached:
            cached[faces] = (fast_mark_geometry(shape, faces) if coords_only
                             else mark_geometry(shape, faces, coords_only=False))
        return cached[faces]

    def tick(self):
        if self.refreshing:
            return
        self.refreshing = True
        try:
            self._update()
        except (RuntimeError, ValueError, TypeError):
            # An editor or its shape can disappear during a workspace/scene transition.
            for view in tuple(self.views.values()):
                if isValid(view.layer):
                    view.layer.hide()
        finally:
            self.refreshing = False

    def _update(self):
        dragging = bool(QtW.QApplication.mouseButtons())
        scan = (not dragging) and time.monotonic() >= self.scan_after
        editors = (cmds.getPanel(scriptType="polyTexturePlacementPanel") or []) if scan else tuple(self.views)
        if scan:
            self.scan_after = time.monotonic() + 0.4
        for editor, view in tuple(self.views.items()):
            if editor not in editors or not isValid(view.canvas):
                self.views.pop(editor).dispose()
        used = set()
        drawing = False
        dirty, self.dirty_shapes = self.dirty_shapes, set()
        for shape in dirty:
            self.cache.pop(shape, None)
        for editor in editors:
            view = self.views.get(editor)
            if view is None:
                control = cmds.textureWindow(editor, q=True, control=True)
                widget = mui.MQtUtil.findControl(control) if control else None
                if not widget:
                    continue
                stack = wrapInstance(int(widget), QtW.QWidget)
                canvas = next((w for w in stack.findChildren(QtW.QWidget)
                               if w.metaObject().className() == "QmayaGLWidget"), None)
                if canvas is None:
                    continue
                view = self.views[editor] = _View(editor, stack, canvas, self)
            layer, canvas = view.layer, view.canvas
            if not canvas.isVisible() or canvas.window().isMinimized():
                layer.hide()
                continue
            shapes = _sources(editor) if scan or view.shapes is None else view.shapes
            used.update(shape for shape, _ in shapes)
            changed = False
            if view.shapes != shapes or any(shape in dirty or shape not in self.cache for shape, _ in shapes):
                groups = {}
                pins = []
                box_lists = []
                for shape, faces in shapes:
                    edges, pts, boxes = self._marks(shape, faces, coords_only=shape in dirty)
                    for kind, lines in edges.items():
                        groups.setdefault(kind, []).extend(lines)
                    if pts:
                        pins.extend(pts)
                    if boxes:
                        box_lists.append(boxes)
                pins_tuple = tuple(pins)
                self.selected_tokens = self._selected_tokens_for(shapes) if box_lists else frozenset()
                group_boxes = _merge_group_boxes(box_lists, self.selected_tokens)
                if groups != layer.lines or pins_tuple != layer.pins or group_boxes != layer.groups:
                    layer.lines = groups
                    layer.pins = pins_tuple
                    layer.groups = group_boxes
                    changed = True
                view.shapes = shapes
            if view.context is None and not self.registered and cmds.getPanel(withFocus=True) == editor:
                plugin = mpx.MFnPlugin(mpx.MFnPlugin.findPlugin("rizomMayaPlugin"))
                plugin.registerContextCommand(_COMMAND, lambda: mpx.asMPxPtr(_ContextCommand()))
                self.registered = True
            if self.registered and view.context is None:
                view.bind()
            if not layer.lines and not layer.pins and not layer.groups:
                layer.hide()
                continue
            bounds = view.bounds()
            if bounds is None:
                layer.hide()
                continue
            drawing = True
            if not dragging or view.needs_place or not layer.isVisible():
                layer.place(canvas)
                view.needs_place = False
            if bounds != layer.bounds:
                layer.bounds = bounds
                changed = True
            if changed and layer.isVisible():
                layer.repaint()
        for shape in self.nodes.keys() - used:
            self._forget(shape)
        # Interactive updates are event-driven; the timer only handles occlusion/panel housekeeping.
        interval = 100 if drawing else 250
        if self.timer.interval() != interval:
            self.timer.start(interval)

    def dispose(self):
        self.timer.stop()
        for shape in list(self.nodes):
            self._forget(shape)
        for cb in self.callbacks:
            om.MMessage.removeCallback(cb)
        for view in self.views.values():
            view.dispose()
        if self.registered:
            mpx.MFnPlugin(mpx.MFnPlugin.findPlugin("rizomMayaPlugin")).deregisterContextCommand(_COMMAND)


def start():
    global _service
    if _service is None and not cmds.about(batch=True):
        _service = _Service()


def invalidate():
    if _service is not None:
        _service.invalidate()


def recent_uv_click(max_age=0.8):
    """Return (u, v) of the most recent left-click in Maya's UV Editor, or None."""
    if _service is None or _service.last_uv_click is None:
        return None
    ts, u, v = _service.last_uv_click
    if time.monotonic() - ts <= max_age:
        return (u, v)
    return None


def last_replace_click():
    """Return (timestamp, u, v) of the latest non-modifier left-click in UV Editor, or None."""
    if _service is None:
        return None
    return _service.last_replace_click


def uv_edge_gestures():
    """Return tuple of active UV Editor click/marquee gestures for single-side seam disambiguation."""
    if _service is None or not _service.uv_gestures:
        return ()
    return tuple(_service.uv_gestures)


def clear_uv_gestures():
    if _service is not None:
        _service.uv_gestures = []
        _service.last_uv_gesture_ts = 0.0


def stop():
    global _service
    if _service is not None:
        service, _service = _service, None
        service.dispose()
