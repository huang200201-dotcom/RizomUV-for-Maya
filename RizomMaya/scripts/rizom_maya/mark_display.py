"""Resolve the current UV set's saved directional constraints for display."""

import json
import math

from maya.api import OpenMaya as om

from . import host, scope


EDGE_COLORS = {"EdgeH": "#36D9F5", "EdgeV": "#FF994D", "EdgeA": "#CF8AFF"}
ISOLATE_SET = "textureEditorIsolateSelectSet"

# Cache validated edge UV-index pairs + live DAG handle per (shape, visible_faces)
# so interactive UV dragging reads only UV coordinates in ~0.03 ms with zero SHA-256 or JSON I/O.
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


def _pairs_to_lines(pairs_by_kind, us, vs):
    isfinite = math.isfinite
    n_uv = len(us)
    result = {}
    for kind, pairs in pairs_by_kind.items():
        lines = []
        for a, b in pairs:
            if a < n_uv and b < n_uv:
                ua, va, ub, vb = us[a], vs[a], us[b], vs[b]
                if isfinite(ua) and isfinite(va) and isfinite(ub) and isfinite(vb):
                    lines.append((ua, va, ub, vb))
        if lines:
            result[kind] = tuple(lines)
    return result


def _pairs_to_lines_sparse(pairs_by_kind, mesh, uv_set, unique_ids):
    isfinite = math.isfinite
    coords = {uid: mesh.getUV(uid, uv_set) for uid in unique_ids}
    result = {}
    for kind, pairs in pairs_by_kind.items():
        lines = []
        for a, b in pairs:
            ua, va = coords[a]
            ub, vb = coords[b]
            if isfinite(ua) and isfinite(va) and isfinite(ub) and isfinite(vb):
                lines.append((ua, va, ub, vb))
        if lines:
            result[kind] = tuple(lines)
    return result


def _read_from_cached(cached):
    handle, dag, uv_set, _raw, num_polys, num_uvs, pairs_by_kind, unique_ids = cached
    if not handle.isValid() or not handle.isAlive() or not dag.isValid():
        return None
    mesh = om.MFnMesh(dag)
    if mesh.numPolygons != num_polys or mesh.numUVs(uv_set) != num_uvs:
        return None
    if not pairs_by_kind:
        return {}
    if len(unique_ids) <= 32:
        return _pairs_to_lines_sparse(pairs_by_kind, mesh, uv_set, unique_ids)
    us, vs = mesh.getUVs(uv_set)
    return _pairs_to_lines(pairs_by_kind, us, vs)


def fast_edge_segments(shape_name, visible_faces=None):
    """Hot-path coordinate refresh for interactive UV drags; falls back to full edge_segments."""
    try:
        if visible_faces is not None and not visible_faces:
            return {}
        cached = _topo_cache.get((shape_name, visible_faces))
        if cached is not None:
            result = _read_from_cached(cached)
            if result is not None:
                return result
    except (RuntimeError, ValueError, TypeError, IndexError, KeyError, AttributeError):
        pass
    return edge_segments(shape_name, visible_faces, coords_only=True)


def edge_segments(shape_name, visible_faces=None, coords_only=False):
    """Return UV lines by constraint type. Rebuild topology only when needed."""
    try:
        if visible_faces is not None and not visible_faces:
            return {}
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
            return {}
        uv_set = mesh.currentUVSetName()
        if mesh.isUVSetPerInstance(uv_set):
            return {}
        raw = mesh.findPlug(scope.ATTR, False).asString()
        if not raw:
            clear_cache(name)
            return {}
        handle = om.MObjectHandle(dag.node())
        num_polys = mesh.numPolygons
        num_uvs = mesh.numUVs(uv_set)

        entry = json.loads(raw).get(uv_set, {})
        edges = entry.get("marks", {}).get("edges", {})
        if not isinstance(edges, dict) or not edges:
            _topo_cache[cache_key] = (handle, dag, uv_set, raw, num_polys, num_uvs, {}, ())
            return {}

        counts, vertices = mesh.getVertices()
        faces = host._rows(counts, list(vertices))
        uv_counts, ids = mesh.getAssignedUVs(uv_set)
        uv_faces = host._rows(uv_counts, list(ids))
        if entry.get("topology") != scope._signature(faces, uv_faces):
            _topo_cache[cache_key] = (handle, dag, uv_set, raw, num_polys, num_uvs, {}, ())
            return {}

        visible_edges = None
        if visible_faces is not None:
            # The stored face corner is canonical. A welded edge can still be
            # visible on its other face, while a UV seam has two distinct pairs.
            visible_edges = set()
            for face in visible_faces:
                if 0 <= face < len(uv_faces):
                    row = uv_faces[face]
                    visible_edges.update((min(a, b), max(a, b)) for a, b in zip(row, row[1:] + row[:1]))

        pairs_by_kind = {}
        unique = set()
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
        frozen = {kind: tuple(pairs) for kind, pairs in pairs_by_kind.items()}
        unique_ids = tuple(sorted(unique))
        _topo_cache[cache_key] = (handle, dag, uv_set, raw, num_polys, num_uvs, frozen, unique_ids)
        if not frozen:
            return {}
        if len(unique_ids) <= 32:
            return _pairs_to_lines_sparse(frozen, mesh, uv_set, unique_ids)
        us, vs = mesh.getUVs(uv_set)
        return _pairs_to_lines(frozen, us, vs)
    except (RuntimeError, ValueError, TypeError, IndexError, AttributeError):
        # A deleted shape, invalid legacy metadata or incomplete evaluation should
        # only suppress this mesh's display; scene data is never modified here.
        return {}
