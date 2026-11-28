"""Resolve the current UV set's saved directional constraints for display."""

import json
import math

from maya.api import OpenMaya as om

from . import host, scope


EDGE_COLORS = {"EdgeH": "#36D9F5", "EdgeV": "#FF994D", "EdgeA": "#CF8AFF"}
ISOLATE_SET = "textureEditorIsolateSelectSet"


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


def edge_segments(shape_name, visible_faces=None):
    """Return UV lines by constraint type. Rebuild on mesh changes, not viewport paints."""
    try:
        if visible_faces is not None and not visible_faces:
            return {}
        dag = host._mesh_path(shape_name) if isinstance(shape_name, str) else shape_name
        mesh = om.MFnMesh(dag)
        if mesh.isIntermediateObject or not mesh.hasAttribute(scope.ATTR):
            return {}
        uv_set = mesh.currentUVSetName()
        if mesh.isUVSetPerInstance(uv_set):
            return {}
        raw = mesh.findPlug(scope.ATTR, False).asString()
        entry = json.loads(raw).get(uv_set, {}) if raw else {}
        edges = entry.get("marks", {}).get("edges", {})
        if not isinstance(edges, dict) or not edges:
            return {}

        counts, vertices = mesh.getVertices()
        faces = host._rows(counts, list(vertices))
        uv_counts, ids = mesh.getAssignedUVs(uv_set)
        uv_faces = host._rows(uv_counts, list(ids))
        if entry.get("topology") != scope._signature(faces, uv_faces):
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
        us, vs = mesh.getUVs(uv_set)
        result = {}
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
            line = (us[a], vs[a], us[b], vs[b])
            if all(map(math.isfinite, line)):
                result.setdefault(kind, []).append(line)
        return {kind: tuple(lines) for kind, lines in result.items()}
    except (RuntimeError, ValueError, TypeError, IndexError, AttributeError):
        # A deleted shape, invalid legacy metadata or incomplete evaluation should
        # only suppress this mesh's display; scene data is never modified here.
        return {}
