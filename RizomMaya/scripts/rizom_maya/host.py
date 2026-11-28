"""Read the Maya mesh and bind verified UVs to native Maya history."""

from dataclasses import dataclass
from itertools import chain
import math

from maya import cmds
from maya.api import OpenMaya as om


def _rows(sizes, flat):
    rows, start = [], 0
    for size in sizes:
        rows.append(tuple(flat[start:start+size]))
        start += size
    if start != len(flat):
        raise ValueError("面角数量不一致。")
    return rows


def _mesh_path(name):
    selected = om.MSelectionList()
    selected.add(name)
    return selected.getDagPath(0)


@dataclass
class Snapshot:
    handle: object
    dag: object
    uv_set: str
    _points: object
    faces: list
    uv: list
    uv_faces: list

    @property
    def points(self):
        pts = self._points
        if pts is None:
            mesh = om.MFnMesh(self.dag)
            raw_pts = mesh.getPoints(om.MSpace.kWorld)
            if not raw_pts:
                raise ValueError("选中的网格没有面。")
            pts = [(p.x, p.y, p.z) for p in raw_pts]
            isfinite = math.isfinite
            if not all(isfinite(x) and isfinite(y) and isfinite(z) for x, y, z in pts):
                raise ValueError("几何中存在非有限坐标。")
            self._points = pts
        return pts

    @classmethod
    def read(cls, dag, read_points=False):
        mesh = om.MFnMesh(dag)
        uv_set = mesh.currentUVSetName()
        if mesh.isUVSetPerInstance(uv_set):
            raise ValueError("当前 UV 集按实例独立。请先选择共享的 UV 集。")
        if not mesh.numVertices or not mesh.numPolygons:
            raise ValueError("选中的网格没有面。")
        isfinite = math.isfinite
        points = None
        if read_points:
            raw_pts = mesh.getPoints(om.MSpace.kWorld)
            points = [(p.x, p.y, p.z) for p in raw_pts]
            if not all(isfinite(x) and isfinite(y) and isfinite(z) for x, y, z in points):
                raise ValueError("几何中存在非有限坐标。")
        counts, ids = mesh.getVertices()
        faces = _rows(counts, list(ids))
        u, v = mesh.getUVs(uv_set)
        if not (all(map(isfinite, u)) and all(map(isfinite, v))):
            raise ValueError("选中的 UV 集有非有限坐标。")
        uv = list(zip(u, v))
        uv_counts, uv_ids = mesh.getAssignedUVs(uv_set)
        uv_faces = _rows(uv_counts, list(uv_ids))
        if len(uv_faces) != len(faces):
            raise ValueError("当前 UV 集的面数据无效。")
        return cls(om.MObjectHandle(dag.node()), dag, uv_set, points, faces, uv, uv_faces)

    def verify(self):
        if not self.handle.isValid() or not self.handle.isAlive() or not self.dag.isValid():
            raise ValueError("计算期间原模型已移除。")
        current = Snapshot.read(self.dag, read_points=self._points is not None)
        if (current.uv_set != self.uv_set or current.faces != self.faces
                or (self._points is not None and current._points != self._points)
                or current.uv != self.uv or current.uv_faces != self.uv_faces):
            raise ValueError("计算期间模型、变换或当前 UV 集已改变。请对最新状态重新执行。")


def selection(edges=False):
    paths = {}
    chosen_edges = {}
    active = om.MGlobal.getActiveSelectionList()
    for i in range(active.length()):
        try:
            dag, comp = active.getComponent(i)
        except (TypeError, RuntimeError):
            continue
        if not comp.isNull():
            if not edges or comp.apiType() != om.MFn.kMeshEdgeComponent:
                raise ValueError("此按钮需要选择模型物体。" if not edges else "请只选择需要处理的模型边。")
            names = [dag.fullPathName()]
            iterator = om.MItMeshEdge(dag, comp)
            edge_ids = chosen_edges.setdefault(names[0], set())
            while not iterator.isDone():
                edge_ids.add(iterator.index())
                iterator.next()
        elif edges:
            raise ValueError("请切到边模式，只选择需要处理的边。")
        elif dag.node().hasFn(om.MFn.kMesh):
            names = [dag.fullPathName()]
        else:
            names = cmds.listRelatives(dag.fullPathName(),allDescendents=True,type="mesh",fullPath=True) or []
        for name in names:
            if cmds.getAttr(name + ".intermediateObject"):
                continue
            uid = cmds.ls(name,uuid=True)[0]
            if uid in paths and paths[uid] != name:
                raise ValueError("同一网格选中了多个实例。请只选其中一个。")
            paths[uid] = name
    if not paths:
        raise ValueError("请先选择要处理的多边形模型。" if not edges else "请先选择模型边。")
    snapshots, edge_pairs, face_base = [], [], 0
    for name in paths.values():
        snap = Snapshot.read(_mesh_path(name))
        if edges:
            fn = om.MFnMesh(snap.dag)
            selected = {tuple(sorted(fn.getEdgeVertices(edge))) for edge in chosen_edges[name]}
            found = set()
            for f,verts in enumerate(snap.faces):
                for k,v in enumerate(verts):
                    pair = tuple(sorted((v,verts[(k+1) % len(verts)])))
                    if pair in selected and pair not in found:
                        edge_pairs.extend((face_base + f,k))
                        found.add(pair)
            if found != selected:
                raise ValueError("无法将所有选中边对应到多边形。")
        snapshots.append(snap)
        face_base += len(snap.faces)
    return snapshots, edge_pairs


