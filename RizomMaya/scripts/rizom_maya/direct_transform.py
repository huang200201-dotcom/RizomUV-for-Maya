"""Apply local UV and geometry tools directly to captured Maya coordinates."""

import math

from maya.api import OpenMaya as om

from . import arrangement as ar, scope

_ANGLES = {"left": 90.0, "right": -90.0, "half": 180.0}
_FLIP_AXIS = {"flip_left": 0, "flip_u": 0, "flip_right": 0,
              "flip_bottom": 1, "flip_v": 1, "flip_top": 1}
_ALIGN_AXIS = {"align_left": 0, "align_u": 0, "align_right": 0,
               "align_bottom": 1, "align_v": 1, "align_top": 1}
_DIST_MODES = frozenset(ar.DISTRIBUTE + ar.GAP)
_FIT_MODES = frozenset(ar.FIT)
MODES = (frozenset(_ANGLES) | {"custom"} | frozenset(_FLIP_AXIS) |
         frozenset(_ALIGN_AXIS) | _DIST_MODES | _FIT_MODES | {"density"})


def _shell_ids(target):
    ids = getattr(target, "shell_ids", None)
    if ids is None:
        ids = om.MFnMesh(target.mesh.dag).getUvShellsIds(target.mesh.uv_set)[1]
    return ids


def _island_uv_groups(targets):
    """Yield (target_index, shell_id, uv_ids) for each selected island."""
    for n, target in enumerate(targets):
        shell_ids = _shell_ids(target)
        islands = {}
        for uv_id in target.selected:
            islands.setdefault(shell_ids[uv_id], []).append(uv_id)
        for shell_id, ids in islands.items():
            yield n, shell_id, ids


def _selected_groups(targets, separate_shells):
    if not separate_shells:
        yield [(n, t.selected) for n, t in enumerate(targets)]
        return
    for n, _, ids in _island_uv_groups(targets):
        yield [(n, ids)]


def _bounds(targets, group, axis):
    lo = math.inf
    hi = -math.inf
    for n, ids in group:
        coords = targets[n].mesh.uv
        for i in ids:
            val = coords[i][axis]
            if val < lo:
                lo = val
            if val > hi:
                hi = val
    return lo, hi


def _store(coords, index, x, y):
    # Match scope.compose's tolerance for coordinates that did not materially move.
    u, v = coords[index]
    if (abs(x - u) > max(5e-8, 5e-7 * max(abs(x), abs(u))) or
            abs(y - v) > max(5e-8, 5e-7 * max(abs(y), abs(v)))):
        coords[index] = (x, y)


def _island_areas(targets):
    """Compute per-island (target_index, shell_id, area_3d, area_2d, uv_ids) matching RizomUV."""
    items = []
    for n, target in enumerate(targets):
        mesh = target.mesh
        pts = mesh.points
        uvs = mesh.uv
        shell_ids = _shell_ids(target)
        touched = {shell_ids[u] for u in target.selected}
        a3 = {s: 0.0 for s in touched}
        a2 = {s: 0.0 for s in touched}
        uv_sets = {s: [] for s in touched}
        for u in target.selected:
            uv_sets[shell_ids[u]].append(u)
        for fv, fuv in zip(mesh.faces, mesh.uv_faces):
            if not fuv:
                continue
            sid = shell_ids[fuv[0]]
            if sid not in touched:
                continue
            # Fan triangulation 3D area (matches RizomUV GetAreaXYZ to ~1e-12).
            x0, y0, z0 = pts[fv[0]]
            f3 = 0.0
            for k in range(1, len(fv) - 1):
                x1, y1, z1 = pts[fv[k]]
                x2, y2, z2 = pts[fv[k + 1]]
                ax, ay, az = x1 - x0, y1 - y0, z1 - z0
                bx, by, bz = x2 - x0, y2 - y0, z2 - z0
                cx = ay * bz - az * by
                cy = az * bx - ax * bz
                cz = ax * by - ay * bx
                f3 += 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)
            a3[sid] += f3
            # Shoelace 2D UV polygon area.
            s = 0.0
            m = len(fuv)
            u_prev, v_prev = uvs[fuv[-1]]
            for k in range(m):
                u_cur, v_cur = uvs[fuv[k]]
                s += u_prev * v_cur - u_cur * v_prev
                u_prev, v_prev = u_cur, v_cur
            a2[sid] += abs(s) * 0.5
        for sid in touched:
            if a3[sid] <= 0.0 or a2[sid] <= 0.0:
                raise ValueError("所选 UV 壳的三维或 UV 面积为零。")
            items.append((n, sid, a3[sid], a2[sid], uv_sets[sid]))
    return items


