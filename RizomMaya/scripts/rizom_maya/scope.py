"""Convert Maya components to stable face corners and keep per-UV-set constraints."""

from dataclasses import dataclass
from array import array
from hashlib import sha256
import json
import math
import uuid

from maya import cmds
from maya.api import OpenMaya as om

from . import arrangement as ar, autoseams, host


MARKS = {"edge_h": "EdgeH", "edge_v": "EdgeV", "edge_a": "EdgeA",
         "edge_clear": "UnConstrainEdge", "pin": "Pin", "unpin": "UnPin", "unpin_all": "UnPin"}
ISLAND_OPS = {"pack", "sample", "density"} | set(ar.SYMMETRY) | set(ar.TOPO[1:]) | set(autoseams.ACTIONS)
WHOLE_OPS = {"sharp", "mosaic", "macro"}
TOPOLOGY_OPS = {"sharp", "mosaic", "cut", "weld", "macro", "seam_unfold", "seam_pack"}
EDGE_OPS = {"edge_h", "edge_v", "edge_a", "edge_clear", "cut", "weld"}
LINE_OPS = set(ar.STRAIGHT[:4]) | set(ar.ISLAND_ALIGN)
GRID_OPS = set(ar.STRAIGHT[4:])
ARRANGE_OPS = set(ar.FIT + ar.FLIP + ar.SYMMETRY + ar.ALIGN + ar.DISTRIBUTE + ar.GAP) | {"left", "right", "half", "custom"}
ATTR = "rizomUVConstraints"


def _empty():
    return {"edges": {}, "pins": []}


def _signature(faces, uv_faces):
    # Maya can renumber UV IDs without changing the seam topology.
    h = sha256()
    seen = {}
    for rows, canonical in ((faces, False), (uv_faces, True)):
        values = array("i")
        for row in rows:
            values.append(len(row))
            if canonical:
                values.extend(seen.setdefault(x, len(seen)) for x in row)
            else:
                values.extend(row)
        h.update(values.tobytes())
    return h.hexdigest()


def _marks(mesh, editing):
    node = mesh.dag.fullPathName()
    saved = cmds.getAttr(node + "." + ATTR) if cmds.attributeQuery(ATTR, node=node, exists=True) else ""
    all_sets = json.loads(saved) if saved else {}
    entry = all_sets.get(mesh.uv_set, {})
    sig = _signature(mesh.faces, mesh.uv_faces) if entry or editing else ""
    return saved or "", all_sets, sig, entry.get("marks", _empty()) if entry.get("topology") == sig else _empty()


@dataclass
class Target:
    mesh: object
    selected: set
    corners: list
    edges: list
    polys: list
    shell_seeds: list
    full: bool
    object_mode: bool
    kind: str
    saved: str
    metadata: dict
    signature: str
    marks: dict
    primitive: str
    complete_shells: bool
    shell_ids: object = None