def _source_data(snap, coords, face_uvs):
    # A static typed mesh on a native transferAttributes node survives save/reopen.
    # Component-space transfer uses face corners. No temporary DAG meshes are required.
    fn = om.MFnMesh(snap.dag)
    counts, indices = fn.getVertices()
    data = om.MFnMeshData().create()
    om.MFnMesh().create(fn.getPoints(), counts, indices, parent=data)
    source = om.MFnMesh(data)
    source.setUVs([u for u,v in coords], [v for u,v in coords], "map1")
    source.assignUVs(counts, [i for face in face_uvs for i in face], "map1")
    return data


def _verify_written(snap, expected_uvs, expected_faces, topology_changed=True):
    fn = om.MFnMesh(snap.dag)
    u, v = fn.getUVs(snap.uv_set)
    isclose = math.isclose
    if not topology_changed and len(u) == len(expected_uvs):
        for (x, y), au, av in zip(expected_uvs, u, v):
            if not (isclose(x, au, rel_tol=2e-6, abs_tol=2e-6) and
                    isclose(y, av, rel_tol=2e-6, abs_tol=2e-6)):
                raise ValueError("Maya 写回后的 UV 坐标不一致。")
        return
    counts, ids = fn.getAssignedUVs(snap.uv_set)
    if list(counts) != [len(f) for f in expected_faces]:
        raise ValueError("Maya 写回后的面角数量不一致。")
    # UV IDs can be renumbered. Check a bijection too, so equal coordinates
    # on separate seams cannot silently be welded or split.
    expected = list(chain.from_iterable(expected_faces))
    actual = list(ids)
    if expected == actual:
        pairs = ((i, i) for i in set(expected))
    else:
        forward = dict(zip(expected, actual))
        if (len(set(forward.values())) != len(forward) or
                any(forward[a] != b for a, b in zip(expected, actual))):
            raise ValueError("Maya 写回后的接缝不一致。")
        pairs = forward.items()
    for a, b in pairs:
        x, y = expected_uvs[a]
        if not (isclose(x, u[b], rel_tol=2e-6, abs_tol=2e-6) and
                isclose(y, v[b], rel_tol=2e-6, abs_tol=2e-6)):
            raise ValueError("Maya 写回后的 UV 坐标不一致。")


_pending_write = None
_owner_attr = "rizomUVBridgeSource"
_edit_attr = "rizomUVBridgeEdit"


@dataclass
class _Output:
    kind: str
    writer: str = None
    edit_layer: str = None
    offsets: tuple = ()


def _owned(node, attr):
    return cmds.attributeQuery(attr, node=node, exists=True) and cmds.getAttr(node+"."+attr)


def _needs_edit_layer(shape, uv_set):
    if not cmds.connectionInfo(shape+".inMesh", isDestination=True):
        return False
    for node in cmds.listHistory(shape, pruneDagObjects=True) or []:
        kind = cmds.nodeType(node)
        if kind == "polyTweakUV" and cmds.getAttr(node+".uvSetName") == uv_set:
            return False
        if kind == "transferAttributes" and _owned(node, _owner_attr) and cmds.getAttr(node+".targetUVSet") == uv_set:
            return True
    return False


