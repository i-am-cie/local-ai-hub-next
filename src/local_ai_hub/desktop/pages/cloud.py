"""Simple-mode Cloud services page (v0.29.0).

Optional account login, whitelisted settings sync, cloud task history, remote
pairing status and team workspaces. Local features never require login; this
page stays fully usable offline and simply reports cloud errors in place.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit

from ..widgets import Card, ScrollPage, label, make_button
from ..workers import run_task


class CloudPage(ScrollPage):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._built = False
        self.url_edit: Any = None
        self.key_edit: Any = None
        self.mobile_edit: Any = None
        self.email_edit: Any = None
        self.password_edit: Any = None
        self.config_status: Any = None
        self.auth_status: Any = None
        self.sync_status: Any = None
        self.sync_combo: Any = None
        self.task_status: Any = None
        self.task_combo: Any = None
        self.pair_status: Any = None
        self.pair_code_label: Any = None
        self.sync_ws_status: Any = None
        self.ws_name_edit: Any = None
        self.ws_code_edit: Any = None
        self.ws_list_label: Any = None
        self.ws_audit_label: Any = None
        self._devices: list[dict[str, Any]] = []
        self._tasks: list[dict[str, Any]] = []

    # -- lifecycle ---------------------------------------------------------
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        if not self._built:
            self._build()
            self._built = True
        self._refresh_local_state()

    def refresh(self, force: bool = False) -> None:
        self.on_show({})

    def _svc(self) -> Any:
        return self.container.cloud

    def _refresh_local_state(self) -> None:
        svc = self._svc()
        try:
            info = svc.public_config()
        except Exception as exc:  # noqa: BLE001
            self.config_status.setText(f"读取配置失败：{exc}")
            return
        if self.url_edit is not None and not self.url_edit.text():
            self.url_edit.setText(str(info.get("supabase_url") or ""))
        if self.mobile_edit is not None and not self.mobile_edit.text():
            self.mobile_edit.setText(str(info.get("mobile_base_url") or ""))
        configured = "已配置" if info.get("configured") else "未配置（可选）· 不配置也能完整使用本地功能"
        self.config_status.setText(
            f"云服务：{configured} · 设备 ID：{info.get('device_id')} · 令牌保护：{info.get('token_storage')}"
        )
        if info.get("logged_in"):
            self.auth_status.setText(
                f"已登录：{info.get('email')}（本地功能始终无需登录；令牌经 Windows DPAPI 保护存储）"
            )
        else:
            self.auth_status.setText("未登录（可选；本地功能始终可用）")

    # -- async helpers -----------------------------------------------------
    def _run(self, fn: Any, status_label: Any, ok_text: str, after: Any = None) -> None:
        status_label.setText("处理中…")

        def _ok(result: Any) -> None:
            status_label.setText(ok_text + (f"：{result}" if isinstance(result, str) and result else ""))
            if after is not None:
                after(result)

        def _err(message: str) -> None:
            status_label.setText(f"失败：{message}")

        run_task(fn, on_ok=_ok, on_err=_err)

    # -- build -------------------------------------------------------------
    def _build(self) -> None:
        self.clear()
        hero = Card(flat=True, margins=(18, 14, 18, 14), spacing=4)
        hero.box.addWidget(label("云服务（可选 MVP）", "h2"))
        hero.box.addWidget(
            label(
                "登录、跨设备同步配置与任务历史、手机远程查看/有限控制、团队共享工作区。"
                "全部为可选功能：不登录也能离线使用所有本地功能；仅使用公开 anon key，绝不接受 service_role 密钥。",
                "muted",
                wrap=True,
            )
        )
        self.body.addWidget(hero)
        self._build_config_card()
        self._build_auth_card()
        self._build_sync_card()
        self._build_tasks_card()
        self._build_pairing_card()
        self._build_workspace_card()

    def _build_config_card(self) -> None:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        card.box.addWidget(label("连接设置（Supabase 项目）", "h3"))
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://<project-ref>.supabase.co")
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("公开 anon / publishable key（绝不填 service_role）")
        self.mobile_edit = QLineEdit()
        self.mobile_edit.setPlaceholderText("手机访问本机地址，例如 https://<tailscale-host> 或 http://127.0.0.1:8765")
        card.box.addWidget(self.url_edit)
        card.box.addWidget(self.key_edit)
        card.box.addWidget(self.mobile_edit)
        save = make_button("保存云服务配置", "primary")
        save.clicked.connect(self._save_config)
        card.box.addWidget(save)
        self.config_status = label("", "muted", wrap=True, selectable=True)
        card.box.addWidget(self.config_status)
        self.body.addWidget(card)

    def _save_config(self) -> None:
        svc = self._svc()
        url = self.url_edit.text()
        key = self.key_edit.text()
        mobile = self.mobile_edit.text()

        def _work() -> dict[str, Any]:
            return svc.configure(
                supabase_url=url, anon_key=key or (svc.config().get("anon_key") or ""), mobile_base_url=mobile
            )

        self.config_status.setText("保存中…")

        def _ok(info: dict[str, Any]) -> None:
            self.key_edit.clear()
            self.config_status.setText(
                f"配置已保存：{'已配置' if info.get('configured') else '未配置'}（仅保存公开 anon key）"
            )

        run_task(_work, on_ok=_ok, on_err=lambda m: self.config_status.setText(f"保存失败：{m}"))

    def _build_auth_card(self) -> None:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        card.box.addWidget(label("账号（可选）", "h3"))
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("邮箱")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("密码（至少 8 位）")
        card.box.addWidget(self.email_edit)
        card.box.addWidget(self.password_edit)
        row = QHBoxLayout()
        row.setSpacing(8)
        login = make_button("登录", "primary")
        signup = make_button("注册")
        logout = make_button("退出登录")
        login.clicked.connect(lambda: self._auth("sign_in"))
        signup.clicked.connect(lambda: self._auth("sign_up"))
        logout.clicked.connect(lambda: self._auth("sign_out"))
        row.addWidget(login)
        row.addWidget(signup)
        row.addWidget(logout)
        card.box.addLayout(row)
        self.auth_status = label("", "muted", wrap=True, selectable=True)
        card.box.addWidget(self.auth_status)
        self.body.addWidget(card)

    def _auth(self, kind: str) -> None:
        svc = self._svc()
        email = self.email_edit.text()
        password = self.password_edit.text()

        def _work() -> Any:
            if kind == "sign_in":
                return svc.sign_in(email, password)
            if kind == "sign_up":
                return svc.sign_up(email, password)
            return svc.sign_out()

        def _ok(_result: Any) -> None:
            if kind != "sign_out":
                self.password_edit.clear()
            self._refresh_local_state()
            if kind == "sign_up" and isinstance(_result, dict) and _result.get("needs_confirmation"):
                self.auth_status.setText("注册成功，请到邮箱完成验证后再登录（本地功能无需登录也可用）")

        self.auth_status.setText("处理中…")
        run_task(_work, on_ok=_ok, on_err=lambda m: self.auth_status.setText(f"失败：{m}"))

    def _build_sync_card(self) -> None:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        card.box.addWidget(label("配置同步（白名单字段）", "h3"))
        card.box.addWidget(
            label(
                "仅同步：模式、主题、动画开关、功能开关、助手模型选择。"
                "绝不同步 API key、token、代理、绝对路径、日志、密码；冲突按 updated_at 最后写入，可手动恢复指定设备。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        sync_btn = make_button("拉取设备列表", "primary")
        sync_btn.clicked.connect(self._load_devices)
        push_btn = make_button("一键同步")
        push_btn.clicked.connect(self._sync_now)
        row.addWidget(sync_btn)
        row.addWidget(push_btn)
        card.box.addLayout(row)
        self.sync_combo = QComboBox()
        self.sync_combo.addItem("（先拉取设备列表）", "")
        restore = make_button("恢复所选设备的云端配置")
        restore.clicked.connect(self._restore_device)
        card.box.addWidget(self.sync_combo)
        card.box.addWidget(restore)
        self.sync_status = label("", "muted", wrap=True, selectable=True)
        card.box.addWidget(self.sync_status)
        self.body.addWidget(card)

    def _load_devices(self) -> None:
        svc = self._svc()

        def _ok(result: Any) -> None:
            rows = (
                result.get("devices", []) if isinstance(result, dict) else (result if isinstance(result, list) else [])
            )
            self._devices = [r for r in rows if isinstance(r, dict)]
            self.sync_combo.clear()
            if not self._devices:
                self.sync_combo.addItem("（云端暂无设备配置）", "")
            for row in self._devices:
                fields = ",".join(row.get("payload", {}).keys()) if isinstance(row.get("payload"), dict) else ""
                self.sync_combo.addItem(
                    f"{row.get('device_id')} · {row.get('updated_at')} · {fields}", row.get("device_id")
                )
            self.sync_status.setText(f"共 {len(self._devices)} 台设备的云端配置")

        self.sync_status.setText("读取云端配置…")
        run_task(svc.remote_settings, on_ok=_ok, on_err=lambda m: self.sync_status.setText(f"失败：{m}"))

    def _sync_now(self) -> None:
        svc = self._svc()

        def _ok(result: Any) -> None:
            if isinstance(result, dict):
                direction = result.get("direction", "")
                applied = result.get("applied") or []
                self.sync_status.setText(
                    f"同步完成：{direction} · 胜出设备 {result.get('winner_device', '-')}"
                    + (f" · 应用字段 {', '.join(applied)}" if applied else "")
                )
            else:
                self.sync_status.setText("同步完成")

        self.sync_status.setText("同步中…")
        run_task(svc.sync_now, on_ok=_ok, on_err=lambda m: self.sync_status.setText(f"失败：{m}"))

    def _restore_device(self) -> None:
        device = str(self.sync_combo.currentData() or "")
        if not device:
            self.sync_status.setText("请先拉取设备列表并选择要恢复的设备")
            return
        svc = self._svc()

        def _ok(result: Any) -> None:
            applied = result.get("applied") if isinstance(result, dict) else []
            self.sync_status.setText(f"已从设备 {device} 恢复配置：{', '.join(applied) if applied else '无变更'}")

        self.sync_status.setText("恢复中…")
        run_task(
            lambda: svc.sync_now(manual_device=device),
            on_ok=_ok,
            on_err=lambda m: self.sync_status.setText(f"失败：{m}"),
        )

    def _build_tasks_card(self) -> None:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        card.box.addWidget(label("任务历史（云端摘要）", "h3"))
        card.box.addWidget(
            label("仅同步任务标题、状态、引擎、产物文件名与时间；不含本机绝对路径或敏感日志。", "muted", wrap=True)
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        push = make_button("同步任务历史", "primary")
        push.clicked.connect(self._sync_tasks)
        pull = make_button("刷新云端任务")
        pull.clicked.connect(self._load_remote_tasks)
        row.addWidget(push)
        row.addWidget(pull)
        card.box.addLayout(row)
        self.task_combo = QComboBox()
        self.task_combo.addItem("（暂无云端任务）", "")
        delete = make_button("删除所选云端任务")
        delete.clicked.connect(self._delete_remote_task)
        card.box.addWidget(self.task_combo)
        card.box.addWidget(delete)
        self.task_status = label("", "muted", wrap=True, selectable=True)
        card.box.addWidget(self.task_status)
        self.body.addWidget(card)

    def _sync_tasks(self) -> None:
        svc = self._svc()

        def _ok(result: Any) -> None:
            count = result.get("synced", 0) if isinstance(result, dict) else 0
            self.task_status.setText(f"已同步 {count} 条任务摘要（不含绝对路径与日志）")

        self.task_status.setText("同步中…")
        run_task(svc.sync_task_history, on_ok=_ok, on_err=lambda m: self.task_status.setText(f"失败：{m}"))

    def _load_remote_tasks(self) -> None:
        svc = self._svc()

        def _ok(rows: Any) -> None:
            self._tasks = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
            self.task_combo.clear()
            if not self._tasks:
                self.task_combo.addItem("（暂无云端任务）", "")
            for row in self._tasks:
                self.task_combo.addItem(
                    f"{row.get('title') or row.get('task_id')} · {row.get('status')} · "
                    f"{row.get('engine') or '-'} · {row.get('updated_at')}",
                    row.get("task_id"),
                )
            self.task_status.setText(f"云端共 {len(self._tasks)} 条任务摘要")

        self.task_status.setText("读取云端任务…")
        run_task(svc.list_remote_tasks, on_ok=_ok, on_err=lambda m: self.task_status.setText(f"失败：{m}"))

    def _delete_remote_task(self) -> None:
        task_id = str(self.task_combo.currentData() or "")
        if not task_id:
            self.task_status.setText("请先刷新并选择要删除的云端任务")
            return
        svc = self._svc()

        def _ok(_result: Any) -> None:
            self.task_status.setText(f"已删除云端任务：{task_id}")
            self._load_remote_tasks()

        self.task_status.setText("删除中…")
        run_task(
            lambda: svc.delete_remote_task(task_id), on_ok=_ok, on_err=lambda m: self.task_status.setText(f"失败：{m}")
        )

    def _build_pairing_card(self) -> None:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        card.box.addWidget(label("手机远程查看 / 有限控制", "h3"))
        card.box.addWidget(
            label(
                "配对后手机网页只能查看任务状态，并可执行：暂停 / 继续 / 取消 / 审批已有任务；禁止任意 shell 命令。"
                "配对码 6 位、10 分钟过期、最多 5 次尝试，服务端只保存哈希。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        start = make_button("生成配对码", "primary")
        start.clicked.connect(self._start_pairing)
        poll = make_button("轮询并执行远程指令")
        poll.clicked.connect(self._poll_commands)
        revoke = make_button("撤销最近配对")
        revoke.clicked.connect(self._revoke_pairing)
        row.addWidget(start)
        row.addWidget(poll)
        row.addWidget(revoke)
        card.box.addLayout(row)
        self.pair_code_label = label("尚未生成配对码", "body", wrap=True, selectable=True)
        card.box.addWidget(self.pair_code_label)
        self.pair_status = label("", "muted", wrap=True, selectable=True)
        card.box.addWidget(self.pair_status)
        self._last_session_id = ""
        self.body.addWidget(card)

    def _start_pairing(self) -> None:
        svc = self._svc()

        def _ok(result: Any) -> None:
            if not isinstance(result, dict):
                self.pair_status.setText("配对码生成结果异常")
                return
            self._last_session_id = str(result.get("session_id") or "")
            self.pair_code_label.setText(
                f"一次性配对码：{result.get('code')}（只显示一次）\n手机链接：{result.get('link')}\n过期时间：{result.get('expires_at')}"
            )
            self.pair_status.setText("请用手机浏览器打开链接并输入配对码；服务端只保存配对码哈希。")

        self.pair_status.setText("生成配对码…")
        run_task(svc.start_pairing, on_ok=_ok, on_err=lambda m: self.pair_status.setText(f"失败：{m}"))

    def _poll_commands(self) -> None:
        svc = self._svc()

        def _ok(result: Any) -> None:
            processed = result.get("processed", 0) if isinstance(result, dict) else 0
            self.pair_status.setText(f"已轮询远程指令：处理 {processed} 条（仅暂停/继续/取消/审批白名单）")

        self.pair_status.setText("轮询远程指令…")
        run_task(svc.poll_and_execute_commands, on_ok=_ok, on_err=lambda m: self.pair_status.setText(f"失败：{m}"))

    def _revoke_pairing(self) -> None:
        session_id = str(getattr(self, "_last_session_id", "") or "")
        if not session_id:
            self.pair_status.setText("请先生成配对码再撤销")
            return
        svc = self._svc()

        def _ok(_result: Any) -> None:
            self.pair_status.setText("已撤销最近一次配对会话")

        self.pair_status.setText("撤销中…")
        run_task(
            lambda: svc.revoke_pairing(session_id), on_ok=_ok, on_err=lambda m: self.pair_status.setText(f"失败：{m}")
        )

    def _build_workspace_card(self) -> None:
        card = Card(margins=(16, 12, 16, 12), spacing=6)
        card.box.addWidget(label("团队共享工作区", "h3"))
        card.box.addWidget(
            label(
                "所有者创建并生成邀请码（服务端仅存哈希、带过期时间）；成员加入后可查看共享任务摘要与产物文件名；"
                "角色变更、移除成员与共享任务均写入审计。",
                "muted",
                wrap=True,
            )
        )
        self.ws_name_edit = QLineEdit()
        self.ws_name_edit.setPlaceholderText("工作区名称（1-60 字符）")
        self.ws_code_edit = QLineEdit()
        self.ws_code_edit.setPlaceholderText("邀请码（加入已有工作区）")
        row = QHBoxLayout()
        row.setSpacing(8)
        create = make_button("创建工作区", "primary")
        create.clicked.connect(self._create_workspace)
        join = make_button("加入工作区")
        join.clicked.connect(self._join_workspace)
        refresh = make_button("刷新我的工作区")
        refresh.clicked.connect(self._load_workspaces)
        row.addWidget(create)
        row.addWidget(join)
        row.addWidget(refresh)
        card.box.addWidget(self.ws_name_edit)
        card.box.addWidget(self.ws_code_edit)
        card.box.addLayout(row)
        self.ws_list_label = label("暂无工作区数据", "muted", wrap=True, selectable=True)
        self.ws_audit_label = label("", "muted", wrap=True, selectable=True)
        card.box.addWidget(self.ws_list_label)
        card.box.addWidget(self.ws_audit_label)
        self.sync_ws_status = label("", "muted", wrap=True, selectable=True)
        card.box.addWidget(self.sync_ws_status)
        self.body.addWidget(card)

    def _create_workspace(self) -> None:
        svc = self._svc()
        name = self.ws_name_edit.text()

        def _ok(result: Any) -> None:
            if isinstance(result, dict):
                self.ws_code_edit.setText(str(result.get("invite_code") or ""))
                self.sync_ws_status.setText(
                    f"已创建工作区 {result.get('name')}；邀请码已填入下方输入框（服务端仅存哈希），"
                    f"过期时间 {result.get('invite_expires_at')}"
                )
            self._load_workspaces()

        self.sync_ws_status.setText("创建中…")
        run_task(
            lambda: svc.create_workspace(name), on_ok=_ok, on_err=lambda m: self.sync_ws_status.setText(f"失败：{m}")
        )

    def _join_workspace(self) -> None:
        svc = self._svc()
        code = self.ws_code_edit.text()

        def _ok(result: Any) -> None:
            self.sync_ws_status.setText(
                f"已加入工作区：{result.get('workspace_id') if isinstance(result, dict) else ''}"
            )
            self._load_workspaces()

        self.sync_ws_status.setText("加入中…")
        run_task(
            lambda: svc.join_workspace(code), on_ok=_ok, on_err=lambda m: self.sync_ws_status.setText(f"失败：{m}")
        )

    def _load_workspaces(self) -> None:
        svc = self._svc()

        def _ok(rows: Any) -> None:
            items = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
            if not items:
                self.ws_list_label.setText("暂无工作区")
                return
            lines = [
                f"• {r.get('name')} · 角色 {r.get('role')} · 成员 {r.get('member_count', 1)} · ID {r.get('id')}"
                for r in items
            ]
            self.ws_list_label.setText("\n".join(lines))
            self.sync_ws_status.setText(f"共 {len(items)} 个工作区")

        run_task(svc.list_workspaces, on_ok=_ok, on_err=lambda m: self.sync_ws_status.setText(f"失败：{m}"))
