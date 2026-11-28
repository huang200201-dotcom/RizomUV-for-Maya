"""Apply the panel's affine UV tools to captured Maya coordinates."""

import math

from maya.api import OpenMaya as om

_ANGLES = {"left": 90.0, "right": -90.0, "half": 180.0}
_AXIS = {"flip_left": 0, "flip_u": 0, "flip_right": 0,
         "flip_bottom": 1, "flip_v": 1, "flip_top": 1}
MODES = frozenset(_ANGLES) | {"custom"} | frozenset(_AXIS)


def _selected_groups(targets, separate_shells):
    if not separate_shells:
        yield [(n, t.selected) for n, t in enumerate(targets)]
        return
    for n, target in enumerate(targets):
        mesh = target.mesh
        shell_ids = om.MFnMesh(mesh.dag).getUvShellsIds(mesh.uv_set)[1]
        islands = {}
        for uv_id in target.selected:
            islands.setdefault(shell_ids[uv_id], []).append(uv_id)
        for ids in islands.values():
            yield [(n, ids)]


def _bounds(targets, group, axis):
    extents = []
    for n, ids in group:
        coords = targets[n].mesh.uv
        extents.append((min(coords[i][axis] for i in ids), max(coords[i][axis] for i in ids)))
    return min(pair[0] for pair in extents), max(pair[1] for pair in extents)


def _store(coords, index, x, y):
    # Match scope.compose's tolerance for coordinates that did not materially move.
    u, v = coords[index]
    if (abs(x-u) > max(5e-8, 5e-7*max(abs(x), abs(u))) or
            abs(y-v) > max(5e-8, 5e-7*max(abs(y), abs(v)))):
        coords[index] = (x, y)


def result(targets, request):
    """Return host.apply's input for supported transforms, or None for native evaluation."""
    mode = request["mode"]
    if mode not in MODES or request.get("pins") or request.get("constraints") or request.get("groups"):
        return None
    if request["as_islands"] and not all(t.complete_shells for t in targets):
        return None
    rotation = mode not in _AXIS
    space = request["flip_space"] if not rotation else None
    if not rotation and request.get("primitive") == "Edge" and not request["as_islands"]:
        # Native edge selections may include the opposite side of a UV seam.
        return None
    if space == "Multi" and not request["as_islands"]:
        # Native MultiBBox can operate on separate chunks of a component selection.
        return None
    results = [(list(t.mesh.uv), t.mesh.uv_faces) for t in targets]
    if rotation:
        angle = request["rotation"] if mode == "custom" else _ANGLES[mode]
        radians = math.radians(angle)
        cosine, sine = math.cos(radians), math.sin(radians)
    for group in _selected_groups(targets, space == "Multi"):
        if rotation:
            u0, u1 = _bounds(targets, group, 0)
            v0, v1 = _bounds(targets, group, 1)
            mid_u, mid_v = (u0 + u1) * 0.5, (v0 + v1) * 0.5
            for n, ids in group:
                coords = results[n][0]
                for i in ids:
                    u, v = coords[i][0] - mid_u, coords[i][1] - mid_v
                    _store(coords, i, mid_u + cosine*u - sine*v, mid_v + sine*u + cosine*v)
        else:
            axis = _AXIS[mode]
            if space == "World":
                pivot = 0.0
            elif space == "Tile":
                pivot = request["tile_axis"]
            else:
                low, high = _bounds(targets, group, axis)
                if mode in ("flip_left", "flip_bottom"):
                    pivot = low
                elif mode in ("flip_right", "flip_top"):
                    pivot = high
                else:
                    pivot = (low + high) * 0.5
            twice_pivot = 2.0 * pivot
            for n, ids in group:
                coords = results[n][0]
                for i in ids:
                    u, v = coords[i]
                    if axis:
                        _store(coords, i, u, twice_pivot - v)
                    else:
                        _store(coords, i, twice_pivot - u, v)
    return results