def _tweak_location(shape, uv_set):
    for index in cmds.getAttr(shape+".uvSet", multiIndices=True) or []:
        element = shape+".uvSet[%d]" % index
        if cmds.getAttr(element+".uvSetName") == uv_set:
            return element+".uvSetTweakLocation"
    raise ValueError("找不到要恢复编辑的 UV 集 "+uv_set)


def _connect_edit_layer(node, shape, uv_set):
    # Maya also uses this per-set connection when its UV editor creates a tweak.
    # The tweak must evaluate after the transfer that supplies the absolute UVs.
    destination = shape+".inMesh"
    source = cmds.connectionInfo(destination, sourceFromDestination=True)
    location = _tweak_location(shape, uv_set)
    cmds.addAttr(node, longName=_edit_attr, attributeType="bool", hidden=True, defaultValue=True)
    cmds.setAttr(node+".uvSetName", uv_set, type="string")
    cmds.connectAttr(source, node+".inputPolymesh")
    cmds.connectAttr(node+".output", destination, force=True)
    cmds.connectAttr(node+".uvTweak[0]", location, force=True)


def _editable_offsets(node, shape, uv_set):
    # A new absolute result already includes edits made since the last transfer.
    # Leave keyed, shared or externally controlled history intact by adding a new layer.
    plug = node+".uvTweak"
    if (cmds.getAttr(node+".nodeState") != 0 or cmds.lockNode(node, query=True, lock=True)[0]
            or cmds.listConnections(plug, source=True, destination=False)
            or len(cmds.connectionInfo(node+".output", destinationFromSource=True)) != 1
            or len(cmds.listConnections(plug, source=False, destination=True, plugs=True) or []) != 1
            or not cmds.isConnected(plug+"[0]", _tweak_location(shape, uv_set))):
        return None
    tweaks = om.MSelectionList().add(plug).getPlug(0)
    offsets = []
    for index in tweaks.getExistingArrayAttributeIndices():
        pair = tweaks.elementByLogicalIndex(index)
        for axis in range(2):
            value = pair.child(axis)
            if value.asFloat() != 0.0:
                if value.isFreeToChange() != om.MPlug.kFreeToChange:
                    return None
                offsets.append(value)
    return tuple(offsets)


def _tweak_deltas(node, shape, uv_set, before_uv, after_uv):
    """Build (MPlug, new_float) updates for polyTweakUV when UV topology is unchanged."""
    plug = node + ".uvTweak"
    if (cmds.getAttr(node + ".nodeState") != 0 or cmds.lockNode(node, query=True, lock=True)[0]
            or cmds.listConnections(plug, source=True, destination=False)
            or len(cmds.connectionInfo(node + ".output", destinationFromSource=True)) != 1
            or len(cmds.listConnections(plug, source=False, destination=True, plugs=True) or []) != 1
            or not cmds.isConnected(plug + "[0]", _tweak_location(shape, uv_set))):
        return None
    tweaks = om.MSelectionList().add(plug).getPlug(0)
    updates = []
    for index, ((u0, v0), (u1, v1)) in enumerate(zip(before_uv, after_uv)):
        du, dv = u1 - u0, v1 - v0
        if abs(du) <= 6e-8 and abs(dv) <= 6e-8:
            continue
        pair = tweaks.elementByLogicalIndex(index)
        pu, pv = pair.child(0), pair.child(1)
        if pu.isFreeToChange() != om.MPlug.kFreeToChange or pv.isFreeToChange() != om.MPlug.kFreeToChange:
            return None
        if abs(du) > 6e-8:
            updates.append((pu, pu.asFloat() + du))
        if abs(dv) > 6e-8:
            updates.append((pv, pv.asFloat() + dv))
    return tuple(updates)


