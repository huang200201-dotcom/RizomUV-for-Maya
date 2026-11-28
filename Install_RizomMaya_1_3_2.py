"""Drag this versioned entry point into Maya, including when upgrading a live session."""

from pathlib import Path
import runpy
import sys


def onMayaDroppedPythonFile(*args, **kwargs):
    try:
        installer = Path(__file__).with_name("Install_RizomMaya.py")
        return runpy.run_path(str(installer))["onMayaDroppedPythonFile"](*args, **kwargs)
    finally:
        # Maya caches dropped modules by filename, even when the next drop is from a different folder.
        sys.modules.pop(__name__, None)
