"""Resolve the current UV set's saved constraints, pinned UVs, and island groups for display."""

import json
import math

from maya.api import OpenMaya as om

from . import arrangement as ar, host, scope


EDGE_COLORS = {"EdgeH": "#36D9F5", "EdgeV": "#FF994D", "EdgeA": "#CF8AFF"}
PIN_COLOR = "#FF4D6D"
LOCK_COLOR = "#36D9F5"
MARK_COLORS = dict(EDGE_COLORS, Pin=PIN_COLOR)
GROUP_COLORS = {
    "rigid": "#4CC9F0",
    "strongbox": "#4CC9F0",
    "box": "#7AE582",
    "locked_frame": "#C77DFF",
    "stack": "#FFD166",
    "locked": LOCK_COLOR,
}
GROUP_TAGS = {
    "rigid": "R",
    "strongbox": "C",
    "box": "G",
    "locked_frame": "F",
    "stack": "S",
    "locked": "L",
}
SOLID_GROUP_MODES = frozenset(("locked", "locked_frame"))
ISOLATE_SET = "textureEditorIsolateSelectSet"

# Cache validated edge UV pairs, pinned UV indices, group UV sets, and live DAG handle per
# (shape, visible_faces) so interactive UV drags read only UV coordinates in ~0.03 ms.
_topo_cache = {}


def clear_cache(shape_name=None):
    if shape_name is None:
        _topo_cache.clear()
    else:
        for key in [k for k in _topo_cache if k[0] == shape_name]:
            _topo_cache.pop(key, None)


def isolated_faces(shape_name=None):
    """Read Maya's UV isolation set. None denotes an explicit whole-object member."""
    result = {}
    try:
        selection = om.MSelectionList().add(ISOLATE_SET)
        members = om.MFnSet(selection.getDependNode(0)).getMembers(True)
        for i in range(members.length()):
            dag, component = members.getComponent(i)
            if component.isNull() and dag.node().hasFn(om.MFn.kTransform):
                for j in range(dag.numberOfShapesDirectlyBelow()):
                    shape = om.MDagPath(dag)
                    shape.extendToShape(j)
                    if shape.node().hasFn(om.MFn.kMesh):
                        result[shape.fullPathName()] = None
                continue
            if not dag.node().hasFn(om.MFn.kMesh):
                continue
            name = dag.fullPathName()
            if component.isNull():
                result[name] = None
            elif component.apiType() == om.MFn.kMeshPolygonComponent:
                faces = om.MFnSingleIndexedComponent(component)
                if faces.isComplete:
                    result[name] = None
                else:
                    selected = result.setdefault(name, set())
                    if selected is not None:
                        selected.update(faces.getElements())
    except (RuntimeError, TypeError):
        # Maya creates the native set only after adding faces for the first time.
        pass
    if shape_name is not None:
        name = shape_name if isinstance(shape_name, str) else shape_name.fullPathName()
        faces = result.get(name, ())
        return None if faces is None else frozenset(faces)
    return {name: None if faces is None else frozenset(faces) for name, faces in result.items()}


def _build_bulk(pairs_by_kind, pin_ids, group_uvs, us, vs):
    isfinite = math.isfinite
    n_uv = len(us)
    edges = {}
    for kind, pairs in pairs_by_kind.items():
        lines = []
        for a, b in pairs:
            if a < n_uv and b < n_uv:
                ua, va, ub, vb = us[a], vs[a], us[b], vs[b]
                if isfinite(ua) and isfinite(va) and isfinite(ub) and isfinite(vb):
                    lines.append((ua, va, ub, vb))
        if lines:
            edges[kind] = tuple(lines)
    pins = []
    for uid in pin_ids:
        if uid < n_uv:
            u, v = us[uid], vs[uid]
            if isfinite(u) and isfinite(v):
                pins.append((u, v))
    boxes = []
    for token, mode, locked, color_hex, uids in group_uvs:
        u0 = v0 = math.inf
        u1 = v1 = -math.inf
        for uid in uids:
            if uid < n_uv:
                u, v = us[uid], vs[uid]
                if isfinite(u) and isfinite(v):
                    if u < u0: u0 = u
                    if u > u1: u1 = u
                    if v < v0: v0 = v
                    if v > v1: v1 = v
        if u0 <= u1 and v0 <= v1:
            boxes.append((token, mode, locked, color_hex, u0, v0, u1, v1))
    return edges, tuple(pins), tuple(boxes)