def _writable_output(snap, coords, faces):
    shape = snap.dag.fullPathName()
    same_topo = faces == snap.uv_faces and len(coords) == len(snap.uv)
    if (same_topo and
            all(abs(x-u) <= 6e-8 and abs(y-v) <= 6e-8 for (x,y),(u,v) in zip(coords,snap.uv))):
        return _Output("repair" if _needs_edit_layer(shape, snap.uv_set) else "same")
    plug = cmds.connectionInfo(shape+".inMesh",sourceFromDestination=True)
    if not plug:
        return _Output("direct")
    node = plug.split(".",1)[0]
    edit_layer, offsets = None, ()
    if cmds.nodeType(node) == "polyTweakUV" and _owned(node, _edit_attr) and cmds.getAttr(node+".uvSetName") == snap.uv_set:
        edit_layer = node
        if same_topo:
            deltas = _tweak_deltas(node, shape, snap.uv_set, snap.uv, coords)
            if deltas is not None:
                return _Output("tweak", None, edit_layer, deltas)
        offsets = _editable_offsets(node, shape, snap.uv_set)
        if offsets is None:
            return _Output("new")
        plug = cmds.connectionInfo(node+".inputPolymesh", sourceFromDestination=True)
        node = plug.split(".",1)[0]
    if (node and cmds.nodeType(node) == "transferAttributes" and _owned(node, _owner_attr)
            and cmds.getAttr(node+".targetUVSet") == snap.uv_set
            and len(cmds.listConnections(node+".outputGeometry", source=False, destination=True, plugs=True) or []) == 1):
        return _Output("reuse", node, edit_layer, offsets)
    return _Output("new")


def _restore_uv_selection(selection, meshes):
    # History evaluation can renumber UVs. Keep the live Maya selection on the same face corners.
    for index in range(selection.length()):
        try:
            dag, comp = selection.getComponent(index)
        except (TypeError, RuntimeError):
            continue
        if comp.isNull() or comp.apiType() != om.MFn.kMeshMapComponent:
            continue
        snap = meshes.get(dag.fullPathName())
        if snap is None:
            continue
        ids = set(om.MFnSingleIndexedComponent(comp).getElements())
        counts, current = om.MFnMesh(dag).getAssignedUVs(snap.uv_set)
        after = set()
        off = 0
        for n, old in zip(counts, snap.uv_faces):
            if len(old) == n:
                after.update(current[off+k] for k,u in enumerate(old) if u in ids)
            off += n
        if after != ids:
            fn = om.MFnSingleIndexedComponent()
            replacement = fn.create(om.MFn.kMeshMapComponent)
            fn.addElements(sorted(after))
            selection.replace(index, (dag, replacement))
    om.MGlobal.setActiveSelectionList(selection)


class WriteCommand(om.MPxCommand):
    """Own the UV arrays used by Maya undo; the saved scene has no custom node dependency."""
    def isUndoable(self):
        return True

    def doIt(self,args):
        if _pending_write is None:
            raise RuntimeError("请通过 RizomUV 工具面板执行此命令。")
        snap, coords, faces, output, data = _pending_write
        self.modifier = None
        if output.kind == "tweak":
            self.modifier = om.MDGModifier()
            for plug, value in output.offsets:
                self.modifier.newPlugValueFloat(plug, value)
        elif output.writer:
            sel = om.MSelectionList()
            sel.add(output.writer+".source[0]")
            self.modifier = om.MDGModifier()
            self.modifier.newPlugValue(sel.getPlug(0), data)
            for offset in output.offsets:
                self.modifier.newPlugValueFloat(offset, 0.0)
        else:
            self.dag, self.uv_set = snap.dag, snap.uv_set
            topology = faces != snap.uv_faces or len(coords) != len(snap.uv)
            self.before = (snap.uv, snap.uv_faces if topology else None)
            self.after = (coords, faces if topology else None)
        try:
            self.redoIt()
        except Exception:
            if self.modifier is None:
                self._write(self.before)
            raise

    def _write(self, state):
        values, faces = state
        fn = om.MFnMesh(self.dag)
        selected = om.MGlobal.getActiveSelectionList()
        try:
            if faces is not None:
                fn.clearUVs(self.uv_set)
            if values:
                u, v = zip(*values)
                fn.setUVs(u,v,self.uv_set)
                if faces is not None:
                    fn.assignUVs([len(row) for row in faces], [i for row in faces for i in row], self.uv_set)
            fn.updateSurface()
        finally:
            om.MGlobal.setActiveSelectionList(selected)

    def redoIt(self):
        if self.modifier is not None:
            self.modifier.doIt()
        else:
            self._write(self.after)

    def undoIt(self):
        if self.modifier is not None:
            self.modifier.undoIt()
        else:
            self._write(self.before)