def _target(mesh, kinds, mode, scope):
    fn = om.MFnMesh(mesh.dag)
    vertices, edges, faces, uvs = (kinds.get(x, set()) for x in ("点","边","面","UV"))
    obj = "模型" in kinds or scope == "object"
    from_geometry = mode in ("sharp","mosaic") or mode in autoseams.ACTIONS and obj
    if not from_geometry and any(len(v) != len(u) for v,u in zip(mesh.faces,mesh.uv_faces)):
        raise ValueError("当前 UV 集有未映射的面。请选择物体或「整个模型」，再执行自动切缝。")
    if mode in WHOLE_OPS and not obj:
        raise ValueError("该工具会重建整个模型的 UV。请选择物体或把处理范围切换到「整个模型」。")
    if mode in EDGE_OPS and (obj or scope == "shell"):
        raise ValueError("请在「当前选择」下选择需要处理的边或相邻 UV。")
    if mode in ("pin", "unpin") and obj:
        raise ValueError("请选出要固定或解除固定的点、边、面或 UV。")
    edge_vertices = {tuple(sorted(fn.getEdgeVertices(i))) for i in edges}
    refs, edge_refs, selected = {}, [], set(uvs)
    count = 0
    for f,(verts,uvrow) in enumerate(zip(mesh.faces,mesh.uv_faces)):
        for k,u in enumerate(uvrow):
            refs.setdefault(u, count+k)
        if f in faces:
            selected.update(uvrow)
        elif vertices:
            selected.update(u for v,u in zip(verts,uvrow) if v in vertices)
        if edge_vertices:
            for k,u in enumerate(uvrow):
                nxt = (k+1) % len(verts)
                a,b = verts[k],verts[nxt]
                if ((a,b) if a < b else (b,a)) in edge_vertices:
                    selected.update((u,uvrow[nxt]))
                    edge_refs.append((f,k))
        count += len(verts)
    if selected.difference(refs):
        raise ValueError("选区包含未分配给面的 UV。")
    if obj:
        selected = set(refs)
    if not selected and not from_geometry:
        raise ValueError("所选组件没有可处理的 UV。")
    shell_count, native_shells = fn.getUvShellsIds(mesh.uv_set)
    shells = list(native_shells)
    full = len(selected) == len(refs)
    all_shells = full or (shell_count == 1 and bool(selected))
    touched = set() if all_shells else {shells[u] for u in selected}
    shell_seeds = {}
    all_faces = []
    for f,row in enumerate(mesh.uv_faces):
        if row and (all_shells or shells[row[0]] in touched):
            shell_seeds.setdefault(shells[row[0]], f)
            all_faces.append(f)
    expand = scope == "shell" or mode in ISLAND_OPS
    if full:
        shell_uvs = selected
    elif all_shells:
        shell_uvs = set(refs)
    else:
        shell_uvs = {u for u in refs if shells[u] in touched}
    if expand:
        selected = shell_uvs
    if mode == "unpin_all":
        selected = set(refs)
    selected_faces = (all_faces if expand or obj else sorted(faces) if faces and len(kinds) == 1 else
                      [f for f,row in enumerate(mesh.uv_faces) if row and all(u in selected for u in row)])
    if mode in EDGE_OPS | LINE_OPS and (not edges or expand):
        edge_refs = [(f,k) for f,row in enumerate(mesh.uv_faces) for k,u in enumerate(row)
                     if (not faces or obj or expand or f in faces)
                     and u in selected and row[(k+1) % len(row)] in selected]
    if mode in EDGE_OPS | LINE_OPS and not edge_refs:
        raise ValueError("所选 UV 没有构成边。请选相邻的两个 UV 或切换到边模式。")
    if mode in ar.ISLAND_ALIGN and (obj or scope == "shell"):
        raise ValueError("请在「当前选择」中选择壳的边界边，或单侧两个相邻 UV。")
    if mode in GRID_OPS and (not selected_faces or any(len(mesh.faces[f])!=4 for f in selected_faces)):
        raise ValueError("请选连续四边面，或选择全由四边面组成的 UV 壳。")
    if mode in EDGE_OPS | LINE_OPS:
        # Resolve both face sides of a shared UV edge to one stable representative.
        wanted = set()
        for f, k in edge_refs:
            row = mesh.uv_faces[f]
            a, b = row[k], row[(k + 1) % len(row)]
            wanted.add((a, b) if a < b else (b, a))
        first = {}
        for f, row in enumerate(mesh.uv_faces):
            if not row:
                continue
            m = len(row)
            for k in range(m):
                a, b = row[k], row[(k + 1) % m]
                pair = (a, b) if a < b else (b, a)
                if pair in wanted and pair not in first:
                    first[pair] = (f, k)
                    if len(first) == len(wanted):
                        break
            if len(first) == len(wanted):
                break
        edge_refs = set(first.values())
    saved, metadata, sig, marks = _marks(mesh, mode in MARKS or mode == "topo_group")
    primitive = "Island" if expand or obj else "Polygon" if faces and len(kinds)==1 else "Edge" if edges and len(kinds)==1 else "Vertex"
    return Target(mesh, selected, [refs[u] for u in sorted(selected)], sorted(set(edge_refs)),
                  selected_faces, sorted(shell_seeds.values()), len(selected) == len(refs), obj,
                  "、".join(k + (str(len(v)) if k != "模型" else "") for k,v in kinds.items()),
                  saved, metadata, sig, marks, primitive, selected == shell_uvs, shells)


