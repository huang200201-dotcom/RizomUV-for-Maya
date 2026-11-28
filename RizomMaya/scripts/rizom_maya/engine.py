"""Run a 2022.1-compatible RizomUV job and read its OBJ face-corner UVs."""

import math
from pathlib import Path
import subprocess
import tempfile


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
                                if "rizomuv" in name.lower():
                                    path = Path(winreg.QueryValueEx(key, "InstallLocation")[0]) / "rizomuv.exe"
                                    if path.is_file():
                                        candidates.append((name, str(path)))
                        except OSError:
                            continue
            except OSError:
                continue
    return max(candidates)[1] if candidates else ""


def write_obj(path, meshes, use_uv):
    vertex_base = uv_base = 1
    with path.open("w", encoding="ascii", newline="\n") as out:
        for index, m in enumerate(meshes):
            group = "rzMesh%06d" % index
            out.write("o %s\ng %s\n" % (group, group))
            for x, y, z in m.points:
                out.write("v %.17g %.17g %.17g\n" % (x, y, z))
            if use_uv:
                for u, v in m.uv:
                    out.write("vt %.17g %.17g\n" % (u, v))
            for n, face in enumerate(m.faces):
                if use_uv:
                    uv_face = m.uv_faces[n]
                    tokens = ["%d/%d" % (vi + vertex_base, ui + uv_base) for vi, ui in zip(face, uv_face)]
                else:
                    tokens = [str(vi + vertex_base) for vi in face]
                out.write("f " + " ".join(tokens) + "\n")
            vertex_base += len(m.points)
            if use_uv:
                uv_base += len(m.uv)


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
    points, texcoords, faces = [], [], {}
    with path.open(encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            if line.startswith("v "):
                points.append(tuple(float(x) for x in line.split()[1:4]))
            elif line.startswith("vt "):
                uv = tuple(float(x) for x in line.split()[1:4])
                if len(uv) < 2 or not all(math.isfinite(x) for x in uv):
                    raise ValueError("RizomUV 输出了无效 UV。")
                texcoords.append(uv)
            elif line.startswith("f "):
                verts, uvs = [], []
                for word in line.split()[1:]:
                    fields = word.split("/")
                    if len(fields) < 2 or not fields[1]:
                        raise ValueError("RizomUV 输出中有尚未展开的面。")
                    verts.append(_index(fields[0], len(points)))
                    uvs.append(_index(fields[1], len(texcoords)))
                if len(verts) < 3 or len(set(verts)) != len(verts):
                    raise ValueError("模型有重合拓扑或面内重复顶点，无法可靠匹配面角。")
                key = _face_key(verts)
                if key in faces:
                    raise ValueError("模型有重复面，无法可靠匹配面角。")
                faces[key] = dict(zip(verts, uvs))
    if len(points) != sum(len(m.points) for m in meshes):
        raise ValueError("RizomUV 更改了顶点数量，已停止写回。")
    offset = 0
    result = []
    for mesh in meshes:
        for orig, returned in zip(mesh.points, points[offset:offset + len(mesh.points)]):
            if len(returned) != 3 or not all(math.isclose(x, y, rel_tol=2e-6, abs_tol=2e-6)
                                              for x, y in zip(orig, returned)):
                raise ValueError("输出顶点位置或顺序已改变，已停止写回。")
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
        executable = Path(executable)
        if not executable.is_file() or executable.name.lower() != "rizomuv.exe":
            raise ValueError("请选择已安装的 rizomuv.exe。")
        if not (0 <= angle <= 180 and 0 <= iterations <= 1000 and 0 <= padding < resolution / 2
                and 1 <= columns <= 10 and 1 <= rows <= 100):
            raise ValueError("请检查角度、迭代次数和像素间距。")
        use_uv = mode not in ("sharp", "mosaic")
        if use_uv and any(len(f) != len(u) for m in meshes for f, u in zip(m.faces, m.uv_faces)):
            raise ValueError("当前 UV 集含未映射的面。请先用锐边或 Mosaic 自动展开。")
        self._temp = tempfile.TemporaryDirectory(prefix="MayaRizom_")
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
