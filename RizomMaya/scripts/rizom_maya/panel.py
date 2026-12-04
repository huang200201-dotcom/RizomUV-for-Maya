"""Maya workspace control and the lifecycle of its owned RizomUV connection."""

import json
from pathlib import Path
import time

from maya import cmds, mel, OpenMayaUI
from maya.api import OpenMaya as om
try:
    from shiboken6 import isValid, wrapInstance
except ImportError:
    from shiboken2 import isValid, wrapInstance

from . import arrangement as ar, autoseams, direct_transform, engine, host, link, scope, uv_marks
from .palette import ACTIONS, DEFAULTS, Palette, C, W, button, hbox, number


WINDOW = "rizomMayaUVWorkspace"
PREF = "rizomMayaToolOptions"
EXE_PREF = "rizomMayaLocalExecutable"
_widget = None


def _prefs():
    values = DEFAULTS.copy()
    if cmds.optionVar(exists=PREF):
        try:
            saved = json.loads(cmds.optionVar(q=PREF))
            for key, base in DEFAULTS.items():
                if key in saved and isinstance(saved[key], type(base)):
                    values[key] = saved[key]
        except (ValueError, TypeError):
            pass
    if values["scope"] not in ("auto", "shell", "object"):
        values["scope"] = "auto"
    return values