def _build_sparse(pairs_by_kind, pin_ids, group_uvs, mesh, uv_set, unique_ids):
    isfinite = math.isfinite
    coords = {uid: mesh.getUV(uid, uv_set) for uid in unique_ids}
    edges = {}
    for kind, pairs in pairs_by_kind.items():
        lines = []
        for a, b in pairs:
            ua, va = coords[a]
            ub, vb = coords[b]
            if isfinite(ua) and isfinite(va) and isfinite(ub) and isfinite(vb):
                lines.append((ua, va, ub, vb))
        if lines:
            edges[kind] = tuple(lines)
    pins = []
    for uid in pin_ids:
        u, v = coords[uid]
        if isfinite(u) and isfinite(v):
            pins.append((u, v))
    boxes = []
    for token, mode, locked, color_hex, uids in group_uvs:
        u0 = v0 = math.inf
        u1 = v1 = -math.inf
        for uid in uids:
            u, v = coords[uid]
            if isfinite(u) and isfinite(v):
                if u < u0: u0 = u
                if u > u1: u1 = u
                if v < v0: v0 = v
                if v > v1: v1 = v
        if u0 <= u1 and v0 <= v1:
            boxes.append((token, mode, locked, color_hex, u0, v0, u1, v1))
    return edges, tuple(pins), tuple(boxes)


def _read_from_cached(cached):
    handle, dag, uv_set, _raw, num_polys, num_uvs, pairs_by_kind, pin_ids, group_uvs, unique_ids = cached
    if not handle.isValid() or not handle.isAlive() or not dag.isValid():
        return None
    mesh = om.MFnMesh(dag)
    if mesh.numPolygons != num_polys or mesh.numUVs(uv_set) != num_uvs:
        return None
    if not pairs_by_kind and not pin_ids and not group_uvs:
        return {}, (), ()
    if len(unique_ids) <= 32:
        return _build_sparse(pairs_by_kind, pin_ids, group_uvs, mesh, uv_set, unique_ids)
    us, vs = mesh.getUVs(uv_set)
    return _build_bulk(pairs_by_kind, pin_ids, group_uvs, us, vs)


def fast_mark_geometry(shape_name, visible_faces=None):
    """Hot-path refresh returning (edges_by_kind, pin_points, group_boxes) for interactive drags."""
    try:
        if visible_faces is not None and not visible_faces:
            return {}, (), ()
        cached = _topo_cache.get((shape_name, visible_faces))
        if cached is not None:
            result = _read_from_cached(cached)
            if result is not None:
                return result
    except (RuntimeError, ValueError, TypeError, IndexError, KeyError, AttributeError):
        pass
    return mark_geometry(shape_name, visible_faces, coords_only=True)


