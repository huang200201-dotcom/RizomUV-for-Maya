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


def _shell_uv_areas(mesh, shell_ids):
    uvs = mesh.uv
    areas = {}
    for fuv in mesh.uv_faces:
        if not fuv:
            continue
        sid = shell_ids[fuv[0]]
        s = 0.0
        u_prev, v_prev = uvs[fuv[-1]]
        for uid in fuv:
            u_cur, v_cur = uvs[uid]
            s += u_prev * v_cur - u_cur * v_prev
            u_prev, v_prev = u_cur, v_cur
        areas[sid] = areas.get(sid, 0.0) + abs(s) * 0.5
    return areas


def _apply_weld(targets, request):
    """Local Move & Weld: 2D Procrustes similarity alignment + exact UV topology weld."""
    if request.get("unfold_after_cut", False):
        return None
    anchor_global = request.get("weld_anchor_face")
    results = []
    face_base = 0
    for target in targets:
        mesh = target.mesh
        n_faces = len(mesh.faces)
        anchor_local = None
        if anchor_global is not None and face_base <= anchor_global < face_base + n_faces:
            anchor_local = anchor_global - face_base
        face_base += n_faces

        if not target.edges:
            results.append((list(mesh.uv), list(mesh.uv_faces)))
            continue

        shell_ids = _shell_ids(target)
        anchor_isl = (shell_ids[mesh.uv_faces[anchor_local][0]]
                      if anchor_local is not None and mesh.uv_faces[anchor_local] else None)

        # Group selected poly-edges by uncut 3D edge (v_min, v_max).
        sel_by_key = {}
        sel_keys = []
        for f, k in target.edges:
            fv = mesh.faces[f]
            fuv = mesh.uv_faces[f]
            m = len(fv)
            v0, v1 = fv[k], fv[(k + 1) % m]
            u0, u1 = fuv[k], fuv[(k + 1) % m]
            key = (v0, v1) if v0 < v1 else (v1, v0)
            entry = (f, shell_ids[fuv[0]], v0, v1, u0, u1)
            lst = sel_by_key.get(key)
            if lst is None:
                sel_by_key[key] = [entry]
                sel_keys.append(key)
            else:
                lst.append(entry)

        # For single-sided UV selections, locate the opposite face sharing that 3D edge.
        need_opp = {key for key in sel_keys if len(sel_by_key[key]) == 1}
        opp_by_key = {}
        if need_opp:
            for f, (fv, fuv) in enumerate(zip(mesh.faces, mesh.uv_faces)):
                if not fuv:
                    continue
                m = len(fv)
                for k in range(m):
                    v0, v1 = fv[k], fv[(k + 1) % m]
                    key = (v0, v1) if v0 < v1 else (v1, v0)
                    if key in need_opp and f != sel_by_key[key][0][0]:
                        opp_by_key[key] = (f, shell_ids[fuv[0]], v0, v1, fuv[k], fuv[(k + 1) % m])

        # Build cross-island seam graph and collect all UV pairs to merge.
        adj = {}
        pair_corresp = {}  # (anchor_isl, moving_isl) -> dict[moving_uv] = anchor_uv
        explicit_anchor = set()
        involved = set()
        weld_pairs = []  # (uv_keep_or_a, uv_other, is_cross)

        def _add_pair(e_a, e_b, is_explicit_a=False):
            _, isl_a, av0, av1, au0, au1 = e_a
            _, isl_b, bv0, bv1, bu0, bu1 = e_b
            matched = ((au0, bu0), (au1, bu1)) if av0 == bv0 else ((au0, bu1), (au1, bu0))
            if isl_a == isl_b:
                for ua, ub in matched:
                    if ua != ub:
                        weld_pairs.append((ua, ub, False))
                return
            involved.add(isl_a)
            involved.add(isl_b)
            if is_explicit_a:
                explicit_anchor.add(isl_a)
            adj.setdefault(isl_a, set()).add(isl_b)
            adj.setdefault(isl_b, set()).add(isl_a)
            ab = pair_corresp.setdefault((isl_a, isl_b), {})
            ba = pair_corresp.setdefault((isl_b, isl_a), {})
            for ua, ub in matched:
                ab[ub] = ua
                ba[ua] = ub
                weld_pairs.append((ua, ub, True))

        for key in sel_keys:
            lst = sel_by_key[key]
            if len(lst) >= 2:
                _add_pair(lst[0], lst[1], False)
            elif key in opp_by_key:
                _add_pair(lst[0], opp_by_key[key], True)

        coords = list(mesh.uv)
        if involved:
            areas = _shell_uv_areas(mesh, shell_ids)
            shell_uvs = {}
            for uid, sid in enumerate(shell_ids):
                if sid in involved:
                    shell_uvs.setdefault(sid, []).append(uid)

            def _priority(sid):
                p = 2 if sid == anchor_isl else (1 if sid in explicit_anchor else 0)
                return (-p, -round(areas.get(sid, 0.0), 12), sid)

            nodes = sorted(involved, key=_priority)
            visited = set()
            fixed_uvs = set()
            for root in nodes:
                if root in visited:
                    continue
                visited.add(root)
                fixed_uvs.update(shell_uvs.get(root, ()))
                queue = [root]
                head = 0
                while head < len(queue):
                    cur = queue[head]
                    head += 1
                    nbrs = sorted((nb for nb in adj.get(cur, ()) if nb not in visited), key=_priority)
                    for nb in nbrs:
                        visited.add(nb)
                        corresp = pair_corresp.get((cur, nb))
                        if corresp:
                            pts_p = [coords[um] for um in corresp]
                            pts_q = [coords[ua] for ua in corresp.values()]
                            m_pts = len(pts_p)
                            px = sum(p[0] for p in pts_p) / m_pts
                            py = sum(p[1] for p in pts_p) / m_pts
                            qx = sum(q[0] for q in pts_q) / m_pts
                            qy = sum(q[1] for q in pts_q) / m_pts
                            denom = sum((p[0] - px) ** 2 + (p[1] - py) ** 2 for p in pts_p)
                            if denom > 1e-18:
                                c_val = sum((p[0] - px) * (q[0] - qx) + (p[1] - py) * (q[1] - qy)
                                            for p, q in zip(pts_p, pts_q))
                                s_val = sum((p[0] - px) * (q[1] - qy) - (p[1] - py) * (q[0] - qx)
                                            for p, q in zip(pts_p, pts_q))
                                a_m, b_m = c_val / denom, s_val / denom
                                for uid in shell_uvs.get(nb, ()):
                                    u, v = coords[uid]
                                    du, dv = u - px, v - py
                                    coords[uid] = (qx + a_m * du - b_m * dv, qy + b_m * du + a_m * dv)
                            else:
                                tx, ty = qx - px, qy - py
                                for uid in shell_uvs.get(nb, ()):
                                    u, v = coords[uid]
                                    coords[uid] = (u + tx, v + ty)
                        queue.append(nb)
        else:
            fixed_uvs = set()

        if not weld_pairs:
            results.append((coords, list(mesh.uv_faces)))
            continue

        # Merge welded UV IDs via Union-Find, keeping anchor shell UVs stationary.
        parent = list(range(len(coords)))

        def _find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for ua, ub, _ in weld_pairs:
            ra, rb = _find(ua), _find(ub)
            if ra != rb:
                if rb in fixed_uvs and ra not in fixed_uvs:
                    ra, rb = rb, ra
                parent[rb] = ra

        groups = {}
        for uid in range(len(coords)):
            r = _find(uid)
            groups.setdefault(r, []).append(uid)

        # Compute merged coordinates (anchor UVs stay exact; non-anchor groups average).
        merged_coord = {}
        for root, members in groups.items():
            if len(members) == 1:
                merged_coord[root] = coords[root]
            else:
                anchored = [u for u in members if u in fixed_uvs]
                src = anchored if anchored else members
                n_s = len(src)
                merged_coord[root] = (sum(coords[u][0] for u in src) / n_s,
                                      sum(coords[u][1] for u in src) / n_s)

        # Compact UV table and rebuild uv_faces cleanly.
        remap = {}
        new_uv = []
        new_faces = []
        for row in mesh.uv_faces:
            out_row = []
            for u in row:
                r = _find(u)
                idx = remap.get(r)
                if idx is None:
                    idx = len(new_uv)
                    remap[r] = idx
                    new_uv.append(merged_coord[r])
                out_row.append(idx)
            new_faces.append(tuple(out_row))
        results.append((new_uv, new_faces))
    return results


