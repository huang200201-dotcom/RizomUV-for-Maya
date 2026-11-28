"""Load the original toolbar sprites from the artist's RizomUV installation."""

from pathlib import Path

try:
    from PySide6 import QtGui as G
except ImportError:
    from PySide2 import QtGui as G

from .arrangement import CELLS
from . import autoseams


class Atlas:
    def __init__(self, executable=""):
        self.path = None
        self.icons = {}
        if not executable:
            return
        for name in ("AllIconsHDPI.png", "AllIcons.png"):
            path = Path(executable).parent / name
            if not path.is_file():
                continue
            sheet = G.QImage(str(path))
            if sheet.isNull() or sheet.width() != sheet.height() or sheet.width() % 20:
                continue
            cell = sheet.width() // 20
            for key, (x, y) in {**CELLS, **autoseams.CELLS}.items():
                sprite = sheet.copy(x * cell, y * cell, cell, cell)
                self.icons[key] = G.QIcon(G.QPixmap.fromImage(sprite))
            # The Transform toolbar stores its three separate arrows in one atlas cell.
            half = cell // 2
            for key, column, row in (("left",0,0), ("right",1,0), ("half",0,1)):
                sprite = sheet.copy(6*cell + column*half, 15*cell + row*half, half, half)
                self.icons[key] = G.QIcon(G.QPixmap.fromImage(sprite))
            self.path = path
            break

    def icon(self, key):
        return self.icons.get(key, G.QIcon())
