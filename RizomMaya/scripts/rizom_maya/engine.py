"""Run a 2022.1-compatible RizomUV job and read its OBJ face-corner UVs."""

import ctypes
import math
import os
from pathlib import Path
import subprocess
import tempfile


def is_rizom_executable(path):
    """Accept rizomuv.exe as well as versioned variants like RizomUV_VS.exe / RizomUV_RS.exe."""
    if not path:
        return False
    p = Path(path)
    return p.is_file() and p.suffix.lower() == ".exe" and "rizomuv" in p.stem.lower()


def _is_ascii(text):
    try:
        text.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _short_path(path_str):
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path_str), buf, len(buf))
        if 0 < n < len(buf):
            return buf.value
    except (AttributeError, OSError):
        pass
    return str(path_str)


def ascii_temp_dir(prefix):
    """Create a TemporaryDirectory at an ASCII-only path so RizomUV's ANSI Lua io.open always works."""
    base = tempfile.gettempdir()
    if _is_ascii(base):
        return tempfile.TemporaryDirectory(prefix=prefix)
    short = _short_path(base)
    if _is_ascii(short) and Path(short).is_dir():
        return tempfile.TemporaryDirectory(prefix=prefix, dir=short)
    for env_key, fallback in (("PUBLIC", r"C:\Users\Public"), ("ProgramData", r"C:\ProgramData")):
        root = Path(os.environ.get(env_key) or fallback) / "MayaRizomTemp"
        if _is_ascii(str(root)):
            try:
                root.mkdir(parents=True, exist_ok=True)
                return tempfile.TemporaryDirectory(prefix=prefix, dir=str(root))
            except OSError:
                continue
    return tempfile.TemporaryDirectory(prefix=prefix)


def _exe_in_dir(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return None
    for name in ("rizomuv.exe", "RizomUV_VS.exe", "RizomUV_RS.exe"):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    for candidate in sorted(folder.glob("*rizomuv*.exe")):
        if candidate.is_file():
            return candidate
    return None


def default_executable():
    import winreg

    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    candidates = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, base, 0, winreg.KEY_READ | view) as root:
                    for index in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                                name = winreg.QueryValueEx(key, "DisplayName")[0]
                                if "rizomuv" not in name.lower():
                                    continue
                                found = None
                                try:
                                    loc = winreg.QueryValueEx(key, "InstallLocation")[0]
                                    if loc:
                                        found = _exe_in_dir(loc)
                                except OSError:
                                    pass
                                if found is None:
                                    try:
                                        icon = str(winreg.QueryValueEx(key, "DisplayIcon")[0]).split(",", 1)[0].strip().strip('"')
                                        if is_rizom_executable(icon):
                                            found = Path(icon)
                                    except OSError:
                                        pass
                                if found is not None:
                                    candidates.append((name, str(found)))
                        except OSError:
                            continue
            except OSError:
                continue
    if not candidates:
        for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(env_key)
            if not root:
                continue
            lab = Path(root) / "Rizom Lab"
            if lab.is_dir():
                for child in sorted(lab.iterdir()):
                    found = _exe_in_dir(child)
                    if found is not None:
                        candidates.append((child.name, str(found)))
    return max(candidates)[1] if candidates else ""


def write_obj(path, meshes, use_uv):
    vertex_base = uv_base = 1
    chunks = []
    append = chunks.append
    for index, m in enumerate(meshes):
        group = "rzMesh%06d" % index
        append("o %s\ng %s" % (group, group))
        chunks.extend("v %.10g %.10g %.10g" % p for p in m.points)
        if use_uv:
            chunks.extend("vt %.10g %.10g" % uv for uv in m.uv)
            for face, uv_face in zip(m.faces, m.uv_faces):
                append("f " + " ".join("%d/%d" % (vi + vertex_base, ui + uv_base)
                                       for vi, ui in zip(face, uv_face)))
            uv_base += len(m.uv)
        else:
            for face in m.faces:
                append("f " + " ".join(str(vi + vertex_base) for vi in face))
        vertex_base += len(m.points)
    with path.open("w", encoding="ascii", newline="\n") as out:
        out.write("\n".join(chunks))
        out.write("\n")