def _apply_density(targets, request):
    resolution = request["resolution"]
    target_density = request["density"]
    items = _island_areas(targets)
    results = [(list(t.mesh.uv), t.mesh.uv_faces) for t in targets]
    for n, _, area3, area2, uv_ids in items:
        ratio = target_density / (resolution * math.sqrt(area2 / area3))
        if abs(ratio - 1.0) <= 1e-12:
            continue
        u0, u1 = _bounds(targets, [(n, uv_ids)], 0)
        v0, v1 = _bounds(targets, [(n, uv_ids)], 1)
        mid_u, mid_v = (u0 + u1) * 0.5, (v0 + v1) * 0.5
        coords = results[n][0]
        for i in uv_ids:
            u, v = coords[i]
            _store(coords, i, mid_u + (u - mid_u) * ratio, mid_v + (v - mid_v) * ratio)
    return results


def _apply_align(targets, request):
    mode = request["mode"]
    crush = bool(request.get("crush", False))
    as_islands = bool(request["as_islands"])
    if not as_islands and not crush and request.get("primitive") in ("Edge", "Polygon"):
        return None
    axis = _ALIGN_AXIS[mode]
    all_group = [(n, t.selected) for n, t in enumerate(targets)]
    g_lo, g_hi = _bounds(targets, all_group, axis)
    if mode in ("align_left", "align_bottom"):
        target_val = g_lo
    elif mode in ("align_right", "align_top"):
        target_val = g_hi
    else:
        target_val = (g_lo + g_hi) * 0.5
    results = [(list(t.mesh.uv), t.mesh.uv_faces) for t in targets]
    if crush or not as_islands:
        for n, t in enumerate(targets):
            coords = results[n][0]
            for i in t.selected:
                u, v = coords[i]
                if axis:
                    _store(coords, i, u, target_val)
                else:
                    _store(coords, i, target_val, v)
        return results
    for n, _, uv_ids in _island_uv_groups(targets):
        lo, hi = _bounds(targets, [(n, uv_ids)], axis)
        if mode in ("align_left", "align_bottom"):
            delta = target_val - lo
        elif mode in ("align_right", "align_top"):
            delta = target_val - hi
        else:
            delta = target_val - (lo + hi) * 0.5
        if abs(delta) <= 1e-12:
            continue
        coords = results[n][0]
        for i in uv_ids:
            u, v = coords[i]
            if axis:
                _store(coords, i, u, v + delta)
            else:
                _store(coords, i, u + delta, v)
    return results


def _apply_distribute(targets, request):
    if not request["as_islands"]:
        return None
    mode = request["mode"]
    is_u = mode in ("dist_left", "dist_u", "dist_right", "gap_h")
    axis = 0 if is_u else 1
    use_groups = bool(request.get("group_mode", True))
    groups = []
    by_key = {}
    face_base = 0
    for n, target in enumerate(targets):
        mesh = target.mesh
        shell_ids = _shell_ids(target)
        stored = scope.stack_groups(target) if use_groups else {}
        shell_token = {}
        for token, faces in stored.items():
            for f in faces:
                if mesh.uv_faces[f]:
                    shell_token[shell_ids[mesh.uv_faces[f][0]]] = token
        # Seed face per shell for deterministic tie-breaking matching arrange.lua.
        shell_first_face = {}
        for f in target.shell_seeds:
            if mesh.uv_faces[f]:
                shell_first_face[shell_ids[mesh.uv_faces[f][0]]] = face_base + f
        islands = {}
        for u in target.selected:
            islands.setdefault(shell_ids[u], []).append(u)
        for sid, uv_ids in islands.items():
            lo, hi = _bounds(targets, [(n, uv_ids)], axis)
            token = shell_token.get(sid)
            key = ("g", token) if token is not None else ("s", n, sid)
            g = by_key.get(key)
            first_f = shell_first_face.get(sid, face_base)
            if g is None:
                g = {"members": [], "lo": lo, "hi": hi, "order": first_f}
                by_key[key] = g
                groups.append(g)
            else:
                if lo < g["lo"]:
                    g["lo"] = lo
                if hi > g["hi"]:
                    g["hi"] = hi
                if first_f < g["order"]:
                    g["order"] = first_f
            g["members"].append((n, uv_ids))
        face_base += len(mesh.faces)
    gap = mode in ("gap_h", "gap_v")
    results = [(list(t.mesh.uv), t.mesh.uv_faces) for t in targets]
    if len(groups) < (2 if gap else 3):
        return results
    high = mode in ("dist_right", "dist_top")
    low = gap or mode in ("dist_left", "dist_bottom")
    for g in groups:
        g["anchor"] = g["lo"] if low else g["hi"] if high else (g["lo"] + g["hi"]) * 0.5
    groups.sort(key=lambda g: (g["anchor"], g["order"]))
    first, last = groups[0], groups[-1]
    if gap:
        gap_mode = request["gap_mode"]
        if gap_mode == "Available":
            width = sum(g["hi"] - g["lo"] for g in groups)
            step = (last["hi"] - first["lo"] - width) / (len(groups) - 1)
        elif gap_mode == "Pixel":
            step = request["gap_px"] / request["resolution"]
        else:
            step = request["gap_uv"]
    else:
        step = (last["anchor"] - first["anchor"]) / (len(groups) - 1)
    pos = first["anchor"]
    for g in groups:
        delta = pos - g["anchor"]
        if abs(delta) > 1e-12:
            for n, uv_ids in g["members"]:
                coords = results[n][0]
                for i in uv_ids:
                    u, v = coords[i]
                    if is_u:
                        _store(coords, i, u + delta, v)
                    else:
                        _store(coords, i, u, v + delta)
        pos += step + ((g["hi"] - g["lo"]) if gap else 0.0)
    return results


