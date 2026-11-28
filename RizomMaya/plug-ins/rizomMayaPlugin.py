"""Maya menu and command. Saved meshes use only Maya's built-in nodes."""

from maya import cmds, mel, utils
from maya.api import OpenMaya as om


def maya_useNewAPI():
    pass


class PanelCommand(om.MPxCommand):
    def doIt(self,args):
        from rizom_maya import show
        show()


def _menu():
    if not cmds.menu("rizomMayaMainMenu",exists=True):
        parent = mel.eval("$tmpRizomMainWindow = $gMainWindow")
        if parent:
            from rizom_maya.host import repair_selected_uv_editing
            cmds.menu("rizomMayaMainMenu",label="RizomUV",parent=parent,tearOff=True)
            cmds.menuItem(label="打开 RizomUV 面板",command=lambda *_: cmds.rizomUVPanel())
            cmds.menuItem(label="修复 UV 移动",command=repair_selected_uv_editing)


def initializePlugin(plugin):
    from rizom_maya.host import WriteCommand
    fn = om.MFnPlugin(plugin,"RizomMaya","1.3.2","Any")
    fn.registerCommand("rizomUVPanel",PanelCommand)
    fn.registerCommand("rizomUVWrite",WriteCommand)
    if not cmds.about(batch=True):
        utils.executeDeferred(_menu)


def uninitializePlugin(plugin):
    from rizom_maya import panel
    if not cmds.about(batch=True):
        panel.close()
        if cmds.menu("rizomMayaMainMenu",exists=True):
            cmds.deleteUI("rizomMayaMainMenu",menu=True)
    om.MFnPlugin(plugin).deregisterCommand("rizomUVPanel")
    om.MFnPlugin(plugin).deregisterCommand("rizomUVWrite")