def topology_digests(meshes):
    """Compact Adler-32-like digests of polygon sizes and uncut vertex IDs matching commands.lua."""
    s1_sz, s2_sz, n_sz = 1, 0, 0
    s1_xy, s2_xy, n_xy = 1, 0, 0
    vb = 0
    for m in meshes:
        for row in m.faces:
            n = len(row)
            s1_sz = (s1_sz + n) % 65521
            s2_sz = (s2_sz + s1_sz) % 65521
            n_sz += 1
            for v in row:
                s1_xy = (s1_xy + v + vb) % 65521
                s2_xy = (s2_xy + s1_xy) % 65521
                n_xy += 1
        vb += len(m.points)
    return [n_sz, s1_sz, s2_sz], [n_xy, s1_xy, s2_xy]


def read_uv_result(path, meshes, uv_maps=None):
    """Read compact UV1 data written by commands.lua; returns (results, new_uv_maps)."""
    raw = path.read_text(encoding="ascii")
    lines = raw.splitlines()
    if len(lines) < 2 or not lines[0].startswith("UV1 "):
        raise ValueError("RizomUV 输出了无效的 UV 数据格式。")
    parts = lines[0].split()
    n_uv, n_polys, has_topo = int(parts[1]), int(parts[2]), int(parts[3])
    expected_polys = sum(len(m.faces) for m in meshes)
    if n_polys != expected_polys:
        raise ValueError("RizomUV 输出面数量与 Maya 不符，已停止写回。")
    coords_flat = [float(x) for x in lines[1].split()]
    if len(coords_flat) != n_uv * 2:
        raise ValueError("RizomUV 输出的 UV 坐标数量不完整。")
    all_uvs = list(zip(coords_flat[0::2], coords_flat[1::2]))
    if not has_topo:
        if uv_maps is None or len(uv_maps) != len(meshes):
            raise ValueError("缺少缓存的 UV 索引映射。")
        results = []
        for mesh, umap in zip(meshes, uv_maps):
            local_uv = [all_uvs[rid] for rid in umap]
            results.append((local_uv, mesh.uv_faces))
        return results, uv_maps
    if len(lines) < 4:
        raise ValueError("RizomUV 输出缺少拓扑索引数据。")
    psizes = [int(x) for x in lines[2].split()]
    puvs = [int(x) for x in lines[3].split()]
    if len(psizes) != expected_polys:
        raise ValueError("RizomUV 输出面角数量与 Maya 不符，已停止写回。")
    results = []
    corner_rids = []
    poly_off = 0
    corner_off = 0
    for mesh in meshes:
        uv_map = {}
        local_uv = []
        local_faces = []
        mesh_rids = []
        for face in mesh.faces:
            size = psizes[poly_off]
            poly_off += 1
            if size != len(face):
                raise ValueError("输出面与 Maya 拓扑不符，已停止写回。")
            local_indices = []
            slice_rids = puvs[corner_off:corner_off + size]
            for rid in slice_rids:
                if not 0 <= rid < n_uv:
                    raise ValueError("RizomUV 输出中存在无效 UV 索引。")
                lid = uv_map.get(rid)
                if lid is None:
                    lid = len(local_uv)
                    uv_map[rid] = lid
                    local_uv.append(all_uvs[rid])
                local_indices.append(lid)
            corner_off += size
            local_faces.append(tuple(local_indices))
            mesh_rids.append(slice_rids)
        results.append((local_uv, local_faces))
        corner_rids.append(mesh_rids)
    if corner_off != len(puvs):
        raise ValueError("RizomUV 输出面角总数不一致，已停止写回。")
    return results, ("corners", corner_rids, n_uv)