def _snap_range(lo, hi, step, mode):
    eps = 1e-9
    if mode == "fit_larger":
        lo_n = math.floor(lo / step + eps) * step
        hi_n = math.ceil(hi / step - eps) * step
    elif mode == "fit_smaller":
        lo_n = math.ceil(lo / step - eps) * step
        hi_n = math.floor(hi / step + eps) * step
    else:
        lo_n = round(lo / step) * step
        hi_n = round(hi / step) * step
    return lo_n, hi_n


def _apply_fit(targets, request):
    mode = request["mode"]
    multi = bool(request.get("fit_multi", True))
    as_islands = bool(request["as_islands"])
    if multi and not as_islands:
        return None
    if not as_islands and request.get("primitive") == "Edge":
        return None
    res = request["resolution"]
    gu = 1.0 / (res if request["fit_pixels"] else request["grid_u"])
    gv = 1.0 / (res if request["fit_pixels"] else request["grid_v"])
    results = [(list(t.mesh.uv), t.mesh.uv_faces) for t in targets]
    for group in _selected_groups(targets, multi):
        u0, u1 = _bounds(targets, group, 0)
        v0, v1 = _bounds(targets, group, 1)
        du, dv = u1 - u0, v1 - v0
        if du <= 1e-12 or dv <= 1e-12:
            return None
        nu0, nu1 = _snap_range(u0, u1, gu, mode)
        nv0, nv1 = _snap_range(v0, v1, gv, mode)
        if nu1 <= nu0 + 1e-12 or nv1 <= nv0 + 1e-12:
            return None
        su = (nu1 - nu0) / du
        sv = (nv1 - nv0) / dv
        for n, ids in group:
            coords = results[n][0]
            for i in ids:
                u, v = coords[i]
                _store(coords, i, nu0 + (u - u0) * su, nv0 + (v - v0) * sv)
    return results


def result(targets, request):
    """Return host.apply's input for supported UV transforms, or None for native evaluation."""
    mode = request["mode"]
    if mode not in MODES:
        return None
    if request["as_islands"] and not all(t.complete_shells for t in targets):
        return None
    if mode == "density":
        return _apply_density(targets, request)
    if mode in _ALIGN_AXIS:
        return _apply_align(targets, request)
    if mode in _DIST_MODES:
        return _apply_distribute(targets, request)
    if mode in _FIT_MODES:
        return _apply_fit(targets, request)
    rotation = mode not in _FLIP_AXIS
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
                    _store(coords, i, mid_u + cosine * u - sine * v, mid_v + sine * u + cosine * v)
        else:
            axis = _FLIP_AXIS[mode]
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


def evaluate(targets, request):
    """Evaluate local-only tools immediately without waking RizomUV.

    Returns (response, result) matching Panel.complete(response, result), or None.
    """
    mode = request["mode"]
    if mode in scope.MARKS:
        return "marks", None
    if mode == "sample":
        items = _island_areas(targets)
        a3 = sum(item[2] for item in items)
        a2 = sum(item[3] for item in items)
        return "%.14g" % (request["resolution"] * math.sqrt(a2 / a3)), None
    coords = result(targets, request)
    if coords is not None:
        return "uv", coords
    return None