def selection_items(with_ids=True):
    active = om.MGlobal.getActiveSelectionList(True)
    kinds = {om.MFn.kMeshPolygonComponent:"面", om.MFn.kMeshEdgeComponent:"边",
             om.MFn.kMeshVertComponent:"点", om.MFn.kMeshMapComponent:"UV"}
    shapes, instances = {}, {}
    for i in range(active.length()):
        try:
            dag, component = active.getComponent(i)
        except (TypeError, RuntimeError):
            continue
        path = dag.fullPathName()
        if component.isNull():
            names = [path] if dag.node().hasFn(om.MFn.kMesh) else (
                cmds.listRelatives(path, allDescendents=True, fullPath=True, type="mesh") or [])
            kind, ids = "模型", ()
        else:
            kind = kinds.get(component.apiType())
            if kind is None:
                raise ValueError("请选择多边形模型、顶点、边、面或 UV。")
            names = [path]
            comp = om.MFnSingleIndexedComponent(component)
            ids = comp.getElements() if with_ids else comp.elementCount
        for name in names:
            if cmds.getAttr(name + ".intermediateObject"):
                continue
            uid = cmds.ls(name, uuid=True)[0]
            if instances.setdefault(uid, name) != name:
                raise ValueError("同一网格的多个实例共享 UV，请只选择一个实例。")
            entries = shapes.setdefault(name, {})
            if with_ids:
                entries.setdefault(kind,set()).update(ids)
            else:
                entries[kind] = entries.get(kind, 0) + (1 if kind == "模型" else ids)
    return shapes


def capture(mode, scope="auto"):
    shapes = selection_items()
    if not shapes:
        raise ValueError("请在 Maya 视口或 UV 编辑器里选择模型或组件。")
    return [_target(host.Snapshot.read(host._mesh_path(name)), item, mode, scope) for name,item in shapes.items()]


