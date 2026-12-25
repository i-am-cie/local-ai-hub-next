"""System diagnostics page: health report, hints and backup / restore entry."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from ...lifecycle.services.backup import BackupError, BackupService
from ...lifecycle.services.diagnostics import DiagnosticsService
from ..widgets import Card, ScrollPage, badge, copy_to_clipboard, label, make_button
from ..workers import run_task

_STATUS_TONE = {
    "ok": ("正常", "green"),
    "warn": ("需注意", "amber"),
    "error": ("异常", "red"),
    "info": ("信息", "gray"),
}
_OVERALL_TONE = {
    "ok": ("系统正常", "green"),
    "warn": ("需要注意", "amber"),
    "error": ("存在阻塞", "red"),
}


class DiagnosticsPage(ScrollPage):
    """Show the structured health report and expose backup export / safe import."""

    def __init__(self, container: Any, ctx: Any) -> None:
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._diagnostics = DiagnosticsService(container)
        self._backup = BackupService(container.paths, container.settings, container.store, container=container)
        self._report: dict[str, Any] | None = None
        self._storage_usage: dict[str, Any] | None = None
        self._clean_keys: set[str] = set()
        self._token = 0
        self._loaded = False

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self.reload(quiet=self._loaded)

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在进行系统体检…")

        def _work() -> dict[str, Any]:
            report = self.refresh_report()
            self._refresh_storage_usage()
            return report

        def _ok(report: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._loaded = True
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self.error(message, retry=lambda: self.reload(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- services
    def refresh_report(self, quick: bool = False) -> dict[str, Any]:
        report = self._diagnostics.run(quick=quick)
        self._report = report
        return report

    def export_bundle_to(self, path: Path | str, redact: bool = True) -> Path:
        return self._backup.export_to_file(path, redact=redact)

    def preview_import_json(self, data: dict[str, Any]) -> dict[str, Any]:
        return self._backup.preview_import(data)

    def apply_import_json(self, data: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
        return self._backup.import_bundle(data, dry_run=dry_run)

    # ------------------------------------------------------------- storage
    def _storage_service(self) -> Any:
        return getattr(self.container, "storage", None)

    def _refresh_storage_usage(self) -> None:
        service = self._storage_service()
        if service is None:
            return
        try:
            self._storage_usage = service.usage(force=True)
        except Exception as exc:  # noqa: BLE001
            self._storage_usage = {"categories": [], "error": str(exc)}

    @staticmethod
    def _fmt_bytes(value: Any) -> str:
        try:
            size = float(value or 0)
        except (TypeError, ValueError):
            return "—"
        if size <= 0:
            return "—"
        if size >= 1024**3:
            return f"{size / 1024**3:.1f} GB"
        if size >= 1024**2:
            return f"{size / 1024**2:.1f} MB"
        return f"{size / 1024:.0f} KB"

    def _storage_card(self) -> Card:
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("存储占用", "h2"))
        top.addStretch(1)
        refresh_btn = make_button("刷新", "ghost", size="sm", icon_name="refresh")
        refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        top.addWidget(refresh_btn)
        clean_btn = make_button("清理所选", "secondary", size="sm", icon_name="deploy")
        clean_btn.clicked.connect(self._clean_storage_preview)
        top.addWidget(clean_btn)
        card.box.addLayout(top)
        card.box.addWidget(label("模型 / 产物 / 漫剧受保护，仅可清理临时文件、旧日志与更新残留。", "muted", wrap=True))

        usage = self._storage_usage or {}
        categories = usage.get("categories") or []
        if usage.get("error"):
            card.box.addWidget(label(f"存储统计失败：{usage['error']}", "small", wrap=True))
        elif not categories:
            card.box.addWidget(label("暂无存储分类数据。", "muted"))
        else:
            for category in categories:
                card.box.addWidget(self._storage_row(category))
        total = self._fmt_bytes(usage.get("total_bytes"))
        card.box.addWidget(label(f"合计占用：{total}", "small"))
        return card

    def _storage_row(self, category: dict[str, Any]) -> QWidget:
        row = QHBoxLayout()
        safe = bool(category.get("safe_to_clean"))
        check = QCheckBox()
        check.setEnabled(safe)
        check.setChecked(category["key"] in self._clean_keys)
        check.stateChanged.connect(
            lambda _state, key=category["key"], c=check: self._on_clean_toggle(key, c.isChecked())
        )
        row.addWidget(check)
        meta = QVBoxLayout()
        meta.setSpacing(2)
        title = f"{category.get('label') or category['key']} · {self._fmt_bytes(category.get('bytes'))}"
        if safe:
            title += f" · 可清理 {self._fmt_bytes(category.get('cleanable_bytes'))}"
        meta.addWidget(label(title, "small"))
        detail = str(category.get("detail") or "")
        path = str(category.get("path") or "")
        if detail:
            meta.addWidget(label(detail, "muted"))
        if path:
            meta.addWidget(label(path, "mono", wrap=True, selectable=True))
        row.addLayout(meta, 1)
        if not safe:
            row.addWidget(badge("受保护", "gray"))
        holder = QWidget()
        holder.setLayout(row)
        return holder

    def _on_clean_toggle(self, key: str, checked: bool) -> None:
        if checked:
            self._clean_keys.add(key)
        else:
            self._clean_keys.discard(key)

    def _clean_storage_preview(self) -> None:
        service = self._storage_service()
        if service is None:
            self.ctx.toast("存储服务不可用", "warn", 2400)
            return
        if not self._clean_keys:
            self.ctx.toast("请先勾选可清理的分类", "warn", 2400)
            return
        try:
            preview = service.clean(sorted(self._clean_keys), dry_run=True)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"清理预览失败：{exc}", "error", 3600)
            return
        freed = self._fmt_bytes(preview.get("freed_bytes"))
        files = int(preview.get("removed_files") or 0)
        skipped = preview.get("skipped") or []
        lines = [f"预计释放 {freed} · 清理 {files} 个文件"]
        for item in preview.get("items") or []:
            lines.append(f"· {item.get('label')}：{item.get('file_count')} 个文件")
        for skip in skipped:
            lines.append(f"跳过：{skip.get('key')}（{skip.get('reason')}）")
        if not self.ctx.confirm("清理存储残留", "\n".join(lines), "确认清理"):
            return
        self._run_storage_clean()

    def _run_storage_clean(self) -> None:
        service = self._storage_service()
        if service is None:
            return
        keys = sorted(self._clean_keys)

        def _work() -> dict[str, Any]:
            return service.clean(keys, dry_run=False)

        def _ok(result: dict[str, Any]) -> None:
            freed = self._fmt_bytes(result.get("freed_bytes"))
            self._clean_keys.clear()
            self.reload(quiet=True)
            self.ctx.toast(f"清理完成，释放 {freed}（{result.get('removed_files', 0)} 个文件）", "success", 3200)

        def _err(message: str) -> None:
            self.ctx.toast(f"清理失败：{message}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- diagnostic pack
    def _export_diagnostic_pack(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        default = Path.home() / f"diagnostics-{stamp}.zip"
        filename, _ = QFileDialog.getSaveFileName(self, "导出诊断包", str(default), "ZIP 压缩包 (*.zip)")
        if not filename:
            return
        try:
            self._diagnostics.export_bundle_zip(Path(filename))
            self.ctx.toast(f"已导出诊断包：{Path(filename).name}", "success", 2400)
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"诊断包导出失败：{exc}", "error", 3600)

    # ------------------------------------------------------------- data migration
    def _migration_card(self) -> Card:
        card = Card()
        card.box.addWidget(label("数据目录迁移", "h2"))
        card.box.addWidget(
            label(
                "把当前数据目录（设置、数据库、漫剧与产物）复制到新位置并校验；安装版重启后自动改用新目录，旧目录保留不删。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.addStretch(1)
        migrate_btn = make_button("迁移数据目录…", "secondary", size="sm", icon_name="folder")
        migrate_btn.clicked.connect(self._migrate_data_dir)
        row.addWidget(migrate_btn)
        card.box.addLayout(row)
        return card

    def _migrate_data_dir(self) -> None:
        source = Path(self.container.paths.data_dir)
        target_str = QFileDialog.getExistingDirectory(self, "选择新的数据目录位置", str(source.parent))
        if not target_str:
            return
        target = Path(target_str)
        try:
            size = self._fmt_bytes(
                sum(path.stat().st_size for path in source.rglob("*") if path.is_file() and not path.is_symlink())
            )
        except OSError:
            size = "—"
        lines = [f"源目录：{source}", f"新目录：{target}", f"数据大小：{size}"]
        if not self.ctx.confirm(
            "迁移数据目录",
            "\n".join(lines) + "\n\n迁移完成后需关闭并重新打开应用；安装版会自动改用新目录，旧目录保留可手动删除。",
            "继续迁移",
        ):
            return

        def _work(progress: list[str]) -> dict[str, Any]:
            return self._diagnostics.migrate_data_dir(target, progress_cb=lambda msg: progress.append(msg))

        state: dict[str, Any] = {"progress": []}

        def _ok(result: dict[str, Any]) -> None:
            if result.get("switch_applied"):
                message = (
                    f"迁移完成：复制 {result.get('copied_files', 0)} 个文件；"
                    "重启应用后将自动使用新目录，旧目录保留可手动删除。"
                )
            else:
                message = (
                    f"迁移完成：复制 {result.get('copied_files', 0)} 个文件；"
                    "请按迁移指针提示用 LAH_DATA_DIR / --data-dir 指向新目录。"
                )
            self.ctx.toast(message, "success", 5600)

        def _err(message: str) -> None:
            self.ctx.toast(f"迁移失败，旧数据未受影响：{message}", "error", 4200)

        run_task(lambda: _work(state["progress"]), on_ok=_ok, on_err=_err)

    # --------------------------------------------------------------- render
    def _render(self) -> None:
        report = self._report or {}
        scrollbar = self.scroll_area.verticalScrollBar()
        old_value = scrollbar.value()
        self.clear()

        overall = str(report.get("overall") or "info")
        counts = report.get("counts") or {}
        overall_text, overall_tone = _OVERALL_TONE.get(overall, (overall, "gray"))

        head = Card()
        top = QHBoxLayout()
        top.addWidget(label("系统体检", "h2"))
        top.addWidget(badge(overall_text, overall_tone))
        top.addWidget(badge(f"正常 {counts.get('ok', 0)}", "green"))
        top.addWidget(badge(f"警告 {counts.get('warn', 0)}", "amber"))
        top.addWidget(badge(f"异常 {counts.get('error', 0)}", "red"))
        top.addStretch(1)
        refresh_btn = make_button("重新体检", "primary", size="sm", icon_name="refresh")
        refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        top.addWidget(refresh_btn)
        copy_btn = make_button("复制 JSON", "ghost", size="sm", icon_name="copy")
        copy_btn.clicked.connect(self._copy_report_json)
        top.addWidget(copy_btn)
        report_btn = make_button("导出报告", "ghost", size="sm", icon_name="export")
        report_btn.clicked.connect(self._export_report_dialog)
        top.addWidget(report_btn)
        pack_btn = make_button("导出诊断包 (zip)", "ghost", size="sm", icon_name="export")
        pack_btn.clicked.connect(self._export_diagnostic_pack)
        top.addWidget(pack_btn)
        logs_btn = make_button("打开日志目录", "ghost", size="sm", icon_name="folder")
        logs_btn.clicked.connect(self._open_logs_dir)
        top.addWidget(logs_btn)
        head.box.addLayout(top)
        head.box.addWidget(
            label(
                "逐项检查硬件、运行时、外部依赖、端口、配置完整性、日志与失败部署；每个问题都附可执行修复建议。",
                "muted",
                wrap=True,
            )
        )
        self.body.addWidget(head)

        grouped: dict[str, list[dict[str, Any]]] = {}
        for check in report.get("checks") or []:
            category = str(check.get("category") or "其他")
            grouped.setdefault(category, []).append(check)
        for category, checks in grouped.items():
            self.body.addWidget(label(category, "h3"))
            for check in checks:
                self.body.addWidget(self._check_card(check))

        self.body.addWidget(self._storage_card())
        self.body.addWidget(self._backup_card())
        self.body.addWidget(self._migration_card())
        self.add_stretch()
        if old_value:
            from PySide6.QtCore import QTimer

            QTimer.singleShot(0, lambda: scrollbar.setValue(min(old_value, scrollbar.maximum())))

    def _check_card(self, check: dict[str, Any]) -> Card:
        status = str(check.get("status") or "info")
        status_text, tone = _STATUS_TONE.get(status, (status, "gray"))
        card = Card(flat=True, margins=(14, 10, 14, 10), spacing=4)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label(str(check.get("title") or "—"), "h3"))
        row.addStretch(1)
        row.addWidget(badge(status_text, tone))
        card.box.addLayout(row)
        card.box.addWidget(label(str(check.get("summary") or ""), "small", wrap=True))
        detail = str(check.get("detail") or "")
        if detail:
            card.box.addWidget(label(detail, "mono", wrap=True, selectable=True))
        hint = str(check.get("hint") or "")
        if hint:
            card.box.addWidget(label(f"建议：{hint}", "muted", wrap=True))
        return card

    def _backup_card(self) -> Card:
        card = Card()
        card.box.addWidget(label("配置与模型登记备份", "h2"))
        card.box.addWidget(
            label(
                "导出设置与模型登记（默认脱敏：密钥替换为占位符、路径只留文件名）。"
                "导入为合并恢复：按登记编号更新，不会删除现有记录；写入前自动快照当前配置与数据库。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(8)
        export_btn = make_button("导出配置备份（脱敏）", "secondary", size="sm", icon_name="export")
        export_btn.clicked.connect(self._export_backup_dialog)
        row.addWidget(export_btn)
        import_btn = make_button("预览并导入恢复", "secondary", size="sm", icon_name="deploy")
        import_btn.clicked.connect(self._import_backup_dialog)
        row.addWidget(import_btn)
        row.addStretch(1)
        card.box.addLayout(row)

        backups_dir = Path(self._backup.paths.data_dir) / "backups"
        card.box.addWidget(label(f"备份目录：{backups_dir}", "small", wrap=True, selectable=True))
        last_backup = self._backup.last_backup_at()
        if last_backup:
            card.box.addWidget(label(f"上次备份：{last_backup}", "small"))
            hint = self._backup_hint(last_backup)
            if hint:
                card.box.addWidget(label(hint, "amber", wrap=True))
        else:
            card.box.addWidget(label("还没有备份过，建议导出一次配置备份。", "amber", wrap=True))
        recent = self._recent_backups(backups_dir)
        if recent:
            for entry in recent:
                card.box.addWidget(label(f"· {entry['name']}（{entry['file_count']} 个文件）", "small"))
        else:
            card.box.addWidget(label("暂无历史恢复快照。", "muted"))
        return card

    @staticmethod
    def _backup_hint(last_backup: str) -> str:
        try:
            parsed = datetime.fromisoformat(last_backup.replace("Z", "+00:00"))
            age_days = (datetime.now(parsed.tzinfo) - parsed).days
        except (ValueError, TypeError):
            return ""
        if age_days >= 14:
            return "已超过 14 天未备份，建议现在导出一次配置备份。"
        return ""

    # ------------------------------------------------------------- actions
    def _copy_report_json(self) -> None:
        if self._report is None:
            self.ctx.toast("体检报告尚未生成", "warn", 2000)
            return
        copy_to_clipboard(json.dumps(self._report, ensure_ascii=False, indent=2))
        self.ctx.toast("已复制体检报告 JSON", "success", 2000)

    def _export_report_dialog(self) -> None:
        if self._report is None:
            self.ctx.toast("请先完成一次体检", "warn", 2000)
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        default = Path.home() / f"local-ai-hub-diagnostics-{stamp}.json"
        filename, _ = QFileDialog.getSaveFileName(self, "导出体检报告", str(default), "JSON 文件 (*.json)")
        if not filename:
            return
        try:
            Path(filename).write_text(json.dumps(self._report, ensure_ascii=False, indent=2), encoding="utf-8")
            self.ctx.toast(f"已导出体检报告：{Path(filename).name}", "success", 2400)
        except OSError as exc:
            self.ctx.toast(f"导出失败：{exc}", "error", 3600)

    def _export_backup_dialog(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        default = Path.home() / f"local-ai-hub-backup-{stamp}.json"
        filename, _ = QFileDialog.getSaveFileName(self, "导出配置备份", str(default), "JSON 文件 (*.json)")
        if not filename:
            return
        try:
            written = self.export_bundle_to(Path(filename), redact=True)
            self.ctx.toast(f"已导出脱敏备份：{written.name}", "success", 2400)
        except Exception as exc:  # noqa: BLE001 - surface io / serialization failures
            self.ctx.toast(f"备份导出失败：{exc}", "error", 3600)

    def _import_backup_dialog(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "选择备份 JSON 文件", "", "JSON 文件 (*.json)")
        if not filename:
            return
        try:
            data = json.loads(Path(filename).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.ctx.toast(f"备份文件读取失败：{exc}", "error", 3600)
            return
        try:
            preview = self.preview_import_json(data)
        except BackupError as exc:
            self.ctx.toast(f"备份无效，未改动现有数据：{exc}", "error", 4200)
            return
        changes = preview["changes"]
        lines = [
            f"将恢复配置段：{', '.join(changes['settings_sections']) or '无'}",
            f"新增模型登记：{len(changes['records_added'])} 个",
            f"更新模型登记：{len(changes['records_updated'])} 个",
        ]
        for warning in preview.get("warnings") or []:
            lines.append(f"提示：{warning}")
        if not self.ctx.confirm("导入恢复配置备份", "\n".join(lines), "确认导入"):
            return
        try:
            result = self.apply_import_json(data, dry_run=False)
            imported = result["imported"]
            self.ctx.toast(
                f"导入完成：配置 {len(imported['settings_sections'])} 段，"
                f"新增 {imported['records_added']} 个，更新 {imported['records_updated']} 个",
                "success",
                3200,
            )
            self.reload(quiet=True)
        except BackupError as exc:
            self.ctx.toast(f"导入失败，现有数据未被改动：{exc}", "error", 4200)

    def _open_logs_dir(self) -> None:
        logs_dir = Path(self.container.paths.logs_dir)
        target = logs_dir if logs_dir.exists() else logs_dir.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    @staticmethod
    def _recent_backups(backups_dir: Path) -> list[dict[str, Any]]:
        if not backups_dir.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for child in backups_dir.iterdir():
            if not child.is_dir():
                continue
            entries.append({"name": child.name, "file_count": len(list(child.iterdir()))})
        entries.sort(key=lambda item: item["name"], reverse=True)
        return entries[:5]