def apply(meshes, results, after_write=None, metadata=(), verify_unchanged=True, verify_written=True):
    global _pending_write
    if len(meshes) != len(results):
        raise ValueError("返回的网格数量不一致。")
    if verify_unchanged:
        for snap in meshes:
            snap.verify()
    else:
        for snap in meshes:
            if not snap.handle.isValid() or not snap.handle.isAlive() or not snap.dag.isValid():
                raise ValueError("计算期间原模型已移除。")
    plugin_loaded = cmds.pluginInfo("rizomMayaPlugin",q=True,loaded=True)
    outputs = [_writable_output(snap,*uv) if plugin_loaded else _Output("new") for snap,uv in zip(meshes,results)]
    if not metadata and all(out.kind == "same" for out in outputs):
        return ["same"] * len(meshes)
    data = [_source_data(snap,*uv) if out.kind in ("new", "reuse") else None
            for snap,uv,out in zip(meshes,results,outputs)]
    selection_before = om.MGlobal.getActiveSelectionList()
    undo_was_active = cmds.undoInfo(q=True,state=True)
    if not undo_was_active:
        cmds.undoInfo(stateWithoutFlush=True)
    cmds.undoInfo(openChunk=True,chunkName="RizomUV")
    created = False
    written = False
    try:
        for snap,(coords,faces),source,out in zip(meshes,results,data,outputs):
            if out.kind == "same":
                continue
            shape = snap.dag.fullPathName()
            if out.kind in ("direct", "reuse", "tweak"):
                _pending_write = (snap,coords,faces,out,source)
                try:
                    cmds.rizomUVWrite()
                finally:
                    _pending_write = None
                created = True
            elif out.kind == "new":
                node = cmds.deformer(shape,type="transferAttributes",name="rizomUV#")[0]
                created = True
                cmds.addAttr(node,longName=_owner_attr,attributeType="bool",hidden=True)
                cmds.setAttr(node+"."+_owner_attr,True)
                for attr,value in (("transferPositions",0), ("transferNormals",0), ("transferColors",0),
                                   ("transferUVs",1), ("sampleSpace",4)):
                    cmds.setAttr(node+"."+attr,value)
                cmds.setAttr(node+".sourceUVSet","map1",type="string")
                cmds.setAttr(node+".targetUVSet",snap.uv_set,type="string")
                selection_plug = om.MSelectionList()
                selection_plug.add(node+".source[0]")
                selection_plug.getPlug(0).setMObject(source)
            if out.kind not in ("direct", "tweak") and out.edit_layer is None:
                edit = cmds.createNode("polyTweakUV", name="rizomUVEdit#", skipSelect=True)
                created = True
                _connect_edit_layer(edit, shape, snap.uv_set)
        if verify_written:
            for snap, uv, out in zip(meshes, results, outputs):
                if out.kind != "same":
                    topo_changed = out.kind in ("new", "reuse") or uv[1] != snap.uv_faces
                    _verify_written(snap, *uv, topology_changed=topo_changed)
        if after_write is not None:
            after_write()
        for node, attr, value in metadata:
            if not cmds.attributeQuery(attr, node=node, exists=True):
                cmds.addAttr(node,longName=attr,dataType="string",hidden=True)
                created = True
            cmds.setAttr(node+"."+attr,value,type="string")
            created = True
        affected = {snap.dag.fullPathName():snap for snap,(_,faces),out in zip(meshes,results,outputs)
                    if out.kind in ("new","reuse") or faces != snap.uv_faces}
        if affected:
            _restore_uv_selection(om.MSelectionList(selection_before), affected)
        elif any(out.kind != "tweak" for out in outputs):
            om.MGlobal.setActiveSelectionList(selection_before)
        written = True
    except BaseException:
        cmds.undoInfo(closeChunk=True)
        if created:
            cmds.undo()
        raise
    else:
        cmds.undoInfo(closeChunk=True)
    finally:
        try:
            if not written:
                om.MGlobal.setActiveSelectionList(selection_before)
        finally:
            if not undo_was_active:
                cmds.undoInfo(stateWithoutFlush=False)
    return [out.kind for out in outputs]


def repair_selected_uv_editing(*_):
    from .scope import selection_items
    shapes = selection_items(with_ids=False)
    if not shapes:
        cmds.warning("请先选择需要恢复 UV 移动的模型或组件。")
        return 0
    meshes = []
    for shape in shapes:
        dag = _mesh_path(shape)
        if _needs_edit_layer(shape, om.MFnMesh(dag).currentUVSetName()):
            meshes.append(Snapshot.read(dag))
    count = apply(meshes, [(m.uv, m.uv_faces) for m in meshes]).count("repair") if meshes else 0
    om.MGlobal.displayInfo("已恢复 %d 个模型当前 UV 集的移动编辑。" % count if count else
                           "所选模型当前 UV 集的 RizomUV 历史无需修复。")
    return count