def _point_seg_dist2(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-24:
        return (px - ax) ** 2 + (py - ay) ** 2
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    cx, cy = ax + t * dx, ay + t * dy
    return (px - cx) ** 2 + (py - cy) ** 2


def _closest_edge_face(dag, edge_ids, uv_click):
    """Disambiguate which side of a Maya UV seam edge was clicked using UV Editor cursor coords."""
    if uv_click is None or not edge_ids:
        return None
    cu, cv = uv_click
    fn = om.MFnMesh(dag)
    uv_set = fn.currentUVSetName()
    it = om.MItMeshEdge(dag)
    best_face = None
    best_d2 = math.inf
    # Cap scan count so huge marquee selections remain instant.
    for eid in list(edge_ids)[:256]:
        it.setIndex(eid)
        v0, v1 = fn.getEdgeVertices(eid)
        faces = list(it.getConnectedFaces())
        if len(faces) < 2:
            continue
        face_dists = []
        for f in faces:
            verts = list(fn.getPolygonVertices(f))
            try:
                i0 = verts.index(v0)
                i1 = verts.index(v1)
                ua, va = fn.getPolygonUV(f, i0, uv_set)
                ub, vb = fn.getPolygonUV(f, i1, uv_set)
            except (ValueError, RuntimeError):
                continue
            face_dists.append((_point_seg_dist2(cu, cv, ua, va, ub, vb), f))
        if len(face_dists) >= 2:
            face_dists.sort(key=lambda item: item[0])
            d0, f0 = face_dists[0]
            d1, _ = face_dists[1]
            # Only disambiguate when the two sides are genuinely separated in UV space.
            if d1 > d0 + 1e-10 and d0 < best_d2:
                best_d2 = d0
                best_face = f0
    return best_face


def leading_face(with_marker=False, uv_click=None):
    """Remember a clicked component before Maya merges later selections into an index range."""
    active = om.MGlobal.getActiveSelectionList(True)
    if not active.length():
        return None
    try:
        dag, component = active.getComponent(0)
        if component.isNull() or not dag.node().hasFn(om.MFn.kMesh):
            return None
        ids = om.MFnSingleIndexedComponent(component).getElements()
        if not ids:
            return None
        first, kind = ids[0], component.apiType()
        fn = om.MFnMesh(dag)
        side_known = False
        if kind == om.MFn.kMeshPolygonComponent:
            face = first
            side_known = True
        elif kind == om.MFn.kMeshEdgeComponent:
            picked = _closest_edge_face(dag, ids, uv_click)
            if picked is not None:
                face = picked
                side_known = True
            else:
                it = om.MItMeshEdge(dag)
                it.setIndex(first)
                face = it.getConnectedFaces()[0]
        elif kind == om.MFn.kMeshVertComponent:
            it = om.MItMeshVertex(dag)
            it.setIndex(first)
            face = it.getConnectedFaces()[0]
        elif kind == om.MFn.kMeshMapComponent:
            it = om.MItMeshPolygon(dag)
            uv_set = fn.currentUVSetName()
            face = None
            while not it.isDone():
                try:
                    for k in range(it.polygonVertexCount()):
                        if it.getUVIndex(k, uv_set) == first:
                            face = it.index()
                            break
                except RuntimeError:
                    pass
                if face is not None:
                    break
                it.next()
            if face is None:
                return None
            side_known = True
        else:
            return None
        anchor = (fn.uuid().asString(), fn.currentUVSetName(), face, side_known)
        if with_marker:
            marker = om.MFnSingleIndexedComponent()
            obj = marker.create(kind)
            marker.addElement(first)
            return anchor, (dag, obj)
        return anchor
    except (RuntimeError, TypeError, ValueError, IndexError):
        return None


def _shells(target):
    ids = target.shell_ids
    if ids is None:
        ids = list(om.MFnMesh(target.mesh.dag).getUvShellsIds(target.mesh.uv_set)[1])
        target.shell_ids = ids
    return ids


def _source_face(targets, anchor):
    base = 0
    for t in targets:
        fn = om.MFnMesh(t.mesh.dag)
        if anchor and anchor[:2] == (fn.uuid().asString(), t.mesh.uv_set):
            face = anchor[2]
            if 0 <= face < len(t.mesh.uv_faces):
                ids = _shells(t)
                if t.mesh.uv_faces[face] and ids[t.mesh.uv_faces[face][0]] in {
                        ids[t.mesh.uv_faces[f][0]] for f in t.shell_seeds}:
                    return base + face
        base += len(t.mesh.faces)
    return None


def stack_groups(t):
    entry = t.metadata.get(t.mesh.uv_set, {})
    return entry.get("stacks", {}) if t.signature and entry.get("topology") == t.signature else {}


def _include_group_members(targets):
    membership, touched = [], set()
    for t in targets:
        stored = stack_groups(t)
        if not stored:
            continue
        ids = _shells(t)
        shell_group = {ids[t.mesh.uv_faces[f][0]]:token for token,faces in stored.items() for f in faces}
        touched.update(shell_group[ids[t.mesh.uv_faces[f][0]]] for f in t.shell_seeds
                       if ids[t.mesh.uv_faces[f][0]] in shell_group)
        membership.append((t,ids,shell_group))
    for t,ids,shell_group in membership:
        seeds = {ids[t.mesh.uv_faces[f][0]]:f for f in t.shell_seeds}
        for f,row in enumerate(t.mesh.uv_faces):
            if row and shell_group.get(ids[row[0]]) in touched:
                seeds.setdefault(ids[row[0]],f)
                t.selected.update(row)
        t.shell_seeds = sorted(seeds.values())
        t.full = len(t.selected)==len({u for row in t.mesh.uv_faces for u in row})


def group_edits(targets, groups):
    """Persistent stack IDs span shapes. A group is anchored to one face of each island."""
    previous, base = {}, 0
    for t in targets:
        ids = _shells(t)
        tokens = {ids[t.mesh.uv_faces[f][0]]:token for token,faces in stack_groups(t).items() for f in faces}
        for f,row in enumerate(t.mesh.uv_faces):
            if row and ids[row[0]] in tokens:
                previous[base+f] = tokens[ids[row[0]]]
        base += len(t.mesh.faces)
    by_face = {}
    for group in groups:
        tokens = {previous.get(f) for f in group}
        if len(tokens) == 1 and None not in tokens:
            continue
        token = uuid.uuid4().hex
        for face in group:
            by_face[face] = token
    edits, base = [], 0
    for t in targets:
        old = stack_groups(t)
        shell_ids = _shells(t)
        def shell(face):
            return shell_ids[t.mesh.uv_faces[face][0]]
        inserted = {f-base:token for f,token in by_face.items() if base <= f < base + len(t.mesh.faces)}
        base += len(t.mesh.faces)
        if not inserted:
            continue
        touched = {shell(f) for f in inserted}
        stacks = {k:[f for f in faces if shell(f) not in touched] for k,faces in old.items()}
        for face, token in inserted.items():
            stacks.setdefault(token, []).append(face)
        entry = {"marks":t.marks, "topology":_signature(t.mesh.faces,t.mesh.uv_faces),
                 "stacks":{k:v for k,v in stacks.items() if v}}
        meta = dict(t.metadata)
        meta[t.mesh.uv_set] = entry
        edits.append((t.mesh.dag.fullPathName(), ATTR, json.dumps(meta, separators=(",",":"))))
    return edits


def _edge_lookup(dag):
    edge_map = {}
    it = om.MItMeshEdge(dag)
    while not it.isDone():
        a, b = it.vertexId(0), it.vertexId(1)
        edge_map[(a, b) if a < b else (b, a)] = it.index()
        it.next()
    return edge_map


def apply_selection(targets, kind, ids):
    """Replace Maya's selection with native matches, using original face/corner addresses."""
    verify(targets)
    base = 0
    result = []
    count = 0
    identifiers = set(ids)
    for t in targets:
        path = t.mesh.dag.fullPathName()
        if kind == "islands":
            shell_ids = _shells(t)
            shells = {shell_ids[row[0]] for f,row in enumerate(t.mesh.uv_faces) if base+f in identifiers}
            indices = {u for row in t.mesh.uv_faces for u in row if shell_ids[u] in shells}
            suffix, size = "map", len(t.mesh.faces)
        elif kind == "faces":
            suffix, size = "f", len(t.mesh.faces)
            indices = {i-base for i in identifiers if base <= i < base+size}
        elif kind == "edges":
            suffix, size = "e", len(t.mesh.faces)
            edge_map = _edge_lookup(t.mesh.dag)
            indices = set()
            for face, k in identifiers:
                if base <= face < base+size:
                    vs = t.mesh.faces[face - base]
                    a, b = vs[k], vs[(k+1) % len(vs)]
                    edge_id = edge_map.get((a, b) if a < b else (b, a))
                    if edge_id is not None:
                        indices.add(edge_id)
        else:
            flat = [u for row in t.mesh.uv_faces for u in row]
            suffix, size = "map", len(flat)
            indices = {flat[i-base] for i in identifiers if base <= i < base+size}
        base += size
        count += len(shells) if kind == "islands" else len(indices)
        # Maya accepts component ranges as one undoable selection command.
        start = previous = None
        for value in sorted(indices) + [None]:
            if start is not None and value != previous+1:
                span = str(start) if start == previous else "%d:%d" % (start, previous)
                result.append("%s.%s[%s]" % (path, suffix, span))
                start = None
            if start is None:
                start = value
            previous = value
    if result:
        cmds.select(result, replace=True)
    return count


def mark_change(t, mode):
    marks = {"edges": dict(t.marks["edges"]), "pins": list(t.marks["pins"])}
    if mode in ("pin", "unpin", "unpin_all"):
        old = set(marks["pins"])
        marks["pins"] = sorted(old.union(t.corners) if mode == "pin" else old.difference(t.corners))
    else:
        for f,k in t.edges:
            key = "%d,%d" % (f,k)
            if mode == "edge_clear":
                marks["edges"].pop(key, None)
            else:
                marks["edges"][key] = MARKS[mode]
    return marks


def select_marks(kind):
    targets = capture("inspect", "object")
    selection = om.MSelectionList()
    count = 0
    for t in targets:
        if kind == "pins":
            flat = [u for face in t.mesh.uv_faces for u in face]
            indices = {flat[i] for i in t.marks["pins"]}
            component = om.MFn.kMeshMapComponent
        else:
            indices = set()
            if t.marks["edges"]:
                edge_map = _edge_lookup(t.mesh.dag)
                for key in t.marks["edges"]:
                    f, k = map(int, key.split(","))
                    verts = t.mesh.faces[f]
                    a, b = verts[k], verts[(k+1) % len(verts)]
                    edge_id = edge_map.get((a, b) if a < b else (b, a))
                    if edge_id is not None:
                        indices.add(edge_id)
            component = om.MFn.kMeshEdgeComponent
        if indices:
            comp_fn = om.MFnSingleIndexedComponent()
            obj = comp_fn.create(component)
            comp_fn.addElements(sorted(indices))
            selection.add((t.mesh.dag, obj))
            count += len(indices)
    if count:
        om.MGlobal.setActiveSelectionList(selection)
    return count


def verify(targets, geometry=True):
    for t in targets:
        if geometry:
            t.mesh.verify()
        elif not t.mesh.handle.isAlive() or not t.mesh.dag.isValid():
            raise ValueError("计算期间原模型已移除。")
        node = t.mesh.dag.fullPathName()
        value = cmds.getAttr(node+"."+ATTR) if cmds.attributeQuery(ATTR,node=node,exists=True) else ""
        if (value or "") != t.saved:
            raise ValueError("计算期间约束已经改变，请重新执行。")


def store(targets, mode, verify_geometry=True):
    if verify_geometry:
        verify(targets)
    else:
        verify(targets, geometry=False)
    changes = [(t,mark_change(t,mode)) for t in targets]
    changes = [(t,m) for t,m in changes if t.marks != m]
    if not changes:
        return False
    edited = False
    was_on = cmds.undoInfo(q=True,state=True)
    if not was_on:
        cmds.undoInfo(stateWithoutFlush=True)
    cmds.undoInfo(openChunk=True,chunkName="RizomUV Constraints")
    try:
        for t,marks in changes:
            name = t.mesh.dag.fullPathName()
            if not cmds.attributeQuery(ATTR,node=name,exists=True):
                cmds.addAttr(name,longName=ATTR,dataType="string",hidden=True)
                edited = True
            meta = dict(t.metadata)
            entry = dict(meta.get(t.mesh.uv_set, {})) if meta.get(t.mesh.uv_set, {}).get("topology") == t.signature else {}
            entry.update(topology=t.signature, marks=marks)
            meta[t.mesh.uv_set] = entry
            cmds.setAttr(name+"."+ATTR,json.dumps(meta,separators=(",",":")),type="string")
            edited = True
    except BaseException:
        cmds.undoInfo(closeChunk=True)
        if edited:
            cmds.undo()
        raise
    else:
        cmds.undoInfo(closeChunk=True)
    finally:
        if not was_on:
            cmds.undoInfo(stateWithoutFlush=False)
    return True


def preserve_marks(targets, results, keep_outside=False):
    """Re-anchor pins and directional edges when a native cut or weld changes UV IDs."""
    for t, (_, rows) in zip(targets, results):
        stacks = stack_groups(t) if keep_outside else {}
        if not (t.marks["pins"] or t.marks["edges"] or stacks):
            continue
        sig = _signature(t.mesh.faces, rows)
        if sig == t.signature:
            continue
        before = t.mesh.uv_faces
        flat = [u for row in before for u in row]
        pinned_uv = {flat[i] for i in t.marks["pins"]}
        old_edges = {}
        for key, kind in t.marks["edges"].items():
            f, k = map(int, key.split(","))
            old_edges[tuple(sorted((before[f][k], before[f][(k+1) % len(before[f])])))]=kind
        first_uv, first_edge, pinned, constrained = {}, {}, set(), {}
        corner = 0
        for f, (old, new) in enumerate(zip(before, rows)):
            for k, (a, b) in enumerate(zip(old, new)):
                first = first_uv.setdefault(b, corner+k)
                if a in pinned_uv:
                    pinned.add(first)
                n = (k+1) % len(old)
                new_pair = tuple(sorted((b, new[n])))
                edge_key = first_edge.setdefault(new_pair, "%d,%d" % (f,k))
                kind = old_edges.get(tuple(sorted((a, old[n]))))
                if kind:
                    constrained[edge_key] = kind if constrained.get(edge_key, kind) == kind else "EdgeA"
            corner += len(new)
        meta = dict(t.metadata)
        meta[t.mesh.uv_set] = {"topology":sig, "marks":{"pins":sorted(pinned), "edges":constrained}}
        if stacks and not t.object_mode:
            processed = set(t.polys)
            kept = {token:[f for f in seeds if f not in processed] for token,seeds in stacks.items()}
            meta[t.mesh.uv_set]["stacks"] = {k:v for k,v in kept.items() if v}
        cmds.setAttr(t.mesh.dag.fullPathName()+"."+ATTR, json.dumps(meta,separators=(",",":")), type="string")


def request(targets, mode, settings, anchor=None):
    data = dict(ar.DEFAULTS)
    data.update(autoseams.DEFAULTS)
    data.update(settings, mode=mode)
    as_islands = (settings.get("as_islands", False) or all(t.object_mode for t in targets) or
                  mode in ar.ALIGN + ar.DISTRIBUTE + ar.GAP + ar.FLIP + ar.FIT
                  and all(t.complete_shells for t in targets))
    data["as_islands"] = as_islands
    if mode == "pack" or as_islands and data["group_mode"] and mode in ar.DISTRIBUTE + ar.GAP:
        _include_group_members(targets)
    data["full"] = all(t.full for t in targets)
    count = sum(len(t.shell_seeds) if as_islands else len(t.selected) for t in targets)
    minimum = 3 if mode in ar.DISTRIBUTE else 2 if mode in ar.GAP or mode in ar.ALIGN and as_islands else 0
    if count < minimum:
        raise ValueError("此操作至少需要 %d 个%s。" % (minimum, "UV 壳" if as_islands else "UV 点"))
    if mode in ("pack","seam_pack") and not data["full"] and (data["columns"], data["rows"]) != (1, 1):
        raise ValueError("局部排布使用一个图块。请把 UDIM 设为 1 × 1，或选择整个模型进行多图块排布。")
    if mode in ("pack", "mosaic", "sharp","seam_pack") and max(data["spacing"], data["margin"]) >= data["resolution"] / 2:
        raise ValueError("像素间距和边距需要小于贴图分辨率的一半。")
    data.update(corners=[], edges=[], polys=[], shells=[], pins=[], constraints={}, groups={})
    prims = {t.primitive for t in targets}
    data["primitive"] = next(iter(prims)) if len(prims) == 1 else "Vertex"
    if mode in autoseams.ACTIONS:
        data["seam_reset"] = all(t.object_mode for t in targets)
        if not data["seam_reset"] and any(len(u)!=len(v) for t in targets for u,v in zip(t.mesh.uv_faces,t.mesh.faces)):
            raise ValueError("有尚未映射的面。选择「整个模型」可从三维几何生成 UV。")
        data["auto_options"] = autoseams.options(data)
        data["auto_unfold"] = autoseams.unfold_options(data)
        if not data["full"]:
            base, faces = 0, []
            for t in targets:
                faces.extend(base+f for f in t.polys)
                base += len(t.mesh.faces)
            data["seam_faces"] = faces
        if data["seam_smooth"] == "Map":
            weights = []
            for t in targets:
                fn = om.MFnMesh(t.mesh.dag)
                if not fn.getColorSetNames():
                    raise ValueError(t.mesh.dag.partialPathName()+" 没有顶点颜色集。请创建颜色集，或将细节降噪切到 On。")
                colors = fn.getVertexColors(fn.currentColorSetName(), om.MColor((0.,0.,0.,1.)))
                weights.extend(max(0.,min(1.,color.r)) for color in colors)
            data["smooth_weights"] = weights
    if mode in ar.NATIVE:
        data["native"] = ar.NATIVE[mode]
    if mode in ar.FLIP and data["flip_space"] == "Tile":
        axis = 0 if mode in ar.FLIP[:3] else 1
        coordinates = [t.mesh.uv[i][axis] for t in targets for i in t.selected]
        start = math.floor((min(coordinates)+max(coordinates))/2)
        data["tile_axis"] = start + dict(flip_left=0.,flip_u=.5,flip_right=1.,flip_top=1.,flip_v=.5,flip_bottom=0.)[mode]
    if mode in ar.ALIGN and data["crush"]:
        data["native"] = data["native"].replace("Align", "Crush")
    need_verts = (mode in ("pin","unpin","unpin_all") or
                  mode in ARRANGE_OPS and not as_islands or
                  mode == "topo_select" or mode in ("unfold","optimize") and not data["full"])
    need_shells = (mode in autoseams.ACTIONS and not data["seam_reset"] or mode in ar.TOPO or
                   mode in ar.SYMMETRY or mode in ("sample","density") or
                   mode == "pack" and not data["full"] or mode in ARRANGE_OPS and as_islands)
    send_edges = mode in EDGE_OPS | LINE_OPS or (mode in ARRANGE_OPS or mode == "topo_select") and data["primitive"] == "Edge"
    send_polys = mode in GRID_OPS or (mode in ARRANGE_OPS or mode == "topo_select") and data["primitive"] == "Polygon"
    indexed = (mode in autoseams.ACTIONS or need_verts or need_shells or send_edges or send_polys or
               any(stack_groups(t) for t in targets) or
               any(t.marks["pins"] or t.marks["edges"] for t in targets))
    fb = cb = 0
    for t in targets:
        if need_verts:
            data["corners"].extend(cb+i for i in t.corners)
        if need_shells:
            data["shells"].extend(fb+i for i in t.shell_seeds)
        if send_polys:
            data["polys"].extend(fb+i for i in t.polys)
        if send_edges:
            for f,k in t.edges:
                data["edges"].extend((fb+f,k))
        data["pins"].extend(cb+i for i in t.marks["pins"])
        for token, faces in stack_groups(t).items():
            data["groups"].setdefault(token, []).extend(fb+f for f in faces)
        for pair,kind in t.marks["edges"].items():
            f,k = map(int,pair.split(","))
            data["constraints"].setdefault(kind,[]).extend((fb+f,k))
        if indexed:
            cb += sum(len(row) for row in t.mesh.faces)
        fb += len(t.mesh.faces)
    data["indexed"] = indexed
    if mode == "weld":
        first = None
        side_known = bool(anchor and (len(anchor) < 4 or anchor[3]))
        if side_known or data["primitive"] != "Edge" or settings.get("has_fixed_source"):
            first = _source_face(targets, anchor)
            if first is None and data["primitive"] != "Edge":
                first = _source_face(targets, leading_face())
        if first is not None:
            data["weld_anchor_face"] = first
    if mode in ar.TOPO:
        first = _source_face(targets, anchor)
        if first is None:
            first = _source_face(targets, leading_face())
        data["source_face"] = first if first is not None else data["shells"][0]
        if data["source_mode"] in ("first","auto") and len(data["shells"]) < 2:
            if mode == "topo_select":
                data["source_mode"] = "visible"
            else:
                raise ValueError("请选取源壳和至少一个目标壳，或将 Island Source 切到 Visible。")
    return data


def compose(targets, raw, mode):
    if mode in ("seam_unfold","seam_pack"):
        return [_seam_result(t,coords,rows) for t,(coords,rows) in zip(targets,raw)]
    if mode in TOPOLOGY_OPS:
        return raw
    results = []
    for t,(coords, rows) in zip(targets,raw):
        uv = list(t.mesh.uv)
        forward, back = {}, {}
        for before, after in zip(t.mesh.uv_faces, rows):
            for a,b in zip(before,after):
                if forward.setdefault(a,b) != b or back.setdefault(b,a) != a:
                    raise ValueError("该操作意外改变了 UV 接缝，已停止写回。")
        all_native = mode in ar.ISLAND_ALIGN + ar.SYMMETRY + ar.TOPO[1:] or mode in ar.DISTRIBUTE + ar.GAP
        for i in forward if all_native else t.selected:
            value = coords[forward[i]]
            # Native OBJ serializes to seven significant figures. Keep unmodified Maya floats exact.
            u,v = uv[i]
            if not (math.isclose(u,value[0],rel_tol=5e-7,abs_tol=5e-8) and
                    math.isclose(v,value[1],rel_tol=5e-7,abs_tol=5e-8)):
                uv[i] = value
        results.append((uv,t.mesh.uv_faces))
    return results


def _seam_result(t, coords, rows):
    if t.full or t.object_mode:
        return coords, rows
    # Partial auto-seaming may split UV IDs. Keep every untouched island's original
    # indices and float coordinates, and reuse the slots vacated by the edited islands.
    changed = set(t.polys)
    preserved = {u for f,row in enumerate(t.mesh.uv_faces) if f not in changed for u in row}
    available = iter(sorted(t.selected-preserved))
    uv = list(t.mesh.uv)
    faces = list(t.mesh.uv_faces)
    remap = {}
    for f in sorted(changed):
        for idx in rows[f]:
            if idx not in remap:
                slot = next(available, len(uv))
                remap[idx] = slot
                if slot == len(uv):
                    uv.append(coords[idx])
                else:
                    uv[slot] = coords[idx]
        faces[f] = tuple(remap[idx] for idx in rows[f])
    return uv, faces
