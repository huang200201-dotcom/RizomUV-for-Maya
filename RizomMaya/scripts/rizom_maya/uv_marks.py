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

from . import mark_display
from .mark_display import EDGE_COLORS, edge_segments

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
        self.bounds = None
        self.clip = None

    def place(self, canvas):
        rect = QtCore.QRect(canvas.mapToGlobal(QtCore.QPoint(0,0)), canvas.size())
        if self.geometry() != rect:
            self.setGeometry(rect)
        # A sibling Maya tool/dialog may overlap a docked canvas. Restrict the
        # independent compositor surface to the part of the editor still exposed.
        visible = canvas.visibleRegion()
        owner = canvas.window()
        for window in (QtW.QApplication.activeWindow(), QtW.QApplication.activePopupWidget(),
                       QtW.QApplication.activeModalWidget()):
            if (window is not None and window not in (self,owner) and window.isVisible()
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
        if not self.bounds:
            return
        left, right, bottom, top = self.bounds
        sx, sy = self.width() / (right-left), self.height() / (top-bottom)
        p = QtGui.QPainter(self)
        try:
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            for kind, lines in self.lines.items():
                pen = QtGui.QPen(QtGui.QColor(EDGE_COLORS[kind]))
                pen.setWidthF(2.5)
                p.setPen(pen)
                p.drawLines([QtCore.QLineF((u-left)*sx, (top-v)*sy, (x-left)*sx, (top-y)*sy)
                             for u,v,x,y in lines])
        finally:
            p.end()


class _View:
    def __init__(self, editor, stack, canvas):
        self.editor, self.stack, self.canvas = editor, stack, canvas
        self.layer = _Layer(canvas)
        self.context = None
        self.context_name = None
        self.uv_rect = [om1.MScriptUtil() for _ in range(4)]
        for ptr in self.uv_rect:
            ptr.createFromDouble(float("nan"))
        self.pointers = [ptr.asDoublePtr() for ptr in self.uv_rect]
        self.shapes = None

    def bounds(self):
        if self.context is None:
            return None
        for ptr in self.pointers:
            om1.MScriptUtil.setDouble(ptr, float("nan"))
        self.context.viewRect(*self.pointers)
        rect = tuple(om1.MScriptUtil.getDouble(ptr) for ptr in self.pointers)
        if all(map(math.isfinite,rect)) and rect[1] > rect[0] and rect[3] > rect[2]:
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
        if isValid(self.layer):
            self.layer.hide()
            self.layer.deleteLater()
        self.context = None
        if self.context_name and cmds.contextInfo(self.context_name,exists=True):
            _command("deleteUI -toolContext " + self.context_name)


class _Service:
    def __init__(self):
        self.views = {}
        self.cache = {}
        self.nodes = {}
        self.callbacks = []
        self.refreshing = False
        self.scan_after = 0
        self.dirty_shapes = set()
        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self.tick)
        self.registered = False
        self.timer.start(250)
        event_names = set(om.MEventMessage.getEventNames())
        for event in ("SelectionChanged", "Undo", "Redo", "polyUVSetChanged"):
            if event in event_names:
                self.callbacks.append(om.MEventMessage.addEventCallback(event, self.invalidate))
        for event in (om.MSceneMessage.kBeforeNew, om.MSceneMessage.kBeforeOpen):
            self.callbacks.append(om.MSceneMessage.addCallback(event, self.scene_change))

    def _forget(self, shape):
        handle, callback = self.nodes.pop(shape)
        try:
            om.MMessage.removeCallback(callback)
        except RuntimeError:
            pass  # Maya can already have removed a callback on a deleted node.
        self.cache.pop(shape, None)
        mark_display.clear_cache(shape)

    def scene_change(self,*_):
        for shape in list(self.nodes):
            self._forget(shape)
        self.invalidate()

    def invalidate(self,*_):
        self.cache.clear()
        mark_display.clear_cache()
        self.scan_after = 0
        for view in self.views.values():
            view.shapes = None
        if self.timer.isActive() and self.timer.interval()>40:
            self.timer.start(40)

    def _lines(self, shape, faces, coords_only=False):
        if shape in self.nodes and not self.nodes[shape][0].isValid():
            self._forget(shape)
        if shape not in self.nodes:
            node = om.MSelectionList().add(shape).getDependNode(0)
            def dirty(*unused):
                self.dirty_shapes.add(shape)
            self.nodes[shape] = (om.MObjectHandle(node), om.MNodeMessage.addNodeDirtyCallback(node, dirty))
        cached = self.cache.setdefault(shape, {})
        if faces not in cached:
            cached[faces] = edge_segments(shape, faces, coords_only=coords_only)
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
        scan = time.monotonic() >= self.scan_after
        editors = (cmds.getPanel(scriptType="polyTexturePlacementPanel") or []) if scan else tuple(self.views)
        if scan:
            self.scan_after = time.monotonic()+0.4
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
                control = cmds.textureWindow(editor,q=True,control=True)
                widget = mui.MQtUtil.findControl(control) if control else None
                if not widget:
                    continue
                stack = wrapInstance(int(widget),QtW.QWidget)
                canvas = next((w for w in stack.findChildren(QtW.QWidget)
                               if w.metaObject().className()=="QmayaGLWidget"),None)
                if canvas is None:
                    continue
                view = self.views[editor] = _View(editor, stack, canvas)
            layer, canvas = view.layer, view.canvas
            if not canvas.isVisible() or canvas.window().isMinimized():
                layer.hide()
                continue
            shapes = _sources(editor) if scan or view.shapes is None else view.shapes
            used.update(shape for shape,_ in shapes)
            if view.shapes != shapes or any(shape in dirty or shape not in self.cache for shape,_ in shapes):
                groups = {}
                for shape,faces in shapes:
                    for kind, lines in self._lines(shape, faces, coords_only=shape in dirty).items():
                        groups.setdefault(kind, []).extend(lines)
                layer.lines = groups
                view.shapes = shapes
                layer.update()
            if view.context is None and not self.registered and cmds.getPanel(withFocus=True) == editor:
                plugin = mpx.MFnPlugin(mpx.MFnPlugin.findPlugin("rizomMayaPlugin"))
                plugin.registerContextCommand(_COMMAND, lambda:mpx.asMPxPtr(_ContextCommand()))
                self.registered = True
            if self.registered and view.context is None:
                view.bind()
            if not layer.lines:
                layer.hide()
                continue
            bounds = view.bounds()
            if bounds is None:
                layer.hide()
                continue
            drawing = True
            layer.place(canvas)
            if bounds != layer.bounds:
                layer.bounds = bounds
                layer.update()
        for shape in self.nodes.keys() - used:
            self._forget(shape)
        interval = 33 if drawing else 250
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


def stop():
    global _service
    if _service is not None:
        service, _service = _service, None
        service.dispose()
