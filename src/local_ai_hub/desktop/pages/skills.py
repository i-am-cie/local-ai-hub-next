"""Skill management page: registry overview, docs reader, integrity verify, skill search."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..widgets import (
    Card,
    FlowLayout,
    ScrollPage,
    badge,
    card_title,
    clear_layout,
    hline,
    info_grid,
    label,
    make_button,
)
from ..workers import run_task


def dataset_summary(dataset: Any) -> str:
    """Human-readable one-line summary of a skill's bundled dataset metadata.

    The registry stores a raw dict (row counts per data kind, stack lists, …);
    dumping ``str(dict)`` onto the page showed Python syntax, so format it.
    """

    if not dataset:
        return ""
    if not isinstance(dataset, dict):
        return str(dataset)
    name = str(dataset.get("name") or "").strip()
    version = str(dataset.get("version") or "").strip()
    if name:
        return f"{name} {version}".strip()
    parts: list[str] = []
    rows = dataset.get("row_counts")
    if isinstance(rows, dict) and rows:
        counts: list[int] = []
        for value in rows.values():
            try:
                counts.append(int(value))
            except (TypeError, ValueError):
                continue
        total = sum(counts)
        parts.append(f"{len(rows)} 类数据")
        if total:
            parts.append(f"共 {total:,} 条记录")
    stack_count = dataset.get("stack_count")
    if stack_count:
        parts.append(f"覆盖 {stack_count} 个技术栈")
    for key, text in (("data_files", "数据文件"), ("stack_files", "技术栈文件")):
        value = dataset.get(key)
        if value:
            parts.append(f"{text} {value} 个")
    if parts:
        return " · ".join(parts)
    # Unknown shape: show readable key count instead of Python dict syntax.
    return f"{len(dataset)} 项数据" if dataset else ""


class SkillDocDialog(QDialog):
    def __init__(self, title: str, content: str, meta: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"技能文档 · {title}")
        self.resize(900, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(label(title, "h2"))
        if meta:
            top.addWidget(label(meta, "small"))
        top.addStretch(1)
        close_btn = make_button("关闭", "secondary", size="sm")
        close_btn.clicked.connect(self.accept)
        top.addWidget(close_btn)
        lay.addLayout(top)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setProperty("role", "mono")
        view.setPlainText(content)
        lay.addWidget(view, 1)


class SkillsPage(QWidget):
    def __init__(self, container: Any, ctx: Any):
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._token = 0
        self._loaded = False
        self._overview: dict[str, Any] = {}
        self._skills: list[dict[str, Any]] = []
        self._selected_id = ""
        self._skill: dict[str, Any] | None = None
        self._detail_token = 0
        self._verify_cache: dict[str, dict[str, Any]] = {}
        self._search_cache: dict[str, dict[str, Any]] = {}
        self._busy = False

        self.setObjectName("pageRoot")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- left list panel
        left = QWidget()
        left.setObjectName("pageRoot")
        left.setFixedWidth(286)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(22, 18, 6, 18)
        ll.setSpacing(12)
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        title_row.addWidget(label("技能管理", "h2"))
        self.count_badge = badge("0 个", "gray")
        title_row.addWidget(self.count_badge)
        title_row.addStretch(1)
        ll.addLayout(title_row)
        ll.addWidget(label("从项目技能注册表读取、校验并搜索技能规范与文档。", "small", wrap=True))
        self.list_widget = QListWidget()
        self.list_widget.setWordWrap(True)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setMinimumWidth(0)
        self.list_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.list_widget.currentRowChanged.connect(self._row_changed)
        ll.addWidget(self.list_widget, 1)
        outer.addWidget(left)

        # ---- right detail
        self.detail = ScrollPage(margins=(12, 18, 22, 28))
        outer.addWidget(self.detail, 1)

    # ------------------------------------------------------------------ data
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def reload(self, quiet: bool = False, focus_id: str | None = None) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.detail.loading("正在加载技能注册表…")

        def _ok(data: Any) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._overview = data
            self._skills = data.get("skills") or []
            if focus_id:
                self._selected_id = focus_id
            if not any(str(s.get("id")) == self._selected_id for s in self._skills):
                self._selected_id = str(self._skills[0].get("id")) if self._skills else ""
            self.count_badge.setText(f"{data.get('enabled', 0)}/{data.get('total', len(self._skills))} 启用")
            # Populate list
            self.list_widget.blockSignals(True)
            self.list_widget.clear()
            target_row = 0
            for idx, s in enumerate(self._skills):
                name = str(s.get("display_name_zh") or s.get("name") or s.get("id"))
                state = "启用" if s.get("enabled") and s.get("available") else ("未启用" if s.get("available") else "不可用")
                item = QListWidgetItem(f"{name}\n{s.get('id')} · v{s.get('version', '—')} · {state}")
                item.setData(Qt.ItemDataRole.UserRole, str(s.get("id") or ""))
                self.list_widget.addItem(item)
                if str(s.get("id")) == self._selected_id:
                    target_row = idx
            self.list_widget.blockSignals(False)
            if self._skills:
                self.list_widget.setCurrentRow(target_row)
                self._selected_id = str(self._skills[target_row].get("id") or "")
                self._load_detail(self._selected_id)
            else:
                self.detail.clear()
                self.detail.empty("没有已注册的技能", "请检查 skills/registry.json 是否存在且格式有效。")
                self.detail.add_stretch()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.detail.error(message, retry=lambda: self.reload(quiet=False))

        run_task(lambda: self.container.skills.overview(), on_ok=_ok, on_err=_err)

    def _row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._skills):
            return
        item = self.list_widget.item(row)
        sid = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if not sid or sid == self._selected_id:
            return
        self._selected_id = sid
        self._load_detail(sid)

    def _load_detail(self, skill_id: str) -> None:
        self._detail_token += 1
        token = self._detail_token
        self.detail.loading("正在读取技能详情…")

        def _ok(data: Any) -> None:
            if token != self._detail_token:
                return
            self._skill = data
            self._render_detail(data)

        def _err(message: str) -> None:
            if token != self._detail_token:
                return
            self.detail.error(message, retry=lambda: self._load_detail(skill_id))

        run_task(lambda: self.container.skills.get_skill(skill_id), on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------------ detail render
    @staticmethod
    def _badge_row(caption: str, items: list[str], tone: str) -> QWidget:
        """Caption + wrapping badges (FlowLayout) so long lists never widen the page."""

        host = QWidget()
        outer = QVBoxLayout(host)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        outer.addWidget(label(caption, "small"))
        flow_host = QWidget()
        flow = FlowLayout(flow_host, margin=0, h_spacing=6, v_spacing=6)
        for item in items:
            if item:
                flow.addWidget(badge(item, tone))
        outer.addWidget(flow_host)
        return host

    def _render_detail(self, skill: dict[str, Any]) -> None:
        scrollbar = self.detail.scroll.verticalScrollBar()
        old_value = scrollbar.value()
        self.detail.clear()
        sid = str(skill.get("id") or "")

        # ---- header
        head = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label(str(skill.get("display_name_zh") or skill.get("name") or sid), "h1"))
        top.addWidget(badge(f"v{skill.get('version', '—')}", "gray"))
        top.addWidget(badge("已启用" if skill.get("enabled") else "已停用", "green" if skill.get("enabled") else "gray"))
        top.addWidget(badge("可用" if skill.get("available") else "文件缺失", "blue" if skill.get("available") else "red"))
        top.addStretch(1)
        head.layout.addLayout(top)
        head.layout.addWidget(label(f"{skill.get('name') or sid} · {skill.get('description') or ''}", "muted", wrap=True))

        if skill.get("applied_to"):
            head.layout.addWidget(self._badge_row("已应用于", [str(item) for item in skill.get("applied_to") or []], "blue"))
        if skill.get("tags"):
            head.layout.addWidget(self._badge_row("标签", [str(item) for item in skill.get("tags") or []], "gray"))

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addStretch(1)
        dir_path = str(skill.get("dir") or "")
        open_btn = make_button("打开目录", "ghost", size="sm")
        open_btn.setEnabled(bool(dir_path) and Path(dir_path).exists())
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(dir_path)))
        actions.addWidget(open_btn)
        verify_btn = make_button("校验完整性", "secondary", size="sm")
        verify_btn.clicked.connect(self._verify)
        actions.addWidget(verify_btn)
        if skill.get("enabled"):
            toggle_btn = make_button("停用技能", "danger", size="sm")
        else:
            toggle_btn = make_button("启用技能", "primary", size="sm")
        toggle_btn.setEnabled(not self._busy)
        toggle_btn.clicked.connect(self._toggle)
        actions.addWidget(toggle_btn)
        head.layout.addLayout(actions)
        self.detail.body.addWidget(head)

        # ---- verify card
        vc = Card()
        vc.layout.addWidget(card_title("完整性与来源"))
        result = self._verify_cache.get(sid)
        if result:
            if result.get("ok"):
                vc.layout.addWidget(label(f"✓ 校验通过 · 文件 {result.get('file_count', '—')}/{result.get('expected_file_count', '—')} 完整", "ok", wrap=True))
            else:
                vc.layout.addWidget(label(f"✕ 校验未通过：{result.get('error') or '文件内容与清单不一致'}", "error", wrap=True))
            for issue in result.get("issues") or []:
                vc.layout.addWidget(label(f"· {issue}", "warn", wrap=True))
        integrity = skill.get("integrity") or {}
        source = skill.get("source") or {}
        dataset = skill.get("dataset") or {}
        pairs = [
            ("上游 Commit", str(integrity.get("upstream_commit") or "—")),
            ("许可证", str(integrity.get("license") or source.get("license") or "—")),
            ("文件数量", str(integrity.get("file_count") or "—")),
            ("SHA256 前缀", str(integrity.get("sha256_prefix") or "—")),
            ("来源仓库", str(source.get("repository") or "—")),
            ("作者 / 主页", f"{source.get('author') or '—'} · {source.get('homepage') or '—'}"),
        ]
        if dataset:
            pairs.append(("数据集", dataset_summary(dataset) or "—"))
        vc.layout.addWidget(info_grid(pairs, columns=2))
        self.detail.body.addWidget(vc)

        # ---- docs card
        dc = Card()
        dc.layout.addWidget(card_title("技能文档"))
        docs = skill.get("docs") or []
        if not docs:
            dc.layout.addWidget(label("该技能没有可读文档。", "muted"))
        for doc in docs:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label(str(doc.get("title") or doc.get("id")), "h3"))
            row.addWidget(badge(str(doc.get("category") or doc.get("id") or "doc"), "gray"))
            if not doc.get("exists"):
                row.addWidget(badge("文件缺失", "red"))
            row.addStretch(1)
            btn = make_button("查看文档", "secondary", size="sm")
            btn.setEnabled(bool(doc.get("exists")))
            btn.clicked.connect(lambda _=False, did=str(doc.get("id")): self._open_doc(did))
            row.addWidget(btn)
            dc.layout.addLayout(row)
            sub = str(doc.get("path") or "")
            if sub:
                dc.layout.addWidget(label(sub, "small", wrap=True))
        self.detail.body.addWidget(dc)

        # ---- search card
        sc = Card()
        sc.layout.addWidget(card_title("技能检索"))
        sc.layout.addWidget(label("调用该技能自带的搜索脚本，按领域与技术栈检索设计规范、配色、字体、组件与 UX 规则。", "muted", wrap=True))
        srow = QHBoxLayout()
        srow.setSpacing(6)
        self._query_edit = QLineEdit()
        self._query_edit.setPlaceholderText("例如：dashboard dark mode table，或：医疗预约 移动端")
        self._query_edit.returnPressed.connect(self._search)
        srow.addWidget(self._query_edit, 1)
        self._domain_combo = QComboBox()
        self._domain_combo.addItem("全部领域", "")
        self._stack_combo = QComboBox()
        self._stack_combo.addItem("全部技术栈", "")
        search_meta = skill.get("search") or {}
        for d in search_meta.get("domains") or []:
            self._domain_combo.addItem(str(d), str(d))
        for st in search_meta.get("stacks") or []:
            self._stack_combo.addItem(str(st), str(st))
        self._domain_combo.setFixedWidth(140)
        self._stack_combo.setFixedWidth(150)
        srow.addWidget(self._domain_combo)
        srow.addWidget(self._stack_combo)
        search_btn = make_button("搜索", "primary", size="sm")
        search_btn.setEnabled(bool(skill.get("enabled")) and bool(skill.get("search_available")))
        if not skill.get("enabled"):
            search_btn.setToolTip("请先启用技能")
        elif not skill.get("search_available"):
            search_btn.setToolTip("该技能未提供可搜索的资料库")
        search_btn.clicked.connect(self._search)
        srow.addWidget(search_btn)
        sc.layout.addLayout(srow)

        out_holder = QWidget()
        self._search_slot = QVBoxLayout(out_holder)
        self._search_slot.setContentsMargins(0, 4, 0, 0)
        self._search_slot.setSpacing(6)
        sc.layout.addWidget(out_holder)
        self.detail.body.addWidget(sc)

        # ---- source card
        if source:
            src = Card()
            src.layout.addWidget(card_title("技能注册信息"))
            src.layout.addWidget(
                info_grid(
                    [
                        ("技能 ID", sid),
                        ("注册表", str(self._overview.get("registry_file") or "—")),
                        ("目录", dir_path or "—"),
                        ("文档数", str(len(docs))),
                    ],
                    columns=2,
                )
            )
            self.detail.body.addWidget(src)

        self.detail.add_stretch()
        self._render_search_result(sid)
        if old_value:
            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    # ------------------------------------------------------------------ actions
    def _toggle(self) -> None:
        if self._skill is None or self._busy:
            return
        sid = str(self._skill.get("id"))
        enable = not bool(self._skill.get("enabled"))
        self._busy = True

        def _ok(_data: Any) -> None:
            self._busy = False
            self.ctx.toast(f"已{'启用' if enable else '停用'}技能 {sid}", "success")
            self.reload(quiet=True, focus_id=sid)

        def _err(message: str) -> None:
            self._busy = False
            self.ctx.toast(f"操作失败：{message}", "error", 3200)

        run_task(lambda: self.container.skills.set_enabled(sid, enable), on_ok=_ok, on_err=_err)

    def _verify(self) -> None:
        if self._skill is None:
            return
        sid = str(self._skill.get("id"))
        self.ctx.toast("正在校验技能文件完整性…", "info", 1400)

        def _ok(result: Any) -> None:
            self._verify_cache[sid] = result if isinstance(result, dict) else {}
            if self._skill and str(self._skill.get("id")) == sid:
                self._render_detail(self._skill)
            ok = bool(result.get("ok")) if isinstance(result, dict) else False
            self.ctx.toast("校验通过" if ok else "校验发现问题，请查看详情", "success" if ok else "warn", 2400)

        def _err(message: str) -> None:
            self.ctx.toast(f"校验失败：{message}", "error", 3200)

        run_task(lambda: self.container.skills.verify(sid), on_ok=_ok, on_err=_err)

    def _open_doc(self, doc_id: str) -> None:
        if self._skill is None:
            return
        sid = str(self._skill.get("id"))
        skill_name = str(self._skill.get("display_name_zh") or self._skill.get("name") or sid)
        self.ctx.toast("正在读取文档…", "info", 1200)

        def _ok(data: Any) -> None:
            title = str(data.get("title") or doc_id)
            content = str(data.get("content") or "")
            size = data.get("size") or len(content.encode("utf-8"))
            lines = data.get("lines") or content.count("\n") + 1
            meta = f"{skill_name} · {size} 字节 · {lines} 行"
            SkillDocDialog(title, content, meta, parent=self).exec()

        def _err(message: str) -> None:
            self.ctx.toast(f"读取文档失败：{message}", "error", 3200)

        run_task(lambda: self.container.skills.read_doc(sid, doc_id), on_ok=_ok, on_err=_err)

    def _search(self) -> None:
        if self._skill is None:
            return
        query = self._query_edit.text().strip() if hasattr(self, "_query_edit") else ""
        if not query:
            self.ctx.toast("请输入检索关键词", "warn", 1600)
            return
        sid = str(self._skill.get("id"))
        domain = str(self._domain_combo.currentData() or "") or None
        stack = str(self._stack_combo.currentData() or "") or None
        self._search_cache[sid] = {"pending": True, "query": query}
        self._render_search_result(sid)

        def _ok(result: Any) -> None:
            data = result if isinstance(result, dict) else {"ok": False, "output": str(result)}
            data["query"] = query
            self._search_cache[sid] = data
            if self._skill and str(self._skill.get("id")) == sid:
                self._render_search_result(sid)

        def _err(message: str) -> None:
            self._search_cache[sid] = {"ok": False, "error": message, "query": query}
            if self._skill and str(self._skill.get("id")) == sid:
                self._render_search_result(sid)

        run_task(
            lambda: self.container.skills.search(sid, query, domain=domain, stack=stack, max_results=6),
            on_ok=_ok,
            on_err=_err,
        )

    def _render_search_result(self, skill_id: str) -> None:
        slot = getattr(self, "_search_slot", None)
        if slot is None:
            return
        clear_layout(slot)
        data = self._search_cache.get(skill_id)
        if not data:
            slot.addWidget(label("输入关键词后点击搜索，结果会显示在这里。", "muted"))
            return
        if data.get("pending"):
            slot.addWidget(label(f"正在检索「{data.get('query', '')}」…", "muted"))
            return
        if not data.get("ok"):
            slot.addWidget(label(f"检索失败：{data.get('error') or data.get('output') or '未知错误'}", "error", wrap=True, selectable=True))
            return
        meta_bits = [f"关键词：{data.get('query', '')}"]
        if data.get("elapsed_ms") is not None:
            meta_bits.append(f"耗时 {data.get('elapsed_ms')} ms")
        slot.addWidget(label(" · ".join(meta_bits), "small"))
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setProperty("role", "mono")
        view.setPlainText(str(data.get("output") or "（无结果）"))
        view.setFixedHeight(240)
        slot.addWidget(view)