"""Modal dialogs shared by desktop pages (model details, deployment details)."""

from __future__ import annotations

import json
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..benchmark import credibility_for_model, hardware_fingerprint, latest_benchmark, load_benchmarks, model_specs

from . import motion
from .widgets import (
    Badge,
    Card,
    ProgressBar,
    RUNTIME_LABEL,
    badge,
    card_title,
    clear_layout,
    esc,
    fit_meta,
    fmt_gb,
    fmt_time,
    hline,
    info_grid,
    label,
    make_button,
    model_source_key,
    model_source_meta,
    status_meta,
)
from .theme import COLORS


class ModelDetailDialog(QDialog):
    def __init__(
        self,
        container: Any,
        model: dict[str, Any],
        fit: dict[str, Any] | None = None,
        deployed: dict[str, Any] | None = None,
        on_deploy: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._model = model
        self._on_deploy = on_deploy
        self.setWindowTitle(f"模型详情 · {model.get('name', model.get('id', ''))}")
        self.resize(760, 700)
        self.setMinimumSize(640, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("scrollBody")
        body = QVBoxLayout(inner)
        body.setContentsMargins(22, 18, 22, 16)
        body.setSpacing(12)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        # Header
        head = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(label(str(model.get("name") or model.get("id") or ""), "h1"))
        f_label, f_tone = fit_meta(fit)
        name_row.addWidget(badge(f_label, f_tone))
        name_row.addStretch(1)
        title_col.addLayout(name_row)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(badge(str(model.get("id") or ""), "gray"))
        cat = model.get("category") or ""
        meta_row.addWidget(
            badge(
                {"text": "文本生成", "image": "图像生成", "video": "视频生成", "3d": "3D 生成"}.get(cat, cat),
                {"text": "blue", "image": "green", "video": "amber", "3d": "gray"}.get(cat, "gray"),
            )
        )
        meta_row.addWidget(
            badge(RUNTIME_LABEL.get(str(model.get("runtime") or ""), str(model.get("runtime") or "—")), "gray")
        )
        src_label, src_tone = model_source_meta(model)
        meta_row.addWidget(badge(src_label, src_tone))
        if deployed:
            st, tone = status_meta(deployed.get("status"))
            meta_row.addWidget(badge(f"已部署 · {st}", tone))
            if deployed.get("install_path"):
                meta_row.addWidget(badge(str(deployed.get("install_path")), "gray"))
        meta_row.addStretch(1)
        title_col.addLayout(meta_row)
        head.addLayout(title_col, 1)
        body.addLayout(head)

        desc = str(model.get("description") or "")
        if desc:
            body.addWidget(label(desc, "muted", wrap=True))
        if model_source_key(model) == "community":
            body.addWidget(
                label(
                    "⚠ 社区无审查（abliterated）模型：内容限制低于官方模型，请遵守适用法律法规并自行评估输出风险。",
                    "warn",
                    wrap=True,
                )
            )

        if fit:
            fc = Card(flat=True)
            top = QHBoxLayout()
            top.addWidget(label("硬件适配评估", "h3"))
            top.addStretch(1)
            if fit.get("score") is not None:
                top.addWidget(badge(f"评分 {fit.get('score')}", "gray"))
            fc.layout.addLayout(top)
            for reason in fit.get("reasons") or []:
                fc.layout.addWidget(label(f"· {reason}", "muted", wrap=True))
            for warning in fit.get("warnings") or []:
                fc.layout.addWidget(label(f"⚠ {warning}", "warn", wrap=True))
            if not fit.get("reasons") and not fit.get("warnings"):
                fc.layout.addWidget(label("暂无额外说明", "muted"))
            body.addWidget(fc)

        # Credibility & local measurement data
        record: dict[str, Any] | None = None
        hw_snapshot: dict[str, Any] = {}
        try:
            if container is not None and hasattr(container, "paths") and hasattr(container, "snapshot"):
                hw_snapshot = container.snapshot().to_dict()
                records = load_benchmarks(container.paths.data_dir / "benchmarks.json")
                record = latest_benchmark(records, str(model.get("id") or ""), hardware_fingerprint(hw_snapshot))
        except Exception:  # noqa: BLE001 - detail dialog stays usable without telemetry
            record = None
        credibility = credibility_for_model(model, hw_snapshot, record)
        cred_card = Card(flat=True)
        cred_head = QHBoxLayout()
        cred_head.addWidget(label("适配可信度与数据来源", "h3"), 1)
        cred_tone = "green" if not credibility.get("estimated") else "gray"
        cred_head.addWidget(badge(str(credibility.get("confidence_label") or "可信度：低（理论估算）"), cred_tone))
        cred_card.layout.addLayout(cred_head)
        cred_rows = [
            ("适配结论", str(credibility.get("conclusion_label") or "适配结论：理论估算，未在本机验证")),
            ("数据时间", str(credibility.get("data_time") or "—")),
            ("测试硬件", str(credibility.get("hardware_summary") or "—")),
            ("测试模式", str(credibility.get("test_mode") or "—")),
        ]
        for key, value in cred_rows:
            row = QHBoxLayout()
            row.addWidget(label(key, "small"))
            row.addWidget(label(value, "monoMuted", wrap=True), 1)
            cred_card.layout.addLayout(row)
        if credibility.get("estimated"):
            cred_card.layout.addWidget(
                label("理论估算，未在本机验证；官方最低配置来自模型目录，运行时间为项目估算。", "small", wrap=True)
            )
        else:
            cred_card.layout.addWidget(label(str(credibility.get("note") or ""), "small", wrap=True))
        body.addWidget(cred_card)

        # Specs
        spec_info = model_specs(model, record)
        params_b = model.get("params_b") or spec_info.get("parameters_b")
        context_len = spec_info.get("context_length")
        specs = [
            ("厂商", str(model.get("vendor") or "—")),
            ("参数规模", f"{params_b} B" if params_b else "—"),
            ("量化 / 精度", str(spec_info.get("quantization") or "—")),
            ("模型格式", str(spec_info.get("format") or "—")),
            ("上下文长度", f"{int(context_len):,} tokens" if context_len else "—"),
            ("支持后端", " / ".join(spec_info.get("supported_backends") or []) or "—"),
            ("评测状态", str(spec_info.get("benchmark_status_label") or "理论估算")),
            ("下载体积", fmt_gb(model.get("size_gb"), 2)),
            ("最低显存 / 推荐显存", f"{model.get('min_vram_gb', '—')} GB / {model.get('recommended_vram_gb', '—')} GB"),
            ("最低内存 / 推荐内存", f"{model.get('min_ram_gb', '—')} GB / {model.get('recommended_ram_gb', '—')} GB"),
            ("最低磁盘", f"{model.get('min_disk_gb', '—')} GB"),
            ("模型来源", "社区无审查模型（abliterated）" if model_source_key(model) == "community" else "官方模型"),
            ("许可证", str(model.get("license") or "—")),
            ("支持级别", "稳定可用" if model.get("support_level") == "ready" else "实验性"),
            ("发布", str(model.get("release") or "—")),
            ("来源", str(model.get("source_url") or "—")),
            ("目录 ID", str(model.get("id") or "—")),
        ]
        sc = Card()
        sc.layout.addWidget(card_title("模型规格"))
        sc.layout.addWidget(info_grid(specs, columns=2))
        body.addWidget(sc)

        community_links = [
            link for link in (model.get("community_links") or []) if isinstance(link, dict) and link.get("url")
        ]
        if community_links:
            cc = Card()
            cc.layout.addWidget(card_title("社区与镜像 · 国内直达"))
            cc.layout.addWidget(
                label("以下页面已逐一校验可访问；可点击打开，或复制链接到浏览器下载。", "small", wrap=True)
            )
            for link in community_links:
                row = QHBoxLayout()
                row.setSpacing(8)
                row.addWidget(badge(str(link.get("label") or link.get("platform") or "社区"), "blue"))
                col = QVBoxLayout()
                col.setSpacing(1)
                col.addWidget(label(str(link.get("url") or ""), "monoMuted", wrap=True, selectable=True))
                note = str(link.get("note") or "")
                if note:
                    col.addWidget(label(note, "small"))
                row.addLayout(col, 1)
                open_btn = make_button("打开", "secondary", size="sm", icon_name="external")
                url = str(link.get("url") or "")
                open_btn.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
                row.addWidget(open_btn)
                cc.layout.addLayout(row)
            body.addWidget(cc)

        highlights = model.get("highlights") or []
        if isinstance(highlights, str):
            highlights = [highlights]
        if highlights:
            hc = Card()
            hc.layout.addWidget(card_title("核心亮点"))
            for item in highlights:
                hc.layout.addWidget(label(f"· {item}", "muted", wrap=True))
            body.addWidget(hc)

        note = str(model.get("community_note") or "")
        if note:
            nc = Card()
            title_row = QHBoxLayout()
            title_row.addWidget(card_title("社区口碑 · 2026-12 调研"))
            title_row.addStretch(1)
            title_row.addWidget(badge("口碑精选", "blue"))
            nc.layout.addLayout(title_row)
            nc.layout.addWidget(label(note, "muted", wrap=True))
            body.addWidget(nc)

        tags = model.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        caps = model.get("capabilities") or []
        if isinstance(caps, str):
            caps = [caps]
        if tags or caps:
            tc = Card()
            tc.layout.addWidget(card_title("标签与能力"))
            if tags:
                row = QHBoxLayout()
                row.setSpacing(6)
                for t in list(tags)[:8]:
                    row.addWidget(badge(str(t), "gray"))
                row.addStretch(1)
                tc.layout.addLayout(row)
            if caps:
                row2 = QHBoxLayout()
                row2.setSpacing(6)
                for c in list(caps)[:8]:
                    row2.addWidget(badge(str(c), "blue"))
                row2.addStretch(1)
                tc.layout.addLayout(row2)
            body.addWidget(tc)

        deploy_cfg = model.get("deploy") or {}
        if deploy_cfg:
            dc = Card()
            dc.layout.addWidget(card_title("部署配置"))
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setPlainText(json.dumps(deploy_cfg, ensure_ascii=False, indent=2))
            view.setFixedHeight(126)
            view.setProperty("role", "mono")
            dc.layout.addWidget(view)
            body.addWidget(dc)

        body.addStretch(1)

        footer = QFrame()
        footer.setObjectName("topbar")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(20, 12, 20, 12)
        fl.setSpacing(8)
        fl.addStretch(1)
        close_btn = make_button("关闭", "secondary")
        close_btn.clicked.connect(self.reject)
        fl.addWidget(close_btn)
        deploy_btn = make_button("一键部署", "primary")
        deploy_btn.clicked.connect(self._deploy)
        fl.addWidget(deploy_btn)
        outer.addWidget(footer)

    def _deploy(self) -> None:
        model_id = self._model.get("id")
        self.accept()
        if self._on_deploy and model_id:
            self._on_deploy(str(model_id))


class CommunityHubDialog(QDialog):
    """In-app directory of verified AI communities and domestic mirrors (2026-12 research)."""

    REGION_ORDER = ("国内", "国际", "国内镜像")
    REGION_TONE = {"国内": "green", "国际": "blue", "国内镜像": "amber"}

    def __init__(self, platforms: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self.platforms = [p for p in (platforms or []) if isinstance(p, dict)]
        self.setWindowTitle("AI 社区资源 · 2026-12 实地调研")
        self.resize(840, 720)
        self.setMinimumSize(680, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("scrollBody")
        body = QVBoxLayout(inner)
        body.setContentsMargins(22, 18, 22, 18)
        body.setSpacing(12)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        head_row.addWidget(label("AI 社区资源", "h1"))
        head_row.addWidget(badge(f"{len(self.platforms)} 个入口", "blue"))
        head_row.addWidget(badge("2026-12 实地校验", "green"))
        head_row.addStretch(1)
        body.addLayout(head_row)
        body.addWidget(
            label(
                "按用户清单实地检索 Hugging Face、GitHub、魔搭、魔乐、AtomGit、国家超算互联网、OpenCSG、OpenI、OpenBMB 与模力方舟，并补充 hf-mirror 下载镜像。",
                "muted",
                wrap=True,
            )
        )
        body.addWidget(
            label(
                "应用内模型详情中的「社区与镜像」只收录 HTTP 200 且页面标题匹配的直达链接；未收录仓库不硬编造地址。",
                "small",
                wrap=True,
            )
        )

        if not self.platforms:
            body.addWidget(label("暂无社区资料，请刷新模型广场后重试。", "muted", wrap=True))
            body.addStretch(1)
        else:
            grouped: dict[str, list[dict[str, Any]]] = {}
            for region in self.REGION_ORDER:
                rows = [p for p in self.platforms if str(p.get("region") or "") == region]
                if rows:
                    grouped[region] = rows
            for region, rows in grouped.items():
                body.addWidget(label(f"{region} · {len(rows)} 个入口", "h3"))
                for platform in rows:
                    body.addWidget(self._platform_card(platform))
            body.addStretch(1)

        footer = QFrame()
        footer.setObjectName("topbar")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(20, 12, 20, 12)
        fl.addStretch(1)
        close_btn = make_button("关闭", "secondary")
        close_btn.clicked.connect(self.accept)
        fl.addWidget(close_btn)
        outer.addWidget(footer)

    def _platform_card(self, platform: dict[str, Any]) -> Card:
        card = Card(margins=(16, 13, 16, 13), spacing=7)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(str(platform.get("name") or platform.get("id") or "社区"), "h3"))
        region = str(platform.get("region") or "")
        top.addWidget(badge(region or "社区", self.REGION_TONE.get(region, "gray")))
        if platform.get("kind"):
            top.addWidget(badge(str(platform["kind"]), "gray"))
        top.addStretch(1)
        url = str(platform.get("url") or "")
        if url:
            open_btn = make_button("打开社区", "secondary", size="sm", icon_name="external")
            open_btn.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            top.addWidget(open_btn)
        card.layout.addLayout(top)

        tagline = str(platform.get("tagline") or "")
        if tagline:
            card.layout.addWidget(label(tagline, "muted", wrap=True))
        for item in platform.get("strengths") or []:
            card.layout.addWidget(label(f"· {item}", "small", wrap=True))
        if platform.get("caveats"):
            card.layout.addWidget(label(f"注意：{platform['caveats']}", "warn", wrap=True))
        if platform.get("best_for"):
            card.layout.addWidget(label(f"适合：{platform['best_for']}", "small", wrap=True))
        if url:
            card.layout.addWidget(label(url, "monoMuted", wrap=True, selectable=True))
        featured = [f for f in (platform.get("featured_links") or []) if isinstance(f, dict) and f.get("url")]
        if featured:
            links_row = QHBoxLayout()
            links_row.setSpacing(6)
            for link in featured[:4]:
                btn = make_button(str(link.get("label") or link.get("url")), "ghost", size="xs", icon_name="external")
                link_url = str(link.get("url") or "")
                btn.clicked.connect(lambda _=False, u=link_url: QDesktopServices.openUrl(QUrl(u)))
                links_row.addWidget(btn)
            links_row.addStretch(1)
            card.layout.addLayout(links_row)
        return card


class DeploymentDetailDialog(QDialog):
    def __init__(self, container: Any, ctx: Any, dep_id: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.container = container
        self.ctx = ctx
        self.dep_id = dep_id
        self._dep: dict[str, Any] | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self._tick)

        self.setWindowTitle(f"部署详情 · {dep_id}")
        self.resize(780, 720)
        self.setMinimumSize(640, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inner = QWidget()
        self.inner.setObjectName("scrollBody")
        self.body = QVBoxLayout(self.inner)
        self.body.setContentsMargins(22, 18, 22, 18)
        self.body.setSpacing(12)
        self.scroll.setWidget(self.inner)
        outer.addWidget(self.scroll, 1)

        footer = QFrame()
        footer.setObjectName("topbar")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(20, 12, 20, 12)
        fl.setSpacing(8)
        self.cancel_btn = make_button("取消部署", "danger", size="sm")
        self.cancel_btn.clicked.connect(self._cancel)
        fl.addWidget(self.cancel_btn)
        fl.addStretch(1)
        self.close_btn = make_button("关闭", "secondary")
        self.close_btn.clicked.connect(self.accept)
        fl.addWidget(self.close_btn)
        outer.addWidget(footer)

        self._render()
        self._tick()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._timer.start()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().closeEvent(event)

    def _load(self) -> dict[str, Any] | None:
        try:
            return self.container.engine.get_deployment(self.dep_id)
        except Exception:  # noqa: BLE001
            return None

    def _tick(self) -> None:
        dep = self._load()
        if dep is None:
            self._timer.stop()
            return
        self._dep = dep
        self._render()
        if dep.get("status") not in {"queued", "running"}:
            self._timer.stop()

    def _render(self) -> None:
        dep = self._dep
        clear_layout(self.body)
        if not dep:
            self.body.addWidget(label("部署记录不存在或已删除", "error"))
            self.cancel_btn.setVisible(False)
            return
        status = str(dep.get("status") or "")
        st_label, st_tone = status_meta(status)
        # Header
        head = QHBoxLayout()
        name_col = QVBoxLayout()
        name_col.setSpacing(4)
        name_col.addWidget(label(f"部署 {dep.get('model_name') or dep.get('model_id')}", "h1"))
        sub = label(
            f"{dep.get('id')} · {RUNTIME_LABEL.get(str(dep.get('runtime') or ''), dep.get('runtime') or '—')} · 创建于 {fmt_time(dep.get('created_at'))}",
            "muted",
        )
        name_col.addWidget(sub)
        head.addLayout(name_col, 1)
        head.addWidget(badge(st_label, st_tone), 0, Qt.AlignmentFlag.AlignTop)
        self.body.addLayout(head)

        # Progress card
        pc = Card()
        top = QHBoxLayout()
        cur = dep.get("current_stage") or "—"
        stage_title = next((s.get("title") for s in dep.get("stages") or [] if s.get("id") == cur), cur)
        top.addWidget(label(f"当前阶段：{stage_title}", "h3"))
        top.addStretch(1)
        top.addWidget(label(f"{int(dep.get('progress') or 0)}%", "mono"))
        pc.layout.addLayout(top)
        bar = ProgressBar(
            dep.get("progress") or 0, "red" if status == "failed" else ("blue" if status == "running" else "green")
        )
        pc.layout.addWidget(bar)
        if dep.get("error"):
            pc.layout.addWidget(label(f"错误：{dep.get('error')}", "error", wrap=True, selectable=True))
        self.body.addWidget(pc)

        # Stages
        sc = Card()
        sc.layout.addWidget(card_title("7 阶段流水线"))
        for idx, stage in enumerate(dep.get("stages") or [], start=1):
            s_status = str(stage.get("status") or "pending")
            s_label, s_tone = status_meta(s_status)
            row = QHBoxLayout()
            row.setSpacing(8)
            num = badge(f"{idx}", "gray")
            num.setFixedWidth(26)
            row.addWidget(num)
            row.addWidget(label(str(stage.get("title") or stage.get("id")), "h3"))
            if stage.get("detail"):
                row.addWidget(label(str(stage.get("detail"))[:120], "muted", wrap=False), 1)
            else:
                row.addStretch(1)
            row.addWidget(badge(s_label, s_tone))
            sc.layout.addLayout(row)
            if stage.get("started_at") or stage.get("finished_at"):
                times = f"{fmt_time(stage.get('started_at'))} → {fmt_time(stage.get('finished_at'))}"
                t = label(times, "small")
                t.setContentsMargins(34, 0, 0, 0)
                sc.layout.addWidget(t)
        self.body.addWidget(sc)

        # Logs
        lc = Card()
        log_holder = QWidget()
        log_holder_layout = QVBoxLayout(log_holder)
        log_holder_layout.setContentsMargins(0, 0, 0, 0)
        log_holder_layout.setSpacing(0)
        self._log_expanded = True
        log_toggle = make_button("收起日志", "ghost", size="sm")
        lc.layout.addWidget(card_title("部署日志", log_toggle))
        feature_on = bool(self.container.settings.effective_features().get("deployment_logs"))
        if feature_on:
            log_box = QPlainTextEdit()
            log_box.setReadOnly(True)
            log_box.setProperty("role", "mono")
            log_box.setFixedHeight(210)
            try:
                log_data = self.container.engine.get_logs(self.dep_id, tail=300)
                content = str(log_data.get("content") or "")
            except Exception as exc:  # noqa: BLE001
                content = f"读取日志失败：{exc}"
            log_box.setPlainText(content or "（暂无日志输出）")
            sb = log_box.verticalScrollBar()
            sb.setValue(sb.maximum())
            log_holder_layout.addWidget(log_box)
            log_toggle.clicked.connect(lambda: self._toggle_logs(log_holder, log_toggle))
        else:
            log_holder_layout.addWidget(
                label(
                    "实时日志属于高级功能：切换到专业模式并在设置中开启「部署实时日志」后，可在此查看完整日志尾部。",
                    "muted",
                    wrap=True,
                )
            )
            log_toggle.setVisible(False)
        lc.layout.addWidget(log_holder)
        self.body.addWidget(lc)
        self.body.addStretch(1)

        active = status in {"queued", "running"}
        self.cancel_btn.setVisible(active)
        self.cancel_btn.setEnabled(active)

    def _toggle_logs(self, holder: QWidget, button: Any) -> None:
        self._log_expanded = not bool(getattr(self, "_log_expanded", True))
        motion.reveal_widget(holder, self._log_expanded)
        button.setText("收起日志" if self._log_expanded else "展开日志")

    def _cancel(self) -> None:
        if not self._dep or self._dep.get("status") not in {"queued", "running"}:
            return
        if not self.ctx.confirm(
            "取消部署", f"确定取消部署任务 {self.dep_id} 吗？当前安装/下载子进程会被终止。", "取消部署", danger=True
        ):
            return
        try:
            self.container.engine.cancel(self.dep_id)
            self.ctx.toast("已发送取消请求", "success")
        except Exception as exc:  # noqa: BLE001
            self.ctx.toast(f"取消失败：{exc}", "error")
        self._tick()
