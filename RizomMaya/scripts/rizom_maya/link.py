"""One owned RizomUV process with stateful mesh caching and named-pipe IPC."""

from array import array
from dataclasses import dataclass
from hashlib import blake2b
import os
from pathlib import Path
import subprocess
import tempfile
import time

from . import engine
from .background_window import BackgroundWindow
from .native_pipe import ReplyPipe, WakePipe


def lua(value):
    if isinstance(value, str):
        return engine.lua_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return "{" + ",".join("[" + lua(k) + "]=" + lua(v) for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "{" + ",".join(lua(v) for v in value) + "}"
    if isinstance(value, (int, float)):
        return repr(value)
    raise TypeError(type(value).__name__)


def _mesh_geom_key(meshes):
    items = []
    for m in meshes:
        h_pts = blake2b(digest_size=16)
        pts_flat = array("d")
        for x, y, z in m.points:
            pts_flat.append(x)
            pts_flat.append(y)
            pts_flat.append(z)
        h_pts.update(pts_flat.tobytes())
        h_faces = blake2b(digest_size=16)
        f_flat = array("i")
        for row in m.faces:
            f_flat.append(len(row))
            f_flat.extend(row)
        h_faces.update(f_flat.tobytes())
        items.append((m.dag.fullPathName(), len(m.points), len(m.faces), h_pts.digest(), h_faces.digest()))
    return tuple(items)


def _uv_topo_key(meshes):
    items = []
    for m in meshes:
        h = blake2b(digest_size=16)
        flat = array("i")
        for row in m.uv_faces:
            flat.append(len(row))
            flat.extend(row)
        h.update(flat.tobytes())
        items.append((len(m.uv), h.digest()))
    return tuple(items)


def _uv_coords_digest(uv_list):
    h = blake2b(digest_size=16)
    flat = array("f")
    for u, v in uv_list:
        flat.append(u)
        flat.append(v)
    h.update(flat.tobytes())
    return h.digest()


def _uv_coords_key(meshes):
    return tuple(_uv_coords_digest(m.uv) for m in meshes)


def _marks_key(request):
    pins = tuple(request.get("pins") or ())
    cons = tuple(sorted((k, tuple(v)) for k, v in (request.get("constraints") or {}).items()))
    return pins, cons


def _groups_key(request):
    g = tuple(sorted((k, tuple(v)) for k, v in (request.get("groups") or {}).items()))
    m = tuple(sorted((request.get("group_modes") or {}).items()))
    l = tuple(request.get("locks") or ())
    return g, m, l


@dataclass
class _SessionState:
    geom_key: tuple
    uv_topo_key: tuple
    uv_coords_key: tuple
    marks_key: tuple
    groups_key: tuple
    uv_maps: list
    total_rz_uvs: int


class Link:
    def __init__(self, executable, on_signal=None):
        exe = Path(executable)
        if not engine.is_rizom_executable(exe):
            raise ValueError("请在设置中选择已安装的 RizomUV 可执行文件（如 rizomuv.exe）。")
        self.temp = engine.ascii_temp_dir("MayaRizomLink_")
        self.directory = Path(self.temp.name).resolve()
        self.watch = self.directory / "link.lua"
        self.native = self.directory / "commands.lua"
        self.arrange = self.directory / "arrange.lua"
        self.job = self.directory / "job.lua"
        self.fallback = self.directory / "use_cfi"
        self.pipe = None
        self.reply_pipe = None
        self.fast = False
        self.fast_reply = False
        self.serial = self.modified = 0
        self.process = self.pending = None
        self.started = time.monotonic()
        self._state = None
        self._active_job = None
        try:
            self.native.write_bytes(Path(__file__).with_name("commands.lua").read_bytes())
            self.arrange.write_bytes(Path(__file__).with_name("arrange.lua").read_bytes())
            try:
                self.pipe = WakePipe()
            except OSError:
                pass
            try:
                self.reply_pipe = ReplyPipe(on_signal=on_signal)
            except OSError:
                pass
            self._send('return "ready"', startup=True)
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE, including the initial frame.
            self.process = subprocess.Popen('"%s" -cfi "%s"' % (exe, self.watch.as_posix()),
                                            executable=str(exe), cwd=str(self.directory), shell=False,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, startupinfo=si)
            self.window = BackgroundWindow(self.process.pid)
        except BaseException:
            self.close()
            raise

    def set_signal_callback(self, callback):
        if self.reply_pipe is not None:
            self.reply_pipe.set_callback(callback)

    def invalidate_cache(self):
        self._state = None

    def _send(self, body, startup=False):
        if self.pending is not None:
            raise RuntimeError("请等待当前的 RizomUV 指令完成。")
        self.serial += 1
        status = self.directory / ("%07d.txt" % self.serial)
        part = status.with_suffix(".part")
        connect = startup and self.pipe is not None
        setup = ""
        if startup:
            preload = (
                '_maya_rizom_run = assert(loadfile(%s))()\n'
                '_maya_rizom_arrange = assert(loadfile(%s))()\n'
            ) % (lua(self.native.as_posix()), lua(self.arrange.as_posix()))
            setup += preload
        if connect:
            setup += ('local opened, wake = pcall(io.open, %s, "rb")\n'
                      'if not opened then wake = nil end\n') % lua(self.pipe.name)
            if self.reply_pipe is not None:
                setup += ('local ropen, rpipe = pcall(io.open, %s, "wb")\n'
                          'if ropen and rpipe then _maya_rizom_reply = rpipe; rpipe:setvbuf("no") end\n') % lua(self.reply_pipe.name)
            body = 'return (wake and (_maya_rizom_reply and "ready-duplex" or "ready-pipe") or "ready")'
        src = """if _maya_rizom_ticket == %s then return end
_maya_rizom_ticket = %s
%s
local ok, result = pcall(function()
%s
end)
local f = assert(io.open(%s, "wb"))
f:write(ok and "OK " or "ERROR ", tostring(result or ""))
f:close()
assert(os.rename(%s, %s))
if _maya_rizom_reply then pcall(function() _maya_rizom_reply:write("!"); _maya_rizom_reply:flush() end) end
""" % (self.serial, self.serial, setup, body, lua(part.as_posix()), lua(part.as_posix()), lua(status.as_posix()))
        if connect:
            # Only the wake-up byte crosses the pipe. Each job is still
            # published atomically and retains the original exactly-once ticket.
            src += """if wake then
    while wake:read(1) do
        local job = loadfile(%s)
        if job then pcall(job) end
    end
    wake:close()
    if _maya_rizom_reply then pcall(function() _maya_rizom_reply:close() end); _maya_rizom_reply = nil end
    local fallback = io.open(%s, "rb")
    if fallback then fallback:close() else ZomQuit() end
end
""" % (lua(self.job.as_posix()), lua(self.fallback.as_posix()))
        self._publish(src)
        self.pending = status
        self.read_blocked_since = None
        self.pending_source = src
        self.retries = 0
        self.last_publish = time.monotonic()

    def _publish(self, source, retry=False):
        if self.fast:
            try:
                if not retry:
                    tmp = self.job.with_suffix(".new")
                    tmp.write_text(source, encoding="utf-8")
                    os.replace(tmp, self.job)
                self.pipe.notify()
                return
            except OSError:
                # Return the live worker to its native -cfi event loop.
                self.fallback.touch()
                self._close_pipes()
        tmp = self.watch.with_suffix(".new")
        tmp.write_text(source, encoding="utf-8")
        self.modified = max(time.time_ns(), self.modified + 1000000000)
        os.utime(tmp, ns=(self.modified, self.modified))
        os.replace(tmp, self.watch)

    def poll(self):
        """None means busy. Return the result string exactly once on success."""
        alive = self.process is not None and self.process.poll() is None
        if alive:
            self.window.update()
        if self.pending and self.pending.is_file():
            path = self.pending
            try:
                value = path.read_text(encoding="utf-8", errors="replace")
            except PermissionError:
                # Windows can briefly deny access immediately after the rename.
                now = time.monotonic()
                if self.read_blocked_since is None:
                    self.read_blocked_since = now
                if alive and now - self.read_blocked_since < 2:
                    return None
                self.pending = None
                self._state = None
                self._active_job = None
                raise
            self.pending = None
            try:
                path.unlink()
            except (FileNotFoundError, PermissionError):
                pass  # Unique ticket, removed with the session directory at close.
            if not value.startswith("OK "):
                self._state = None
                self._active_job = None
                raise RuntimeError(value[6:] if value.startswith("ERROR ") else value)
            result = value[3:]
            if self.serial == 1 and self.pipe is not None:
                if result in ("ready-pipe", "ready-duplex"):
                    self.fast = True
                    self.fast_reply = (result == "ready-duplex")
                    if not self.fast_reply and self.reply_pipe is not None:
                        self.reply_pipe.close()
                        self.reply_pipe = None
                    return "ready"
                self._close_pipes()
            return result
        if not alive:
            self._state = None
            self._active_job = None
            raise RuntimeError("RizomUV 进程已退出。检查启动路径和授权后可重新连接。")
        if not self.fast and self.pending and self.retries < 2 and time.monotonic() - self.last_publish > 3 * (self.retries + 1):
            # -cfi file notification can be coalesced. Named pipe mode does not coalesce.
            self._publish(self.pending_source, retry=True)
            self.retries += 1
            self.last_publish = time.monotonic()
        return None

    def run(self, meshes, request, macro=None):
        if self.pending is not None:
            raise RuntimeError("RizomUV 正忙。")
        mode = request["mode"]
        xyz_only = request.get("seam_reset", False) or mode in ("sharp", "mosaic")
        obj = self.directory / "input.obj"
        use_obj_out = (mode == "macro")
        out = self.directory / ("result.obj" if use_obj_out else "result.uv")
        if out.exists():
            out.unlink()

        req = dict(request)
        req.pop("indexed", None)
        geom_key = _mesh_geom_key(meshes)
        uv_topo_key = None if xyz_only else _uv_topo_key(meshes)
        uv_coords_key = None if xyz_only else _uv_coords_key(meshes)
        m_key = _marks_key(request)
        g_key = _groups_key(request)

        st = self._state
        can_reuse = (
            st is not None
            and not xyz_only
            and mode != "macro"
            and st.geom_key == geom_key
            and st.uv_topo_key == uv_topo_key
            and st.marks_key == m_key
            and st.groups_key == g_key
        )
        exact_hit = can_reuse and st.uv_coords_key == uv_coords_key
        has_locked_frame = "locked_frame" in (request.get("group_modes") or {}).values()
        sync_uv = can_reuse and not exact_hit and not has_locked_frame and st.uv_maps is not None and st.total_rz_uvs > 0

        if exact_hit:
            req["reuse_mesh"] = True
            req["force_topo"] = False
        elif sync_uv:
            # Same 3D mesh, seam topology, marks & groups; only UV coordinates changed in Maya.
            coords = [0.0] * (st.total_rz_uvs * 3)
            for mesh, umap in zip(meshes, st.uv_maps):
                for (u, v), rid in zip(mesh.uv, umap):
                    base = rid * 3
                    coords[base] = u
                    coords[base + 1] = v
            sync_file = self.directory / "sync_uv.txt"
            sync_file.write_text(" ".join("%.10g" % c for c in coords), encoding="ascii")
            req["reuse_mesh"] = True
            req["sync_uv_path"] = sync_file.as_posix()
            req["force_topo"] = False
        else:
            self._state = None
            engine.write_obj(obj, meshes, not xyz_only)
            req["reuse_mesh"] = False
            req["force_topo"] = True
            if request.get("indexed", False):
                req["size_digest"], req["xyz_digest"] = engine.topology_digests(meshes)

        if macro:
            macro_path = self.directory / "macro.lua"
            macro_path.write_text(Path(macro).read_text(encoding="utf-8-sig"), encoding="utf-8")
            req["macro"] = macro_path.as_posix()

        config = self.directory / "request.lua"
        config.write_text("return " + lua(req), encoding="utf-8")
        self._active_job = (mode, use_obj_out, out, geom_key, m_key, g_key, xyz_only, request.get("full", False))
        self._send("return _maya_rizom_run(assert(loadfile(%s))(), %s, %s, _maya_rizom_arrange)" %
                   tuple(lua(p.as_posix()) for p in (config, obj, out)))

    def read_result(self, meshes):
        job = self._active_job
        self._active_job = None
        self._pending_commit = None
        if job is None:
            return engine.read_result(self.directory / "result.obj", meshes)
        mode, use_obj_out, out, geom_key, m_key, g_key, xyz_only, full = job
        if use_obj_out:
            self._state = None
            return engine.read_result(out, meshes)
        prev_maps = self._state.uv_maps if self._state is not None else None
        results, map_info = engine.read_uv_result(out, meshes, prev_maps)
        has_groups_or_locks = bool(g_key[0] or g_key[2])
        keep_cache = (
            mode not in ("macro", "sharp", "mosaic", "seam_unfold", "seam_pack")
            and not (mode in ("cut", "weld") and has_groups_or_locks)
        )
        if keep_cache:
            self._pending_commit = (geom_key, m_key, g_key, map_info)
        else:
            self._state = None
        return results

    def commit_result(self, final_results, meshes=None):
        """Record exact post-write UV mapping & digests so the next job skips ZomLoad."""
        pending = getattr(self, "_pending_commit", None)
        self._pending_commit = None
        if pending is None:
            return
        geom_key, m_key, g_key, map_info = pending
        if isinstance(map_info, tuple) and len(map_info) == 3 and map_info[0] == "corners":
            _, corner_rids, total_rz = map_info
            uv_maps = []
            for (final_uv, final_faces), mesh_rids in zip(final_results, corner_rids):
                umap = [-1] * len(final_uv)
                for f_maya, f_rz in zip(final_faces, mesh_rids):
                    for mid, rid in zip(f_maya, f_rz):
                        umap[mid] = rid
                if any(r < 0 for r in umap):
                    self._state = None
                    return
                uv_maps.append(umap)
        else:
            uv_maps = map_info
            total_rz = self._state.total_rz_uvs if self._state is not None else 0
        uv_topo = tuple(
            (len(uvs), blake2b(
                array("i", [x for row in faces for x in (len(row), *row)]).tobytes(),
                digest_size=16,
            ).digest())
            for uvs, faces in final_results
        )
        if meshes is not None:
            from maya.api import OpenMaya as om
            digests = []
            for mesh in meshes:
                u, v = om.MFnMesh(mesh.dag).getUVs(mesh.uv_set)
                digests.append(_uv_coords_digest(zip(u, v)))
            uv_coords = tuple(digests)
        else:
            uv_coords = tuple(_uv_coords_digest(uvs) for uvs, _ in final_results)
        self._state = _SessionState(geom_key, uv_topo, uv_coords, m_key, g_key, uv_maps, total_rz)

    def _close_pipes(self):
        self.fast = False
        self.fast_reply = False
        if self.pipe is not None:
            self.pipe.close()
            self.pipe = None
        if self.reply_pipe is not None:
            self.reply_pipe.close()
            self.reply_pipe = None

    def close(self):
        try:
            if self.process and self.process.poll() is None:
                if self.pending is None:
                    try:
                        self._publish("ZomQuit()")
                        self.process.wait(timeout=1.2)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if self.process.poll() is None:
                    self.process.terminate()
                    self.process.wait(timeout=4)
        finally:
            self._state = None
            self._active_job = None
            self._close_pipes()
            self.temp.cleanup()