def _index(token, length):
    n = int(token)
    idx = n - 1 if n > 0 else length + n
    if n == 0 or not 0 <= idx < length:
        raise ValueError("RizomUV 输出中存在无效索引。")
    return idx


def _face_key(vertices):
    # Match cyclic rotations and reversed winding, never a different n-gon edge loop.
    at = vertices.index(min(vertices))
    ring = tuple(vertices[at:]) + tuple(vertices[:at])
    return min(ring, (ring[0],) + ring[:0:-1])


def read_result(path, meshes):
    points, texcoords, face_list = [], [], []
    with path.open(encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            if line.startswith("v "):
                parts = line.split()
                points.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif line.startswith("vt "):
                uv = tuple(float(x) for x in line.split()[1:4])
                if len(uv) < 2 or not all(math.isfinite(x) for x in uv):
                    raise ValueError("RizomUV 输出了无效 UV。")
                texcoords.append(uv)
            elif line.startswith("f "):
                verts, uvs = [], []
                n_pts, n_uv = len(points), len(texcoords)
                for word in line.split()[1:]:
                    fields = word.split("/")
                    if len(fields) < 2 or not fields[1]:
                        raise ValueError("RizomUV 输出中有尚未展开的面。")
                    verts.append(_index(fields[0], n_pts))
                    uvs.append(_index(fields[1], n_uv))
                if len(verts) < 3 or len(set(verts)) != len(verts):
                    raise ValueError("模型有重合拓扑或面内重复顶点，无法可靠匹配面角。")
                face_list.append((verts, uvs))
    total_pts = sum(len(m.points) for m in meshes)
    total_faces = sum(len(m.faces) for m in meshes)
    if len(points) != total_pts:
        raise ValueError("RizomUV 更改了顶点数量，已停止写回。")
    if len(face_list) != total_faces:
        raise ValueError("输出面与 Maya 拓扑不符，已停止写回。")
    # Fast path: check sequential order first before building canonical face-key dicts.
    ordered = True
    offset = f_idx = 0
    for mesh in meshes:
        for orig, returned in zip(mesh.points, points[offset:offset + len(mesh.points)]):
            if not (math.isclose(orig[0], returned[0], rel_tol=2e-6, abs_tol=2e-6) and
                    math.isclose(orig[1], returned[1], rel_tol=2e-6, abs_tol=2e-6) and
                    math.isclose(orig[2], returned[2], rel_tol=2e-6, abs_tol=2e-6)):
                raise ValueError("输出顶点位置或顺序已改变，已停止写回。")
        if ordered:
            for face in mesh.faces:
                verts, _ = face_list[f_idx]
                f_idx += 1
                if len(verts) != len(face) or any(v != o + offset for v, o in zip(verts, face)):
                    ordered = False
                    break
        offset += len(mesh.points)
    result = []
    if ordered:
        f_idx = 0
        for mesh in meshes:
            uv_map, local_uv, local_faces = {}, [], []
            for _ in mesh.faces:
                _, uvs = face_list[f_idx]
                f_idx += 1
                local_indices = []
                for uv_id in uvs:
                    lid = uv_map.get(uv_id)
                    if lid is None:
                        lid = len(local_uv)
                        uv_map[uv_id] = lid
                        uv = texcoords[uv_id]
                        if len(uv) == 3 and abs(uv[2]) > 1e-7:
                            raise ValueError("RizomUV 返回了未展平的面角。请补充切缝后再展开。")
                        local_uv.append(uv[:2])
                    local_indices.append(lid)
                local_faces.append(tuple(local_indices))
            result.append((local_uv, local_faces))
        return result
    faces = {}
    for verts, uvs in face_list:
        key = _face_key(verts)
        if key in faces:
            raise ValueError("模型有重复面，无法可靠匹配面角。")
        faces[key] = dict(zip(verts, uvs))
    offset = 0
    for mesh in meshes:
        uv_map, local_uv, local_faces = {}, [], []
        for face in mesh.faces:
            original = [idx + offset for idx in face]
            by_vertex = faces.pop(_face_key(original), None)
            if by_vertex is None:
                raise ValueError("输出面与 Maya 拓扑不符，已停止写回。")
            local_indices = []
            for vert in original:
                uv_id = by_vertex[vert]
                if uv_id not in uv_map:
                    uv_map[uv_id] = len(local_uv)
                    uv = texcoords[uv_id]
                    if len(uv) == 3 and abs(uv[2]) > 1e-7:
                        raise ValueError("RizomUV 返回了未展平的面角。请补充切缝后再展开。")
                    local_uv.append(uv[:2])
                local_indices.append(uv_map[uv_id])
            local_faces.append(tuple(local_indices))
        result.append((local_uv, local_faces))
        offset += len(mesh.points)
    if faces:
        raise ValueError("RizomUV 输出了额外的面，已停止写回。")
    return result


def lua_string(text):
    # Lua source is UTF-8. Paths use forward slashes on Windows.
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"'


def build_script(directory, mode, selected_edges, angle, iterations, pack_after, resolution, padding,
                 columns=1, rows=1):
    geometry_only = mode in ("sharp", "mosaic")
    path = lambda name: lua_string((directory / name).as_posix())
    def command(name, arguments):
        return 'step("%s", Zom%s, %s)' % (name, name, arguments)
    commands = [command("Load", '{File={Path=%s,%s=true}}' %
                        (path("input.obj"), "XYZ" if geometry_only else "XYZUVW"))]
    if mode in ("sharp", "mosaic", "cut", "weld", "horizontal", "vertical"):
        if mode == "sharp":
            pick = "Auto={SharpEdges={AngleMin=%.9g}}" % angle
        elif mode == "mosaic":
            pick = ("Auto={QuasiDevelopable={Developability=0.6,IslandPolyNBMin=1},"
                    "HandleCutter=true,PipesCutter=true,StretchLimiter={},Quality=0.6}")
        else:
            if not selected_edges:
                raise ValueError("请先在 Maya 中选择模型边。")
            pick = "List=true,EdgesAsPolyEdgeIDs=true,IDs={%s}" % ",".join(str(i) for i in selected_edges)
        commands.append(command("Select", '{PrimType="Edge",WorkingSet="Visible",ResetBefore=true,Select=true,%s}' % pick))
        if mode in ("horizontal", "vertical"):
            direction = "Horizontalize" if mode == "horizontal" else "Verticalize"
            commands.append(command("Deform", '{PrimType="Edge",WorkingSet="Visible",UseSelectionMask=true,Geometrical="%s"}' % direction))
        else:
            commands.append(command("Weld" if mode == "weld" else "Cut", '{PrimType="Edge",WorkingSet="Visible"}'))
    if mode in ("sharp", "mosaic", "unfold", "cut", "weld", "optimize"):
        action = "Optimize" if mode == "optimize" else "Unfold"
        commands.append(command(action, '{PrimType="Island",WorkingSet="Visible",Iterations=%d}' % iterations))
    if mode == "pack" or (mode in ("sharp", "mosaic") and pack_after):
        gap = padding / resolution
        commands.append(command("IslandGroups", '{Mode="SetMultiTileLayout",GroupPath="RootGroup",'
                                'TileColumns=%d,TileRows=%d}' % (columns,rows)))
        commands.append(command("IslandGroups", '{Mode="DistributeInTilesEvenly",GroupPath="RootGroup",WorkingSet="Visible"}'))
        commands.append(command("Pack",
            '{RootGroup="RootGroup",WorkingSet="Visible",Translate=true,'
            'LayoutScalingMode=2,MapResolution=%d,PaddingSize=%.12g,MarginSize=%.12g}' % (resolution, gap, gap)))
    if mode == "macro":
        commands.append("assert(loadfile(%s))()" % path("macro.lua"))
    if mode not in ("sharp", "mosaic", "cut", "weld", "horizontal", "vertical", "unfold", "optimize", "pack", "macro"):
        raise ValueError("未知的 RizomUV 操作。")
    commands.append(command("Save", '{File={Path=%s,UVWProps=false}}' % path("result.obj")))
    return """local function step(name, fn, args)
    local result = fn(args)
    if type(result) == "table" then
        if result.Error then error(name .. ": " .. tostring(result.Error.Msg or result.Error.Code)) end
        if result.BijectionFailedIslandIDs and #result.BijectionFailedIslandIDs > 0 then
            error(name .. ": unfold failed for " .. #result.BijectionFailedIslandIDs .. " island(s)")
        end
    end
end
local ok, message = pcall(function()
%s
end)
local f = assert(io.open(%s, "wb"))
f:write(ok and "OK" or ("ERROR " .. tostring(message)))
f:close()
os.rename(%s, %s)
ZomQuit()
""" % ("\n".join("    " + line for line in commands), path("status.tmp"), path("status.tmp"), path("status.txt"))


class Job:
    def __init__(self, executable, meshes, mode, selected_edges=(), angle=55, iterations=2,
                 pack_after=True, resolution=2048, padding=4, macro=None, columns=1, rows=1):
        if not is_rizom_executable(executable):
            raise ValueError("请选择已安装的 RizomUV 可执行文件（如 rizomuv.exe）。")
        executable = Path(executable)
        if not (0 <= angle <= 180 and 0 <= iterations <= 1000 and 0 <= padding < resolution / 2
                and 1 <= columns <= 10 and 1 <= rows <= 100):
            raise ValueError("请检查角度、迭代次数和像素间距。")
        use_uv = mode not in ("sharp", "mosaic")
        if use_uv and any(len(f) != len(u) for m in meshes for f, u in zip(m.faces, m.uv_faces)):
            raise ValueError("当前 UV 集含未映射的面。请先用锐边或马赛克自动展开。")
        self._temp = ascii_temp_dir("MayaRizom_")
        self.directory = Path(self._temp.name).resolve()
        self.process = None
        try:
            write_obj(self.directory / "input.obj", meshes, use_uv)
            if mode == "macro":
                source = Path(macro)
                if not source.is_file() or source.suffix.lower() != ".lua":
                    raise ValueError("请选择自己的 RizomUV Lua 宏。")
                (self.directory / "macro.lua").write_text(source.read_text(encoding="utf-8-sig"), encoding="utf-8")
            script = self.directory / "run.lua"
            script.write_text(build_script(self.directory, mode, selected_edges, angle, iterations,
                                           pack_after, resolution, padding, columns, rows), encoding="utf-8")
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            # 2022.1 requires its UI event loop; SW_HIDE prevents the startup script from running.
            startup.wShowWindow = 7  # SW_SHOWMINNOACTIVE
            cli = '"%s" -cfi "%s"' % (executable, script.as_posix())
            self.process = subprocess.Popen(cli, executable=str(executable), shell=False, cwd=str(self.directory),
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, startupinfo=startup)
        except BaseException:
            self.close()
            raise

    def ready(self):
        if (self.directory / "status.txt").is_file():
            return True
        if self.process.poll() is not None:
            raise RuntimeError("RizomUV 已退出，未返回结果。请检查版本、授权及可执行文件。")
        return False

    def result(self, meshes):
        status = (self.directory / "status.txt").read_text(encoding="utf-8", errors="replace").strip()
        if status != "OK":
            raise RuntimeError(status)
        output = self.directory / "result.obj"
        if not output.is_file():
            raise RuntimeError("RizomUV 未写出 result.obj，请检查其保存后缀设置。")
        return read_result(output, meshes)

    def close(self):
        if self.process is not None and self.process.poll() is None:
            try:
                if (self.directory / "status.txt").is_file():
                    self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            if self.process.poll() is None:
                self.process.terminate()
                self.process.wait(timeout=5)
        self._temp.cleanup()