def stack_shells(targets, align_groups):
    """Center-align member UV shells onto each group's reference shell BBox center."""
    results = [(list(t.mesh.uv), t.mesh.uv_faces) for t in targets]
    shell_uvs_by_target = []
    for n, t in enumerate(targets):
        sids = _shell_ids(t)
        by_sid = {}
        for uid, sid in enumerate(sids):
            by_sid.setdefault(sid, []).append(uid)
        shell_uvs_by_target.append(by_sid)

    for ref_key, members in align_groups:
        ref_n, ref_sid = ref_key
        ref_ids = shell_uvs_by_target[ref_n].get(ref_sid)
        if not ref_ids:
            continue
        ru0, ru1 = _bounds(targets, [(ref_n, ref_ids)], 0)
        rv0, rv1 = _bounds(targets, [(ref_n, ref_ids)], 1)
        rc_u, rc_v = (ru0 + ru1) * 0.5, (rv0 + rv1) * 0.5
        for n, sid in members:
            if (n, sid) == ref_key:
                continue
            ids = shell_uvs_by_target[n].get(sid)
            if not ids:
                continue
            u0, u1 = _bounds(targets, [(n, ids)], 0)
            v0, v1 = _bounds(targets, [(n, ids)], 1)
            du = rc_u - (u0 + u1) * 0.5
            dv = rc_v - (v0 + v1) * 0.5
            if abs(du) <= 1e-12 and abs(dv) <= 1e-12:
                continue
            coords = results[n][0]
            for i in ids:
                u, v = coords[i]
                _store(coords, i, u + du, v + dv)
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
    if mode == "weld":
        welded = _apply_weld(targets, request)
        if welded is not None:
            return "uv", welded
        return None
    coords = result(targets, request)
    if coords is not None:
        return "uv", coords
    return None
