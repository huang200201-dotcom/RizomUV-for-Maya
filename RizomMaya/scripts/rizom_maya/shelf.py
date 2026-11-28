"""Install the RizomUV launcher on Maya's native shelf."""

import os
from pathlib import Path

from maya import cmds, mel

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets


TAG = "rizomMaya/openPanel"
MARKER = "# RizomMaya shelf shortcut"
COMMAND = (MARKER + "\nfrom maya import cmds\n"
           "if not cmds.pluginInfo('rizomMayaPlugin', query=True, loaded=True):\n"
           "    cmds.loadPlugin('rizomMayaPlugin.py', quiet=True)\n"
           "cmds.rizomUVPanel()")


def _user_directory(search_path, name):
    # A studio can supply several search directories. Keep our files in the user's preferences.
    paths = [Path(p) for p in search_path.split(os.pathsep) if p]
    return paths[0] if len(paths) == 1 else Path(cmds.internalVar(userPrefDir=True)) / name


def _button_image(pixmap):
    # Some versions of RizomUV place the 64px logo in the corner of a 256px icon.
    image = pixmap.toImage()
    left, top, right, bottom = image.width(), image.height(), -1, -1
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixel(x, y) >> 24:
                left, top = min(left, x), min(top, y)
                right, bottom = max(right, x), max(bottom, y)
    if right < left:
        return QtGui.QImage()
    logo = image.copy(left, top, right-left+1, bottom-top+1)
    logo = logo.scaled(58, 58, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
    canvas = QtGui.QImage(64, 64, QtGui.QImage.Format_ARGB32_Premultiplied)
    canvas.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(canvas)
    painter.drawImage((64-logo.width())//2, (64-logo.height())//2, logo)
    painter.end()
    return canvas


def _icon(executable):
    path = _user_directory(cmds.internalVar(userBitmapsDir=True), "icons") / "rizomMayaShelf.png"
    if executable and Path(executable).is_file():
        provider = QtWidgets.QFileIconProvider()
        icon = provider.icon(QtCore.QFileInfo(str(executable)))
        image = _button_image(icon.pixmap(64, 64))
        if not image.isNull():
            path.parent.mkdir(parents=True, exist_ok=True)
            output = QtCore.QSaveFile(str(path))
            if output.open(QtCore.QIODevice.WriteOnly):
                if image.save(output, "PNG"):
                    if output.commit():
                        return path.as_posix()
                else:
                    output.cancelWriting()
    return path.as_posix() if path.is_file() else ""


def install(executable, create=True):
    tabs = mel.eval('$rizomShelfTabs = $gShelfTopLevel')
    current = cmds.tabLayout(tabs, query=True, selectTab=True)
    if not current:
        cmds.warning("请先显示 Maya 工具架，再拖入安装脚本。")
        return
    # Look across tabs so dragging the installer again preserves the artist's button position.
    shelves = cmds.tabLayout(tabs, query=True, childArray=True) or []
    directory = _user_directory(cmds.internalVar(userShelfDir=True), "shelves")
    parent, button = tabs+"|"+current, None
    filenames = {}
    for index, name in enumerate(shelves, 1):
        shelf = tabs+"|"+name
        file_var = "shelfFile%d" % index
        filename = cmds.optionVar(query=file_var) if cmds.optionVar(exists=file_var) else None
        filenames[shelf] = Path(filename).stem if filename else "shelf_"+name
        children = cmds.shelfLayout(shelf, query=True, childArray=True) or []
        # Maya lazily builds the buttons of other tabs. Only load a saved shelf
        # that contains our launcher, or the current shelf before its first use.
        if not children:
            saved = directory / (filenames[shelf]+".mel")
            has_launcher = saved.is_file() and TAG.encode("ascii") in saved.read_bytes()
            if has_launcher or (name == current and create and not cmds.optionVar(query="shelfLoad%d" % index)):
                old_parent = cmds.setParent(query=True)
                try:
                    mel.eval("loadShelf(%d)" % index)
                finally:
                    if old_parent:
                        cmds.setParent(old_parent)
                children = cmds.shelfLayout(shelf, query=True, childArray=True) or []
        for child in children:
            control = shelf+"|"+child
            if cmds.objectTypeUI(control) != "shelfButton":
                continue
            if (cmds.shelfButton(control, query=True, docTag=True) == TAG or
                    (cmds.shelfButton(control, query=True, command=True) or "").startswith(MARKER+"\n")):
                parent, button = shelf, control
                break
        if button:
            break
    if not button and not create:
        return
    icon = _icon(executable)
    options = dict(label="RizomUV", annotation="打开 RizomUV 面板", docTag=TAG,
                   image1=icon or "commandButton.png", imageOverlayLabel="" if icon else "RZ",
                   command=COMMAND, sourceType="python")
    if button:
        cmds.shelfButton(button, edit=True, **options)
    else:
        button = cmds.shelfButton(parent=parent, **options)
    directory.mkdir(parents=True, exist_ok=True)
    if not cmds.saveShelf(parent, (directory / filenames[parent]).as_posix()):
        cmds.warning("RizomUV 按钮已创建，工具架保存失败。请在工具架菜单中保存。")
    return button
