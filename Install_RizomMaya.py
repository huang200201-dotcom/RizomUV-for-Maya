"""Drag this file into a Maya viewport after extracting the entire folder."""

import os
from pathlib import Path
import sys
import tempfile
import importlib
import runpy

from maya import cmds


def onMayaDroppedPythonFile(*args, **kwargs):
    root = Path(__file__).resolve().parent / "RizomMaya"
    plugin = root / "plug-ins" / "rizomMayaPlugin.py"
    if not plugin.is_file():
        raise RuntimeError("请先解压整个压缩包，并保留 RizomMaya 文件夹。")
    modules = Path(cmds.internalVar(userAppDir=True)) / "modules"
    modules.mkdir(parents=True, exist_ok=True)
    mod = modules / "RizomMaya.mod"
    spec = "+ RizomMaya 1.4.3 " + root.as_posix() + "\n"
    # Atomic replacement of this module's own registration only.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".tmp",
                                     dir=modules, delete=False) as file:
        file.write(spec)
        tmp = file.name
    try:
        os.replace(tmp, mod)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    scripts = str(root / "scripts")
    known = cmds.pluginInfo("rizomMayaPlugin", query=True, loaded=True)
    if known:
        loaded_from = Path(cmds.pluginInfo("rizomMayaPlugin",query=True,path=True)).resolve()
        version = cmds.pluginInfo("rizomMayaPlugin",query=True,version=True)
        if loaded_from != plugin or version != "1.4.3":
            previous = sys.modules.get("rizom_maya.panel")
            widget = getattr(previous, "_widget", None)
            running = getattr(previous, "_active", None) or getattr(widget, "active", None)
            if running or not cmds.pluginInfo("rizomMayaPlugin",query=True,unloadOk=True):
                if not cmds.about(batch=True):
                    from rizom_maya import engine
                    exe = getattr(widget, "executable", "") or engine.default_executable()
                    runpy.run_path(str(root / "scripts/rizom_maya/shelf.py"))["install"](exe)
                cmds.warning("已登记新版。请保存场景并重启 Maya，以保留本次会话的计算和撤销记录。")
                return
            cmds.unloadPlugin("rizomMayaPlugin")
            for key in list(sys.modules):
                if key == "rizom_maya" or key.startswith("rizom_maya."):
                    del sys.modules[key]
            known = False
    if not known and cmds.pluginInfo("rizomMayaPlugin", query=True, registered=True):
        # Maya retains the previous module path and version even after a clean unload.
        cmds.pluginInfo("rizomMayaPlugin", edit=True, remove=True)
    if scripts in sys.path:
        sys.path.remove(scripts)
    # Maya removes sys.path[0] when its drag-and-drop dispatcher returns.
    from_drop = bool(sys.path) and Path(sys.path[0]).resolve() == root.parent
    sys.path.insert(1 if from_drop else 0, scripts)
    importlib.invalidate_caches()
    cmds.loadModule(load=str(mod))
    if not known:
        cmds.loadPlugin(str(plugin),quiet=True)
    cmds.pluginInfo("rizomMayaPlugin",edit=True,autoload=True)
    cmds.pluginInfo(savePluginPrefs=True)
    if not cmds.about(batch=True):
        from rizom_maya import shelf, show
        shelf.install(show().executable)