def _refresh_style(widget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def _record_repeat(mode):
    """Register the last executed RizomUV action with Maya's native G (RepeatLast) queue."""
    if cmds.about(batch=True) or mode not in ACTIONS:
        return
    try:
        cmds.repeatLast(
            addCommand='python("from rizom_maya import panel; panel.repeat(\'%s\')")' % mode,
            addCommandLabel="RizomUV: " + ACTIONS[mode][0],
        )
    except RuntimeError:
        pass


class Panel(Palette):
    _worker_signaled = C.Signal()

    def __init__(self, parent):
        exe = cmds.optionVar(q=EXE_PREF) if cmds.optionVar(exists=EXE_PREF) else ""
        if not Path(exe).is_file():
            exe = engine.default_executable()
        super().__init__(_prefs(), parent, exe)
        self.executable = exe
        self.fixed_source = self.first_component = self.first_marker = None
        self._first_recorded_at = 0.0
        self.last_macro = None
        self.seam_preview = None
        self.session = None
        self.connecting = False
        self.active = None
        self.started = 0.0
        self.closed = False
        self.messages = []
        self.callbacks = []
        self._dirty_callbacks = []
        self._job_dirtied = False
        self.selection = {}
        self._worker_signaled.connect(self._on_worker_signal, C.Qt.QueuedConnection)
        self.clock = C.QTimer(self)
        self.clock.timeout.connect(self.poll)
        self.result_events = C.QFileSystemWatcher(self)
        self.result_events.directoryChanged.connect(self.result_changed)
        self.selection_timer = C.QTimer(self)
        self.selection_timer.setSingleShot(True)
        self.selection_timer.timeout.connect(self.refresh_selection)
        events = set(om.MEventMessage.getEventNames())
        for event in ("SelectionChanged", "Undo", "Redo", "polyUVSetChanged"):
            if event in events:
                callback = self.remember_selection if event == "SelectionChanged" else self.schedule_selection
                self.callbacks.append(om.MEventMessage.addEventCallback(event, callback))
        for event in (om.MSceneMessage.kBeforeNew, om.MSceneMessage.kBeforeOpen):
            self.callbacks.append(om.MSceneMessage.addCallback(event, self.scene_change))
        self.callbacks.append(om.MSceneMessage.addCallback(om.MSceneMessage.kMayaExiting, self.dispose))
        self.remember_selection()
        self.refresh_selection()
        self.update_state()

    def _on_worker_signal(self):
        if not self.closed and self.session is not None and (self.active or self.connecting):
            self.poll()

    def _watch_targets(self, targets):
        self._unwatch_targets()
        self._job_dirtied = False
        def _mark_dirty(*_):
            self._job_dirtied = True
        for t in targets:
            try:
                node = t.mesh.dag.node()
                self._dirty_callbacks.append(om.MNodeMessage.addNodeDirtyCallback(node, _mark_dirty))
            except RuntimeError:
                self._job_dirtied = True

    def _unwatch_targets(self):
        for cb in self._dirty_callbacks:
            try:
                om.MMessage.removeCallback(cb)
            except RuntimeError:
                pass
        self._dirty_callbacks.clear()

    def schedule_selection(self, *_):
        if not self.closed and not self.selection_timer.isActive():
            self.selection_timer.start(35)

    def remember_selection(self, *_):
        if self.closed:
            return
        active = om.MGlobal.getActiveSelectionList()
        if self.seam_preview and self.seam_preview[1] != active.getSelectionStrings():
            self.seam_preview = None
        try:
            retained = self.first_marker and active.hasItem(self.first_marker)
        except (TypeError, RuntimeError):
            retained = False
        if not retained and active.length() == 1:
            try:
                _, comp = active.getComponent(0)
                if not comp.isNull() and om.MFnSingleIndexedComponent(comp).elementCount <= 4:
                    selection = scope.leading_face(with_marker=True, uv_click=uv_marks.recent_uv_click())
                    self.first_component, self.first_marker = selection or (None, None)
                    self._first_recorded_at = time.monotonic()
            except (TypeError, RuntimeError):
                pass
        self.schedule_selection()

    def refresh_selection(self):
        if self.closed:
            return
        try:
            active = om.MGlobal.getActiveSelectionList()
            try:
                retained = self.first_marker and active.hasItem(self.first_marker)
            except (TypeError, RuntimeError):
                retained = False
            if not retained:
                selection = scope.leading_face(with_marker=True, uv_click=uv_marks.recent_uv_click())
                self.first_component, self.first_marker = selection or (None, None)
                self._first_recorded_at = time.monotonic()
            self.selection = scope.selection_items(with_ids=False)
            names = list(self.selection)
            if names:
                shape = names[0]
                sets = cmds.polyUVSet(shape, q=True, currentUVSet=True) or []
                parts = shape.split("|")
                title = parts[-2] if len(names) == 1 and len(parts) > 2 else "%d 个模型" % len(names)
                counts = {}
                for kinds in self.selection.values():
                    for kind, n in kinds.items():
                        if kind != "模型":
                            counts[kind] = counts.get(kind, 0) + n
                units = {"边":"条边", "面":"个面", "点":"个点", "UV":"个 UV"}
                summary = " · ".join("%d %s" % (n, units[k]) for k, n in counts.items())
                info = "   ·   ".join(x for x in (title, sets[0] if sets and len(names) == 1 else "", summary) if x)
            else:
                self.first_component = self.first_marker = None
                info = "选择模型、边、面或 UV"
        except (RuntimeError, ValueError) as exc:
            info, self.selection = str(exc), {}
        self.selection_label.setToolTip(info)
        self.selection_label.setText(self.selection_label.fontMetrics().elidedText(
            info, C.Qt.ElideMiddle, max(230, self.width() - 24)))
        try:
            self.set_group_chips(scope.list_groups_for_shapes(list(self.selection)) if self.selection else [])
        except (RuntimeError, ValueError, TypeError):
            self.set_group_chips([])
        self.update_state()

    def save_field(self, key, value):
        self.prefs[key] = value
        cmds.optionVar(stringValue=(PREF, json.dumps(self.prefs)))

    def set_scope(self, key):
        if key != self.prefs["scope"]:
            self.seam_preview = None
        self.save_field("scope", key)
        self.update_state()

    def pick_source(self):
        if self.fixed_source:
            self.fixed_source = None
            self.source_button.setText("取源")
            self.status("已清除固定源壳")
            return
        try:
            targets = scope.capture("inspect")
            if len(targets)!=1 or len(targets[0].shell_seeds)!=1:
                raise ValueError("取源时请只选一个 UV 壳上的面、边或 UV。")
            t = targets[0]
            fn = om.MFnMesh(t.mesh.dag)
            self.fixed_source = (fn.uuid().asString(),t.mesh.uv_set,t.shell_seeds[0])
            self.source_button.setText("已取源 ×")
            self.status("已记住源壳。把目标壳加到选区后执行相似复制或堆叠。")
        except (ValueError, RuntimeError) as exc:
            self.status(str(exc),error=True)

    def update_state(self):
        busy = self.active is not None
        selected = bool(self.selection)
        kinds = {kind for item in self.selection.values() for kind in item}
        whole = self.prefs["scope"] == "object" or "模型" in kinds
        only_components = selected and not whole
        in_auto = self.prefs["scope"] == "auto"
        self.body.setEnabled(not busy)
        for key, control in self.actions.items():
            available = selected
            if key in scope.EDGE_OPS or key in ar.ISLAND_ALIGN:
                available = only_components and in_auto
            elif key in ar.SYMMETRY + ar.TOPO[1:]:
                available = selected and (whole or not in_auto or "面" in kinds)
            elif key in scope.GRID_OPS:
                available = selected and (whole or not in_auto or "面" in kinds or
                                          any(item.get("UV", 0) >= 4 for item in self.selection.values()))
            elif key in ("pin", "unpin"):
                available = only_components
            control.setEnabled(available)
        self.auto_menu.setEnabled(selected and whole)
        self.mark_menu.setEnabled(selected)
        for control in self.scopes.values():
            control.setEnabled(not busy)
        self.settings_button.setEnabled(not busy)
        self.link_button.setEnabled(not busy and not self.connecting)
        self.cancel_button.setVisible(busy or self.connecting)
        self.cancel_button.setToolTip("取消这次计算" if busy else "停止后台预热")
        connected = self.session is not None and not self.connecting
        self.link_button.setText("◌  预热中" if self.connecting else "●  已连接" if connected else "○  连接")
        if connected:
            mode_tip = ("双向高速管道" if self.session.fast_reply else
                        "高速管道" if self.session.fast else "兼容文件模式")
            link_tip = "断开与本机 RizomUV 的连接（%s）" % mode_tip
        else:
            link_tip = "正在后台预热 RizomUV" if self.connecting else "连接并预热本机 RizomUV"
        self.link_button.setToolTip(link_tip)
        if self.link_button.property("connected") != connected:
            self.link_button.setProperty("connected", connected)
            _refresh_style(self.link_button)

    def status(self, message, error=False, record=True):
        self.status_label.setText(message)
        self.status_label.setToolTip(message)
        self.status_label.setWordWrap(error)
        if self.status_label.property("error") != error:
            self.status_label.setProperty("error", error)
            _refresh_style(self.status_label)
        if record:
            self.messages.append("%s   %s" % (time.strftime("%H:%M:%S"), message))
            del self.messages[:-80]

    def uv_editor(self):
        mel.eval("TextureViewWindow")

    def select_marks(self, kind):
        try:
            count = scope.select_marks(kind)
            what = "固定点" if kind == "pins" else "约束边"
            self.status(("已选中 %d 个%s" % (count, what)) if count else ("当前 UV 集没有" + what))
            self.refresh_selection()
        except (ValueError, RuntimeError) as exc:
            self.status(str(exc), error=True)

    def select_group(self):
        try:
            count = scope.select_group_members()
            self.status(("已选中 %d 个同组壳" % count) if count else "当前选中的壳不在任何分组中")
            self.refresh_selection()
        except (ValueError, RuntimeError) as exc:
            self.status(str(exc), error=True)

    def select_group_token(self, token, mode="replace", label=""):
        try:
            shapes = list(self.selection) if self.selection else None
            count = scope.select_group_by_token(token, shapes=shapes, mode=mode)
            if count:
                uv_marks.invalidate()
                verb = "已取消选中" if mode == "deselect" else "已选中分组"
                name = (" " + label) if label else ""
                self.status("%s%s   ·   %d 个壳" % (verb, name, count))
            else:
                self.status("未找到该分组的 UV 壳")
            self.refresh_selection()
        except (ValueError, RuntimeError) as exc:
            self.status(str(exc), error=True)

    def select_locked(self):
        try:
            count = scope.select_locked_shells()
            self.status(("已选中 %d 个锁定壳" % count) if count else "当前 UV 集没有锁定的 UV 壳")
            self.refresh_selection()
        except (ValueError, RuntimeError) as exc:
            self.status(str(exc), error=True)

    def _connect(self):
        self.session = link.Link(self.executable, on_signal=self._worker_signaled.emit)
        self.result_events.addPath(str(self.session.directory))
        self.connecting = True
        self.started = time.monotonic()
        self.clock.start(40)
        self.status("正在后台预热 RizomUV…", record=False)

    def warm_up(self):
        if self.closed or self.session is not None:
            return
        try:
            self._connect()
        except Exception as exc:
            self.status(str(exc), error=True)
        self.update_state()

    def _disconnect(self):
        self._unwatch_targets()
        session, self.session = self.session, None
        self.connecting = False
        self.clock.stop()
        if session is not None:
            paths = self.result_events.directories()
            if paths:
                self.result_events.removePaths(paths)
            session.close()

    def toggle_link(self):
        if self.closed or self.active or self.connecting:
            return
        if self.session is None:
            self.warm_up()
            return
        try:
            self._disconnect()
            self.status("已断开连接")
        except Exception as exc:
            self.status(str(exc), error=True)
        self.update_state()

    def keyPressEvent(self, event):
        if (event.key() == C.Qt.Key_G and event.modifiers() == C.Qt.NoModifier
                and not isinstance(W.QApplication.focusWidget(), (W.QAbstractSpinBox, W.QLineEdit, W.QPlainTextEdit))):
            try:
                mel.eval("RepeatLast")
                event.accept()
                return
            except RuntimeError:
                pass
        super().keyPressEvent(event)

    def start(self, mode, from_repeat=False):
        if self.active or self.closed:
            return
        try:
            mode = {"horizontal": "straight_h", "vertical": "straight_v"}.get(mode, mode)
            macro = None
            if mode == "macro":
                if from_repeat and self.last_macro and Path(self.last_macro).is_file():
                    macro = self.last_macro
                else:
                    files = cmds.fileDialog2(fileMode=1, fileFilter="RizomUV Lua (*.lua)", caption="选择自己的 RizomUV 宏")
                    if not files:
                        return
                    macro = files[0]
                    self.last_macro = macro
            targets = None
            if mode in autoseams.ACTIONS and self.seam_preview:
                original, edges = self.seam_preview
                if edges == om.MGlobal.getActiveSelectionList().getSelectionStrings():
                    try:
                        scope.verify(original)
                        targets = original
                    except (ValueError, RuntimeError):
                        pass
            self.seam_preview = None
            if targets is None:
                targets = scope.capture(mode, self.prefs["scope"])
            options = dict(self.prefs, as_islands=self.prefs["scope"] == "shell",
                           has_fixed_source=bool(self.fixed_source))
            if mode in ar.TOPO and self.fixed_source and self.prefs["source_mode"] in ("first","visible") and scope._source_face(targets,self.fixed_source) is None:
                raise ValueError("请把已记住的源壳加入选区，或点「已取源 ×」清除固定源。")
            if mode == "weld" and not self.fixed_source:
                # Re-clicking the opposite UV side of an already-selected edge does not emit SelectionChanged.
                rep = uv_marks.last_replace_click()
                if rep is not None and rep[0] > self._first_recorded_at:
                    updated = scope.leading_face(with_marker=True, uv_click=(rep[1], rep[2]))
                    if updated:
                        self.first_component, self.first_marker = updated
                        self._first_recorded_at = rep[0]
            request = scope.request(targets, mode, options, self.fixed_source or self.first_component)
            if mode in ("topo_select","seam_select"):
                self.selection_at_submit = om.MGlobal.getActiveSelectionList().getSelectionStrings()
            self.active = (mode, targets, request, macro)
            if mode in scope.GROUP_OPS:
                edits, align_groups, summary, custom_label = scope.plan_group_op(
                    targets, mode, self.fixed_source or self.first_component
                )
                if align_groups:
                    stacked = direct_transform.stack_shells(targets, align_groups)
                    kinds = host.apply([t.mesh for t in targets], stacked, metadata=edits, verify_unchanged=False)
                    changed = bool(edits) or any(kind != "same" for kind in kinds)
                else:
                    changed = scope._write_group_metadata(edits)
                if changed:
                    uv_marks.invalidate()
                unit = "个分组" if mode == "group_clear" else "个壳"
                undo = "   ·   Ctrl+Z" if changed and cmds.undoInfo(q=True, state=True) else ""
                suffix = ("   ·   %d %s" % (summary, unit)) if summary else ""
                verb = (custom_label if custom_label else ACTIONS[mode][0] + "完成") if changed else (ACTIONS[mode][0] + " · 无变化")
                self.status(verb + suffix + undo)
                _record_repeat(mode)
                self.active = None
                self.schedule_selection()
                self.update_state()
                return
            # Execute local-only operations immediately without waiting for RizomUV warm-up.
            local = direct_transform.evaluate(targets, request)
            if local is not None:
                resp, data = local
                self.complete(resp, data, local=True)
                self.active = None
                self.update_state()
                return
            if self.session is not None and self.session.process.poll() is not None:
                self._disconnect()
            if self.session is None:
                self._connect()
            if self.connecting:
                self.status("正在后台预热，随后执行%s…" % ACTIONS[mode][0], record=False)
            else:
                self._submit()
        except Exception as exc:
            self._unwatch_targets()
            self.active = None
            self.status(str(exc), error=True)
        self.update_state()

    def _submit(self):
        mode, targets, request, macro = self.active
        local = direct_transform.evaluate(targets, request)
        if local is not None:
            resp, data = local
            self.complete(resp, data, local=True)
            self.active = None
            return
        self._watch_targets(targets)
        self.session.run([t.mesh for t in targets], request, macro)
        self.started = time.monotonic()
        self.clock.start(250 if self.session.fast_reply else 100 if self.result_events.directories() else 25)
        self.status("正在%s…" % ACTIONS[mode][0], record=False)

    def result_changed(self, directory):
        # The worker atomically renames its completion ticket in this directory.
        if self.active and not self.connecting and self.session and Path(directory) == self.session.directory:
            self.poll()

    def poll(self):
        if self.closed or self.session is None:
            return
        try:
            response = self.session.poll()
            elapsed = time.monotonic() - self.started
            if response is None:
                if self.connecting and elapsed > 45:
                    self._disconnect()
                    raise RuntimeError("连接超时。请在设置里检查 RizomUV 路径，并确认该版本可以正常启动。")
                if self.active and not self.connecting and elapsed >= 1:
                    self.status("正在%s…   %d 秒" % (ACTIONS[self.active[0]][0], elapsed), record=False)
                return
            if self.connecting:
                if response != "ready":
                    raise RuntimeError("RizomUV 未返回有效的预热结果。请重新连接。")
                self.connecting = False
                if self.active:
                    scope.verify(self.active[1])
                    self._submit()
                else:
                    self.status("已连接本机 RizomUV")
            elif self.active:
                dirtied = self._job_dirtied
                self._unwatch_targets()
                self.complete(response, verify_geometry=dirtied)
                self.active = None
        except Exception as exc:
            self._unwatch_targets()
            self.active = None
            if self.connecting or (self.session and self.session.process.poll() is not None):
                self._disconnect()
            self.status(str(exc), error=True)
        if not self.active and not self.connecting and self.session:
            self.clock.start(950)
        self.update_state()

    def complete(self, response, result=None, local=False, verify_geometry=True):
        mode, targets, request, _ = self.active
        name = ACTIONS[mode][0]
        if mode == "seam_select":
            kind, sep, payload = response.partition("|")
            if kind != "edges" or not sep:
                raise RuntimeError("自动切缝没有返回有效边选区。")
            if self.selection_at_submit != om.MGlobal.getActiveSelectionList().getSelectionStrings():
                raise ValueError("计算期间 Maya 选区已改变，已保留当前选择。")
            ids = [int(v) for v in payload.split(",") if v]
            if len(ids)%2:
                raise RuntimeError("自动切缝返回的边数据不完整。")
            count = scope.apply_selection(targets,"edges",zip(ids[::2],ids[1::2]))
            if count:
                self.seam_preview = (targets, om.MGlobal.getActiveSelectionList().getSelectionStrings())
            self.status(("已选中 %d 条候选切缝边" % count) if count else "当前算法在所选范围内没有找到新的切缝边。")
            _record_repeat(mode)
            self.schedule_selection()
            return
        groups = []
        metadata = []
        if mode in ar.TOPO:
            if response == "nomatch":
                self.status("没有找到符合当前拓扑、方向和相似度的其他壳。")
                _record_repeat(mode)
                return
            kind, sep, payload = response.partition("|")
            if mode == "topo_select":
                if kind not in ("islands","corners","faces","edges") or not sep:
                    raise RuntimeError("相似拓扑工具返回的选区格式无效。")
                if self.selection_at_submit != om.MGlobal.getActiveSelectionList().getSelectionStrings():
                    raise ValueError("计算期间 Maya 选区已改变，已保留当前选择。")
                ids = [int(v) for v in payload.split(",") if v]
                if kind=="edges":
                    ids = list(zip(ids[::2],ids[1::2]))
                count = scope.apply_selection(targets,kind,ids)
                self.status("已选中 %d %s" % (count,dict(islands="个相似壳",corners="个 UV",faces="个面",edges="条边")[kind]))
                _record_repeat(mode)
                self.schedule_selection()
                return
            if kind not in ("matched","groups") or not sep:
                raise RuntimeError("相似拓扑工具返回的匹配数据无效。")
            groups = [list(map(int, group.split(","))) for group in payload.split(";") if group]
            scope.verify(targets, geometry=verify_geometry)
            if mode=="topo_group":
                metadata = scope.group_edits(targets,groups)
            response = "uv"
        if mode == "sample":
            if not local:
                scope.verify(targets, geometry=verify_geometry)
            value = float(response)
            self.density_box.setValue(value)
            self.status("已拾取  %.3f px/cm" % value)
            _record_repeat(mode)
            return
        if mode in scope.MARKS:
            if response != "marks":
                raise RuntimeError("未收到 RizomUV 的约束结果。")
            changed = scope.store(targets, mode, verify_geometry=not local and verify_geometry)
            if changed:
                uv_marks.invalidate()
            total = sum(len(scope.mark_change(t, mode)["pins" if mode in ("pin","unpin","unpin_all") else "edges"])
                        for t in targets)
            suffix = "   ·   共 %d 个%s" % (total, "固定点" if mode in ("pin","unpin","unpin_all") else "约束")
        else:
            warn_count = 0
            if isinstance(response, str) and response.startswith("uv_warn|"):
                try:
                    warn_count = int(response.split("|", 1)[1])
                except ValueError:
                    warn_count = 0
                response = "uv"
            if response != "uv":
                raise RuntimeError("未收到 RizomUV 的坐标结果。")
            meshes = [t.mesh for t in targets]
            need_verify = not local and verify_geometry
            from_rizom = result is None
            if from_rizom:
                raw = self.session.read_result(meshes)
                result = scope.compose(targets, raw, mode)
            scope.verify(targets, geometry=False)
            preserve = (lambda: scope.preserve_marks(targets,result,keep_outside=mode in ("seam_unfold","seam_pack"))) if mode in scope.TOPOLOGY_OPS else None
            kinds = host.apply(meshes, result, after_write=preserve, metadata=metadata, verify_unchanged=need_verify)
            if metadata:
                uv_marks.invalidate()
            if from_rizom and self.session is not None:
                self.session.commit_result(result, meshes)
            changed = bool(metadata) or any(kind != "same" for kind in kinds)
            if groups:
                count, unit = sum(map(len,groups)), "个匹配壳"
            elif mode in autoseams.ACTIONS and request["seam_reset"]:
                count, unit = len(targets), "个模型"
            elif mode in scope.ISLAND_OPS or request["as_islands"] and mode in scope.ARRANGE_OPS:
                count, unit = sum(len(t.shell_seeds) for t in targets), "个壳"
            else:
                count, unit = sum(len(t.selected) for t in targets), "个 UV"
                if mode in scope.TOPOLOGY_OPS:
                    count, unit = len(targets), "个模型"
            suffix = "   ·   %d %s" % (count, unit)
            if warn_count > 0:
                suffix += "（%d 个壳约束过密或存在局部翻转）" % warn_count
        undo = "   ·   Ctrl+Z" if changed and cmds.undoInfo(q=True,state=True) else ""
        self.status(name + ("完成" if changed else " · 无变化") + suffix + undo)
        _record_repeat(mode)
        self.schedule_selection()

    def cancel(self):
        if self.active or self.connecting:
            message = "已取消本次计算" if self.active else "已停止后台预热"
            self.active = None
            self._disconnect()
            self.status(message)
            self.update_state()

    def scene_change(self, *_):
        if not self.closed:
            self.fixed_source = self.first_component = self.first_marker = None
            self._first_recorded_at = 0.0
            self.seam_preview = None
            self.source_button.setText("取源")
            if self.active:
                self.active = None
                if self.connecting:
                    self.status("已取消旧场景的操作，正在后台预热 RizomUV…")
                    self.update_state()
                else:
                    self._disconnect()
                    self.warm_up()
            self.schedule_selection()

    def dispose(self, *_):
        if self.closed:
            return
        self.closed = True
        self.selection_timer.stop()
        self.active = None
        for callback in self.callbacks:
            om.MMessage.removeCallback(callback)
        self.callbacks.clear()
        self._disconnect()

    def history(self):
        dialog = W.QDialog(self)
        dialog.setObjectName("rzDialog")
        dialog.setWindowTitle("RizomUV · 操作记录")
        dialog.setAttribute(C.Qt.WA_DeleteOnClose)
        layout = W.QVBoxLayout(dialog)
        log = W.QPlainTextEdit()
        log.setReadOnly(True)
        log.setPlainText("\n".join(self.messages) or "还没有执行操作。")
        layout.addWidget(log)
        log.verticalScrollBar().setValue(log.verticalScrollBar().maximum())
        dialog.resize(440, 260)
        dialog.show()

    def settings(self):
        dialog = W.QDialog(self)
        dialog.setObjectName("rzDialog")
        dialog.setWindowTitle("RizomUV · 设置")
        form = W.QFormLayout(dialog)
        form.setContentsMargins(15, 15, 15, 15)
        form.setSpacing(8)
        path_row = hbox()
        path = W.QLineEdit(self.executable)
        path.setMinimumWidth(205)
        path_row.addWidget(path, 1)
        def browse():
            files = cmds.fileDialog2(fileMode=1, fileFilter="RizomUV (*rizomuv*.exe);;可执行文件 (*.exe)", caption="选择本机 RizomUV")
            if files:
                path.setText(files[0])
        path_row.addWidget(button("浏览", "选择本机 rizomuv.exe", browse))
        form.addRow("RizomUV", path_row)
        values = {}
        for key, title, low, high, dec in (("iterations","求解迭代",1,1000,None),
                                          ("angle","锐边角度",0,180,1),
                                          ("columns","UDIM 列数",1,10,None),("rows","UDIM 行数",1,100,None),
                                          ("grid_u","贴合网格 · U 细分",1,65536,None),("grid_v","贴合网格 · V 细分",1,65536,None),
                                          ("sym_origin","对称面位置（世界厘米）",-1000000,1000000,4),
                                          ("sym_tolerance","对称容差（厘米）",.000001,100,6)):
            box = number(self.prefs[key],low,high,title, "°" if key == "angle" else "", dec)
            values[key] = box
            form.addRow(title, box)
        axis = W.QComboBox()
        axis.addItems(["X","Y","Z"])
        axis.setCurrentText(self.prefs["sym_axis"])
        form.addRow("对称面法线（世界轴）", axis)
        flags = {}
        for key, title in (("pack_after","自动切缝展开后排布"),("unfold_after_cut","手动切开或焊接后展开整个模型")):
            box = W.QCheckBox(title)
            box.setChecked(self.prefs[key])
            flags[key] = box
            form.addRow("", box)
        macro = button("运行 Lua 宏…", ACTIONS["macro"][1], lambda: (dialog.reject(), self.start("macro")))
        form.addRow("自定义", macro)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.Ok | W.QDialogButtonBox.Cancel)
        buttons.button(W.QDialogButtonBox.Ok).setText("保存")
        buttons.button(W.QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec_():
            exe = path.text().strip().strip('"')
            if exe and not engine.is_rizom_executable(exe):
                self.status("设置未保存。请选择已安装的 RizomUV 可执行文件（如 rizomuv.exe）。", error=True)
                return
            exe = exe or engine.default_executable()
            path_changed = exe != self.executable
            if path_changed:
                self._disconnect()
                self.executable = exe
                self.reload_icons(self.executable)
                cmds.optionVar(stringValue=(EXE_PREF,self.executable))
                from . import shelf
                shelf.install(self.executable, create=False)
            self.prefs.update({k:v.value() for k,v in values.items()})
            self.prefs.update({k:v.isChecked() for k,v in flags.items()})
            self.prefs["sym_axis"] = axis.currentText()
            cmds.optionVar(stringValue=(PREF,json.dumps(self.prefs)))
            self.status("设置已保存")
            if path_changed:
                self.warm_up()
            else:
                self.update_state()


def release(*_):
    global _widget
    if _widget is not None and isValid(_widget):
        _widget.dispose()
    _widget = None


def attach():
    global _widget
    if _widget is not None and isValid(_widget) and not _widget.closed:
        return _widget
    ptr = OpenMayaUI.MQtUtil.findControl(WINDOW)
    parent = wrapInstance(int(ptr), W.QWidget)
    _widget = Panel(parent)
    parent.layout().addWidget(_widget)
    parent.destroyed.connect(_widget.dispose)
    _widget.show()
    _widget.warm_up()
    uv_marks.start()
    return _widget


def show():
    if cmds.workspaceControl(WINDOW, exists=True):
        cmds.workspaceControl(WINDOW, edit=True, restore=True)
    else:
        cmds.workspaceControl(WINDOW, label="RizomUV", retain=False, floating=True,
                              initialWidth=495, initialHeight=645, minimumWidth=300,
                              loadImmediately=True, uiScript="from rizom_maya import panel; panel.attach()",
                              closeCommand=release)
    return attach()


def close():
    release()
    if cmds.workspaceControl(WINDOW, exists=True):
        cmds.deleteUI(WINDOW)


def start(mode, *_):
    show().start(mode)


def repeat(mode):
    target = _widget if (_widget is not None and isValid(_widget) and not _widget.closed) else show()
    target.start(mode, from_repeat=True)