def mark_geometry(shape_name, visible_faces=None, coords_only=False):
    """Return (edges_by_kind, pin_points, group_boxes). Rebuild topology signature only when needed."""
    try:
        if visible_faces is not None and not visible_faces:
            return {}, (), ()
        name = shape_name if isinstance(shape_name, str) else shape_name.fullPathName()
        cache_key = (name, visible_faces)
        if coords_only:
            cached = _topo_cache.get(cache_key)
            if cached is not None:
                result = _read_from_cached(cached)
                if result is not None:
                    return result

        dag = host._mesh_path(shape_name) if isinstance(shape_name, str) else shape_name
        mesh = om.MFnMesh(dag)
        if mesh.isIntermediateObject or not mesh.hasAttribute(scope.ATTR):
            clear_cache(name)
            return {}, (), ()
        uv_set = mesh.currentUVSetName()
        if mesh.isUVSetPerInstance(uv_set):
            return {}, (), ()
        raw = mesh.findPlug(scope.ATTR, False).asString()
        if not raw:
            clear_cache(name)
            return {}, (), ()
        handle = om.MObjectHandle(dag.node())
        num_polys = mesh.numPolygons
        num_uvs = mesh.numUVs(uv_set)

        entry = json.loads(raw).get(uv_set, {})
        marks = entry.get("marks", {})
        edges = marks.get("edges", {}) if isinstance(marks, dict) else {}
        pins = marks.get("pins", []) if isinstance(marks, dict) else []
        stacks = entry.get("stacks", {}) if isinstance(entry, dict) else {}
        gmodes = entry.get("group_modes", {}) if isinstance(entry, dict) else {}
        gcolors = entry.get("group_colors", {}) if isinstance(entry, dict) else {}
        locks = entry.get("locks", []) if isinstance(entry, dict) else []
        has_edges = isinstance(edges, dict) and bool(edges)
        has_pins = isinstance(pins, list) and bool(pins)
        has_groups = isinstance(stacks, dict) and bool(stacks)
        has_locks = isinstance(locks, list) and bool(locks)
        if not has_edges and not has_pins and not has_groups and not has_locks:
            _topo_cache[cache_key] = (handle, dag, uv_set, raw, num_polys, num_uvs, {}, (), (), ())
            return {}, (), ()

        counts, vertices = mesh.getVertices()
        faces = host._rows(counts, list(vertices))
        uv_counts, ids = mesh.getAssignedUVs(uv_set)
        uv_faces = host._rows(uv_counts, list(ids))
        if entry.get("topology") != scope._signature(faces, uv_faces):
            _topo_cache[cache_key] = (handle, dag, uv_set, raw, num_polys, num_uvs, {}, (), (), ())
            return {}, (), ()

        visible_edges = None
        visible_uvs = None
        if visible_faces is not None:
            visible_edges = set() if has_edges else None
            visible_uvs = set() if (has_pins or has_groups or has_locks) else None
            for face in visible_faces:
                if 0 <= face < len(uv_faces):
                    row = uv_faces[face]
                    if visible_edges is not None:
                        visible_edges.update((min(a, b), max(a, b)) for a, b in zip(row, row[1:] + row[:1]))
                    if visible_uvs is not None:
                        visible_uvs.update(row)

        pairs_by_kind = {}
        unique = set()
        if has_edges:
            for key, kind in edges.items():
                if not isinstance(kind, str) or kind not in EDGE_COLORS:
                    continue
                try:
                    face, corner = map(int, key.split(","))
                except ValueError:
                    continue
                if not 0 <= face < len(uv_faces) or not 0 <= corner < len(uv_faces[face]):
                    continue
                row = uv_faces[face]
                a, b = row[corner], row[(corner + 1) % len(row)]
                if visible_edges is not None and (min(a, b), max(a, b)) not in visible_edges:
                    continue
                pairs_by_kind.setdefault(kind, []).append((a, b))
                unique.add(a)
                unique.add(b)

        pin_uv_set = set()
        if has_pins:
            flat = [u for row in uv_faces for u in row]
            n_flat = len(flat)
            for corner_idx in pins:
                if isinstance(corner_idx, int) and 0 <= corner_idx < n_flat:
                    uid = flat[corner_idx]
                    if visible_uvs is not None and uid not in visible_uvs:
                        continue
                    pin_uv_set.add(uid)
                    unique.add(uid)

        group_uvs = []
        if has_groups or has_locks:
            shell_ids = list(mesh.getUvShellsIds(uv_set)[1])
            uvs_by_shell = {}
            for uid, sid in enumerate(shell_ids):
                if visible_uvs is None or uid in visible_uvs:
                    uvs_by_shell.setdefault(sid, []).append(uid)
            locked_sids = set()
            if has_locks:
                for f in locks:
                    if isinstance(f, int) and 0 <= f < len(uv_faces) and uv_faces[f]:
                        locked_sids.add(shell_ids[uv_faces[f][0]])
            covered_locked = set()
            if has_groups:
                for token, seed_faces in stacks.items():
                    if not isinstance(seed_faces, list) or not seed_faces:
                        continue
                    g_sids = set()
                    for f in seed_faces:
                        if isinstance(f, int) and 0 <= f < len(uv_faces) and uv_faces[f]:
                            g_sids.add(shell_ids[uv_faces[f][0]])
                    g_uids = []
                    for sid in g_sids:
                        g_uids.extend(uvs_by_shell.get(sid, ()))
                    if g_uids:
                        all_locked = bool(g_sids) and g_sids.issubset(locked_sids)
                        if all_locked:
                            covered_locked.update(g_sids)
                        mode = gmodes.get(token, "stack") if isinstance(gmodes, dict) else "stack"
                        if mode not in GROUP_COLORS:
                            mode = "stack"
                        cidx = gcolors.get(token) if isinstance(gcolors, dict) else None
                        color_hex = ar.group_color(token, cidx)
                        g_tuple = tuple(g_uids)
                        group_uvs.append((token, mode, all_locked, color_hex, g_tuple))
                        unique.update(g_tuple)
            for sid in sorted(locked_sids - covered_locked):
                s_uids = uvs_by_shell.get(sid)
                if s_uids:
                    s_tuple = tuple(s_uids)
                    group_uvs.append(("__lock_%s_%d" % (name, sid), "locked", True, LOCK_COLOR, s_tuple))
                    unique.update(s_tuple)

        frozen = {kind: tuple(pairs) for kind, pairs in pairs_by_kind.items()}
        pin_ids = tuple(sorted(pin_uv_set))
        group_tuple = tuple(group_uvs)
        unique_ids = tuple(sorted(unique))
        _topo_cache[cache_key] = (
            handle, dag, uv_set, raw, num_polys, num_uvs, frozen, pin_ids, group_tuple, unique_ids
        )
        if not frozen and not pin_ids and not group_tuple:
            return {}, (), ()
        if len(unique_ids) <= 32:
            return _build_sparse(frozen, pin_ids, group_tuple, mesh, uv_set, unique_ids)
        us, vs = mesh.getUVs(uv_set)
        return _build_bulk(frozen, pin_ids, group_tuple, us, vs)
    except (RuntimeError, ValueError, TypeError, IndexError, AttributeError):
        return {}, (), ()


def fast_edge_segments(shape_name, visible_faces=None):
    return fast_mark_geometry(shape_name, visible_faces)[0]


def edge_segments(shape_name, visible_faces=None, coords_only=False):
    return mark_geometry(shape_name, visible_faces, coords_only=coords_only)[0]
