"""One owned RizomUV process. The native -cfi watcher accepts one command at a time."""

import os
from pathlib import Path
import subprocess
import tempfile
import time

from . import engine
from .background_window import BackgroundWindow
from .native_pipe import WakePipe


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


class Link:
    def __init__(self, executable):
        exe = Path(executable)
        if not exe.is_file() or exe.name.lower() != "rizomuv.exe":
            raise ValueError("请在设置中选择已安装的 rizomuv.exe。")
        self.temp = tempfile.TemporaryDirectory(prefix="MayaRizomLink_")
        self.directory = Path(self.temp.name).resolve()
        self.watch = self.directory / "link.lua"
        self.native = self.directory / "commands.lua"
        self.arrange = self.directory / "arrange.lua"
        self.job = self.directory / "job.lua"
        self.fallback = self.directory / "use_cfi"
        self.pipe = None
        self.fast = False
        self.serial = self.modified = 0
        self.process = self.pending = None
        self.started = time.monotonic()
        try:
            self.native.write_bytes(Path(__file__).with_name("commands.lua").read_bytes())
            self.arrange.write_bytes(Path(__file__).with_name("arrange.lua").read_bytes())
            try:
                self.pipe = WakePipe()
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

    def _send(self, body, startup=False):
        if self.pending is not None:
            raise RuntimeError("请等待当前的 RizomUV 指令完成。")
        self.serial += 1
        status = self.directory / ("%07d.txt" % self.serial)
        part = status.with_suffix(".part")
        connect = startup and self.pipe is not None
        setup = ""
        if connect:
            setup = ('local opened, wake = pcall(io.open, %s, "rb")\n'
                     'if not opened then wake = nil end') % lua(self.pipe.name)
            body = 'return wake and "ready-pipe" or "ready"'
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
                self._close_pipe()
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
                raise
            self.pending = None
            try:
                path.unlink(missing_ok=True)
            except PermissionError:
                pass  # Unique ticket, removed with the session directory at close.
            if not value.startswith("OK "):
                raise RuntimeError(value.removeprefix("ERROR "))
            result = value[3:]
            if self.serial == 1 and self.pipe is not None:
                if result == "ready-pipe":
                    self.fast = True
                    return "ready"
                self._close_pipe()
            return result
        if not alive:
            raise RuntimeError("RizomUV 进程已退出。检查启动路径和授权后可重新连接。")
        if self.pending and self.retries < 2 and time.monotonic()-self.last_publish > 3*(self.retries+1):
            # An editor notification can be coalesced. The native ticket makes delivery idempotent.
            self._publish(self.pending_source, retry=True)
            self.retries += 1
            self.last_publish = time.monotonic()
        return None

    def run(self, meshes, request, macro=None):
        if self.pending is not None:
            raise RuntimeError("RizomUV 正忙。")
        obj = self.directory / "input.obj"
        out = self.directory / "result.obj"
        if out.exists():
            out.unlink()
        xyz_only = request.get("seam_reset", False) or request["mode"] in ("sharp", "mosaic")
        engine.write_obj(obj, meshes, not xyz_only)
        if macro:
            macro_path = self.directory / "macro.lua"
            macro_path.write_text(Path(macro).read_text(encoding="utf-8-sig"), encoding="utf-8")
            request["macro"] = macro_path.as_posix()
        config = self.directory / "request.lua"
        config.write_text("return " + lua(request), encoding="utf-8")
        self._send("return assert(loadfile(%s))()(assert(loadfile(%s))(), %s, %s, assert(loadfile(%s))())" %
                   tuple(lua(p.as_posix()) for p in (self.native, config, obj, out, self.arrange)))

    def _close_pipe(self):
        self.fast = False
        if self.pipe is not None:
            self.pipe.close()
            self.pipe = None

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
            self._close_pipe()
            self.temp.cleanup()
