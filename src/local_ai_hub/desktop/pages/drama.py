"""Desktop page for the AI comic-drama (AI 漫剧) end-to-end creation system.

The page talks to the shared :class:`~local_ai_hub.drama.service.DramaService`
facade exposed as ``container.drama``. All service calls run on a background
thread (``run_task``) so the Qt event loop stays responsive; callbacks are
guarded by a token so stale background results cannot repaint a later state.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...drama import models as drama_models
from ...drama.providers import TTS_DEFAULT_ENDPOINT
from ...winproc import hidden_subprocess_kwargs
from ..widgets import (
    STATUS_META,
    Card,
    FlowLayout,
    ProgressBar,
    ScrollPage,
    badge,
    fmt_time,
    label,
    make_button,
)
from ..workers import run_task

SHOT_STAGE_LABELS: dict[str, str] = {
    "whitebox": "白模",
    "keyframe": "出图",
    "video": "视频",
    "voice": "配音",
    "upscale": "超分",
}

SHOT_STAGE_TONE: dict[str, str] = {
    "done": "green",
    "preview": "amber",
    "failed": "red",
    "running": "blue",
    "skipped": "gray",
    "pending": "gray",
}

STAGE_STATUS_META: dict[str, tuple[str, str]] = {
    "done": ("已完成", "green"),
    "preview": ("占位预览", "amber"),
    "running": ("进行中", "blue"),
    "failed": ("失败", "red"),
    "pending": ("未开始", "gray"),
    "skipped": ("已跳过", "gray"),
}

SHOT_STATUS_META: dict[str, tuple[str, str]] = {
    "ready": ("已就绪", "green"),
    "preview": ("预览", "amber"),
    "failed": ("失败", "red"),
    "in_progress": ("进行中", "blue"),
    "pending": ("待执行", "gray"),
}

TASK_KIND_LABELS: dict[str, str] = {
    "continue": "继续制作",
    "shot": "单镜头",
    "rerun_failed": "重跑失败",
    "stage": "阶段",
}

_CHARACTER_STATUS_TONE: dict[str, str] = {
    "approved": "green",
    "needs_approval": "cyan",
    "draft": "gray",
    "rejected": "red",
}

_LOG_LEVEL_TONE: dict[str, str] = {"info": "gray", "warn": "amber", "error": "red"}

# 新增剧集时场景/镜头的来源（默认复用题材模板，其次复用上一集分镜或留空）。
EPISODE_SOURCE_LABELS: list[tuple[str, str]] = [
    ("genre", "复用题材模板（自动生成场景与镜头）"),
    ("copy", "复用上一集分镜（场景与镜头的副本）"),
    ("empty", "空剧集（稍后手动添加场次 / 镜头）"),
]
EDIT_PROJECT_HINT = (
    "改动立即保存；标题、题材、梗概、备注与剧集都可在之后随时再改。"
    "题材变更不会自动覆盖现有分镜，可稍后点「重新生成分镜」或到「项目设定 / 题材与分镜」按新题材重建。"
)
PROJECT_EDITABLE_HINT = "标题、题材、梗概、备注与剧集可随时修改；集数默认为 1 集，建好后可随时新增 / 编辑 / 删除剧集。"
NEEDS_GENRE_HINT = "尚未选择题材，可在这里选题材并生成分镜"

#: 能力缺口 → 准备页跳转（页面 key, 参数）。ComfyUI 相关跳工作台（状态 / 入口）；
#: 配音 / 合成跳运行设置（外部端点、ffmpeg 环境）。
PREP_TARGETS: dict[str, tuple[str, dict[str, Any]]] = {
    "llm": ("model_plaza", {"purpose": "text"}),
    "image": ("workbench", {"task": "image"}),
    "whitebox": ("workbench", {"task": "image"}),
    "video": ("workbench", {"task": "image"}),
    "upscale": ("workbench", {"task": "image"}),
    "voice": ("runtime_settings", {}),
    "compose": ("runtime_settings", {}),
}

#: 简单模式不要求准备白模预演，一键生成时直接省略该阶段；专业模式保留完整白模与工作流绑定。
SIMPLE_SKIP_STAGES: tuple[str, ...] = ("whitebox",)

#: 能力类型 → 工作流绑定阶段。
KIND_STAGE_BIND: dict[str, str] = {
    "image": "keyframe",
    "whitebox": "whitebox",
    "video": "video",
    "upscale": "upscale",
    "voice": "voice",
}

PRIVACY_NOTE = (
    "默认全程在本机生成；只有在「分环节模型路由」里显式把某个环节选为云端，"
    "该环节的梗概、提示词、参考图或配音文本才会发送到所选外部服务；"
    "API Key 只保存在本机模型服务配置中，不写入项目文件。"
)

#: 保存云端路由前的显式外发提示（与设置页的 API Key 说明保持一致）。
CLOUD_EXFIL_NOTICE = (
    "启用云端后，本环节的梗概、提示词、参考图或配音文本会发送到所选外部服务；"
    "API Key 只保存在本机模型服务配置中，不写入项目文件。"
)

#: 简单模式的轻量本机说明（与 PRIVACY_NOTE 的诚实口径一致）。
SIMPLE_LOCAL_NOTE = "默认全程在本机生成；只有显式选择云端的环节，才会把对应素材发送到外部服务。"


def _fmt_bytes(value: Any) -> str:
    """Bytes → ``12.3 MB`` / ``820 KB`` / ``2.1 GB``; ``—`` when missing."""

    try:
        size = float(value)
    except (TypeError, ValueError):
        return "—"
    if size <= 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


def _friendly(error: Any) -> dict[str, str]:
    """Reuse the backend human-friendly mapping; fall back to a generic note."""

    return drama_models.friendly_error(error)


def episode_label(index: Any, title: Any) -> str:
    """Display label such as ``第 1 集 · 初次交锋`` without doubling the episode prefix.

    The service names template episodes ``第 1 集：<项目名>``; naively prefixing
    ``第 1 集 ·`` produced ``第 1 集 · 第 1 集：未命名漫剧``.
    """

    idx = str(index if index is not None else "").strip()
    raw = str(title or "").strip()
    prefix = f"第 {idx} 集" if idx else ""
    if prefix and raw:
        if raw == prefix:
            raw = ""
        else:
            tail = raw[len(prefix) :] if raw.startswith(prefix) else raw
            if raw.startswith(prefix) and tail[:1] in ("：", ":", "·", "-", "—", " "):
                raw = tail.lstrip(" ：:·-—").strip()
    if prefix and raw:
        return f"{prefix} · {raw}"
    return prefix or raw or "未命名剧集"


GENRE_DIALOG_HINT = (
    "从零创建时会自动生成 3 个角色、3 项资产、2 场 6 镜的通用骨架；选择基础模板则复制它的角色/场景/镜头骨架。"
    "保存后即可在「项目设定 / 题材与分镜」中选用，或对当前项目点「应用题材并生成分镜」。"
)
APPLY_GENRE_MODE_LABELS: list[tuple[str, str]] = [
    ("replace", "重新生成分镜（覆盖现有分镜；标题、备注、已有角色/资产保留）"),
    ("fill", "仅补全空项（保留已有分镜，只补全空剧集与缺失角色/资产）"),
]


def _short_stage(status: str) -> str:
    return {
        "done": "完成",
        "preview": "预览",
        "failed": "失败",
        "skipped": "跳过",
        "running": "进行中",
        "pending": "待开始",
    }.get(status, status)


class NewProjectDialog(QDialog):
    """「从模板新建」次要入口：一次性选题材 / 模板 / 梗概直接生成分镜。

    推荐的主入口是页面上的「新建项目」：直接建空白项目（未命名漫剧 + 1 个空白剧集）进入详情，
    再在「项目设定 / 题材与分镜」里随时选题材、写梗概并生成分镜。
    """

    def __init__(
        self,
        genres: list[dict[str, Any]],
        templates: list[dict[str, Any]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("从模板新建 AI 漫剧项目")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.addWidget(
            label(
                "这是快捷入口：想先建后选，请取消本窗口直接点页面上的「新建项目」，建好后在详情里选题材与自定义题材。",
                "muted",
                wrap=True,
            )
        )

        layout.addWidget(label("标题（可留空，稍后改名）", "h3"))
        self._title_edit = QLineEdit()
        self._title_edit.setPlaceholderText("留空自动用「未命名漫剧」")
        self._title_edit.setClearButtonEnabled(True)
        layout.addWidget(self._title_edit)

        layout.addWidget(label("题材", "h3"))
        self._genre_combo = QComboBox()
        for genre in genres:
            badge_text = str(genre.get("source_label") or ("内置" if genre.get("builtin") else "自定义"))
            self._genre_combo.addItem(
                f"{genre.get('name') or genre.get('id') or '题材'} · {badge_text}",
                str(genre.get("id") or ""),
            )
        layout.addWidget(self._genre_combo)

        layout.addWidget(label("项目模板（可选）", "h3"))
        self._template_combo = QComboBox()
        self._template_combo.addItem("按所选题材生成", "")
        for tpl in templates:
            self._template_combo.addItem(
                str(tpl.get("name") or tpl.get("id") or "模板"),
                str(tpl.get("id") or ""),
            )
        layout.addWidget(self._template_combo)

        layout.addWidget(label("梗概（可留空，稍后补充）", "h3"))
        self._premise_edit = QPlainTextEdit()
        self._premise_edit.setPlaceholderText("一句话梗概或核心冲突")
        self._premise_edit.setFixedHeight(80)
        layout.addWidget(self._premise_edit)

        layout.addWidget(label(PROJECT_EDITABLE_HINT, "muted", wrap=True))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("按模板创建项目")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        """Return the form payload (never ``None``: blank title is allowed)."""

        return {
            "title": self._title_edit.text().strip(),
            "genre": str(self._genre_combo.currentData() or ""),
            "template_id": str(self._template_combo.currentData() or "") or None,
            "premise": self._premise_edit.toPlainText().strip(),
        }


class GenreDialog(QDialog):
    """Modal form to create / edit a custom genre (persisted in the user data dir)."""

    def __init__(
        self,
        genre: dict[str, Any] | None = None,
        genres: list[dict[str, Any]] | None = None,
        style_packs: list[dict[str, Any]] | None = None,
        parent: QWidget | None = None,
        *,
        base: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self._editing = genre is not None
        if genre is not None:
            self.setWindowTitle(f"编辑自定义题材 · {genre.get('name') or genre.get('id')}")
            prefill = genre
            preset_base = ""
        elif base is not None:
            self.setWindowTitle(f"另存为自定义题材 · {base.get('name') or base.get('id')}")
            base_name = str(base.get("name") or "题材")
            prefill = {
                "name": f"{base_name}（自定义）"[:40],
                "description": str(base.get("description") or ""),
                "tags": list(base.get("tags") or []),
                "style_pack": str(base.get("style_pack") or ""),
                "premise": str((base.get("story") or {}).get("logline") or ""),
            }
            preset_base = str(base.get("id") or "")
        else:
            self.setWindowTitle("新建自定义题材")
            prefill = {}
            preset_base = ""
        self.setMinimumWidth(500)
        layout = QVBoxLayout(self)

        layout.addWidget(label("题材名称（必填）", "h3"))
        self._name_edit = QLineEdit(str(prefill.get("name") or ""))
        self._name_edit.setPlaceholderText("如：赛博修仙 / 民国谍战 / 末日种田")
        self._name_edit.setClearButtonEnabled(True)
        layout.addWidget(self._name_edit)

        layout.addWidget(label("简介（可留空）", "h3"))
        self._desc_edit = QPlainTextEdit(str(prefill.get("description") or ""))
        self._desc_edit.setPlaceholderText("这个题材讲什么、爽点在哪")
        self._desc_edit.setFixedHeight(60)
        layout.addWidget(self._desc_edit)

        layout.addWidget(label("标签（逗号分隔，可留空）", "h3"))
        self._tags_edit = QLineEdit("，".join(str(tag) for tag in (prefill.get("tags") or [])))
        self._tags_edit.setPlaceholderText("如：重生，复仇，爽剧")
        layout.addWidget(self._tags_edit)

        layout.addWidget(label("风格包（可留空沿用默认）", "h3"))
        self._style_combo = QComboBox()
        self._style_combo.addItem("（沿用默认风格包）", "")
        for pack in style_packs or []:
            pid = str(pack.get("id") or "")
            if pid:
                self._style_combo.addItem(f"{pack.get('name') or pid} · {pid}", pid)
        current_style = str(prefill.get("style_pack") or "")
        style_idx = self._style_combo.findData(current_style)
        if style_idx >= 0:
            self._style_combo.setCurrentIndex(style_idx)
        layout.addWidget(self._style_combo)

        self._base_combo: QComboBox | None = None
        if not self._editing:
            layout.addWidget(label("基础模板（可选）", "h3"))
            self._base_combo = QComboBox()
            self._base_combo.addItem("不使用基础模板（从零生成通用分镜骨架）", "")
            for item in genres or []:
                gid = str(item.get("id") or "")
                if not gid:
                    continue
                badge_text = str(item.get("source_label") or ("内置" if item.get("builtin") else "自定义"))
                self._base_combo.addItem(f"{item.get('name') or gid} · {badge_text}", gid)
            if preset_base:
                base_idx = self._base_combo.findData(preset_base)
                if base_idx >= 0:
                    self._base_combo.setCurrentIndex(base_idx)
            layout.addWidget(self._base_combo)

        layout.addWidget(label("梗概（可留空）", "h3"))
        self._premise_edit = QPlainTextEdit(str(prefill.get("premise") or ""))
        self._premise_edit.setPlaceholderText("一句话梗概或核心冲突")
        self._premise_edit.setFixedHeight(70)
        layout.addWidget(self._premise_edit)

        layout.addWidget(label(GENRE_DIALOG_HINT, "muted", wrap=True))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("保存题材" if self._editing else "创建题材")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self._name_edit.text().strip(),
            "description": self._desc_edit.toPlainText().strip(),
            "tags": self._tags_edit.text().strip(),
            "style_pack": str(self._style_combo.currentData() or ""),
            "premise": self._premise_edit.toPlainText().strip(),
        }
        if self._base_combo is not None:
            payload["base_genre"] = str(self._base_combo.currentData() or "")
        return payload


class EditProjectDialog(QDialog):
    """Modal form to edit title / genre / premise / notes of an existing project."""

    def __init__(
        self,
        project: dict[str, Any],
        genres: list[dict[str, Any]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑项目信息")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)

        layout.addWidget(label("标题", "h3"))
        self._title_edit = QLineEdit(str(project.get("title") or ""))
        self._title_edit.setPlaceholderText("留空自动用「未命名漫剧」")
        self._title_edit.setClearButtonEnabled(True)
        layout.addWidget(self._title_edit)

        layout.addWidget(label("题材", "h3"))
        self._genre_combo = QComboBox()
        current_genre = str(project.get("genre") or "")
        if not current_genre:
            self._genre_combo.addItem("（尚未选择题材，保持为空）", "")
        seen: set[str] = set()
        for genre in genres:
            gid = str(genre.get("id") or "")
            if not gid or gid in seen:
                continue
            badge_text = str(genre.get("source_label") or ("内置" if genre.get("builtin") else "自定义"))
            self._genre_combo.addItem(f"{genre.get('name') or gid} · {badge_text}", gid)
            seen.add(gid)
        if current_genre and current_genre not in seen:
            self._genre_combo.addItem(f"{current_genre}（当前）", current_genre)
        idx = self._genre_combo.findData(current_genre)
        if idx >= 0:
            self._genre_combo.setCurrentIndex(idx)
        layout.addWidget(self._genre_combo)

        layout.addWidget(label("梗概", "h3"))
        self._premise_edit = QPlainTextEdit(str(project.get("logline") or project.get("synopsis") or ""))
        self._premise_edit.setPlaceholderText("一句话梗概或核心冲突")
        self._premise_edit.setFixedHeight(90)
        layout.addWidget(self._premise_edit)

        layout.addWidget(label("备注", "h3"))
        self._notes_edit = QPlainTextEdit(str(project.get("notes") or ""))
        self._notes_edit.setPlaceholderText("制作备注、参考片单、风格注意事项等（可留空）")
        self._notes_edit.setFixedHeight(70)
        layout.addWidget(self._notes_edit)

        layout.addWidget(label(EDIT_PROJECT_HINT, "muted", wrap=True))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("保存修改")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        return {
            "title": self._title_edit.text().strip(),
            "genre": str(self._genre_combo.currentData() or ""),
            "premise": self._premise_edit.toPlainText().strip(),
            "notes": self._notes_edit.toPlainText().strip(),
        }


class EpisodeDialog(QDialog):
    """Modal form to add an episode (with a scene source) or edit an existing one."""

    def __init__(
        self,
        episode: dict[str, Any] | None = None,
        parent: QWidget | None = None,
        *,
        next_index: int = 1,
    ) -> None:
        super().__init__(parent)
        self._editing = episode is not None
        self.setWindowTitle("编辑本集" if self._editing else "新增一集")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)

        layout.addWidget(label("集标题（可留空）", "h3"))
        self._title_edit = QLineEdit(str((episode or {}).get("title") or ""))
        self._title_edit.setPlaceholderText(f"留空自动用「第 {next_index} 集」")
        self._title_edit.setClearButtonEnabled(True)
        layout.addWidget(self._title_edit)

        layout.addWidget(label("本集概要（可选）", "h3"))
        self._summary_edit = QPlainTextEdit(str((episode or {}).get("summary") or ""))
        self._summary_edit.setPlaceholderText("这一集的核心冲突或内容概要")
        self._summary_edit.setFixedHeight(80)
        layout.addWidget(self._summary_edit)

        self._source_combo: QComboBox | None = None
        if not self._editing:
            layout.addWidget(label("本集场景 / 镜头来源", "h3"))
            self._source_combo = QComboBox()
            for source_id, source_label in EPISODE_SOURCE_LABELS:
                self._source_combo.addItem(source_label, source_id)
            layout.addWidget(self._source_combo)
            layout.addWidget(label("新增后即可直接「继续制作」或单镜头重跑，不会成为空壳。", "muted", wrap=True))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("保存本集" if self._editing else "新增本集")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": self._title_edit.text().strip(),
            "summary": self._summary_edit.toPlainText().strip(),
        }
        if self._source_combo is not None:
            payload["scenes_source"] = str(self._source_combo.currentData() or "genre")
        return payload


class DramaPage(ScrollPage):
    """Project library, storyboard board, characters/assets, progress and logs."""

    def __init__(self, container: Any, ctx: Any) -> None:
        super().__init__()
        self.container = container
        self.ctx = ctx
        self._drama: Any = getattr(container, "drama", None)
        if self._drama is None:
            from ...drama.service import DramaService

            self._drama = DramaService(data_dir=container.paths.data_dir)
        self._token = 0
        self._loaded = False
        self.loaded = False
        self._hidden = False
        self._projects: list[dict[str, Any]] = []
        self._project_id: str | None = None
        self._project: dict[str, Any] | None = None
        self._progress: dict[str, Any] | None = None
        self._tasks: list[dict[str, Any]] = []
        self._logs: list[dict[str, Any]] = []
        self._interrupted: list[dict[str, Any]] = []
        self._templates: dict[str, Any] = {}
        self._capabilities: dict[str, Any] = {}
        self._current_episode: str | None = None
        self._action_buttons: dict[str, QPushButton] = {}
        self._shot_buttons: dict[str, QPushButton] = {}
        # 「项目设定 / 题材与分镜」区控件与待选中的题材（新建 / 另存自定义题材后自动选中）。
        self._setup_choice: str | None = None
        self._genre_combo: QComboBox | None = None
        self._genre_info_label: Any = None
        self._style_combo: QComboBox | None = None
        self._premise_edit: QPlainTextEdit | None = None
        self._mode_combo: QComboBox | None = None
        # 分环节路由：当前可用于云端的外部端点（每次渲染重建）。
        self._route_eligible: list[dict[str, Any]] = []
        # 分环节路由每行的控件引用（每次渲染重建，供交互测试与局部刷新使用）。
        self._route_rows: list[dict[str, Any]] = []

        # ------------------------------------------------- simple 模式向导
        # 简单 / 专业模式来自全局设置（settings.mode，默认 simple）；专业模式保持原有全功能页面。
        self._mode = self._read_mode()
        # 向导状态：form（填想法 + 选题材）→ working（生成中）→ done（完成）/ error（失败可重试）。
        self._wizard_state = "form"
        self._wizard_busy = False
        self._wizard_error = ""
        self._wizard_last_action = "create"
        self._wizard_idea = ""
        self._wizard_genre = ""
        self._wizard_episode_added = False
        self._wz_timer: QTimer | None = None
        # 向导控件引用（每次渲染重建）。
        self._wz_idea: QPlainTextEdit | None = None
        self._wz_genre_combo: QComboBox | None = None
        self._wz_genre_hint: Any = None
        self._wz_generate_btn: QPushButton | None = None
        self._wz_continue_btn: QPushButton | None = None
        self._wz_rerun_btn: QPushButton | None = None
        self._wz_retry_btn: QPushButton | None = None

    # ------------------------------------------------------------- lifecycle
    def on_show(self, params: dict[str, Any] | None = None) -> None:
        self._hidden = False
        self.reload(quiet=self._loaded)
        # 页面重新可见时恢复向导轮询；离开页面时由 on_hide 停表。
        if self._wizard_busy:
            self._wz_start_polling()

    def on_hide(self) -> None:
        self._hidden = True
        self._wz_stop_polling()

    def refresh(self, force: bool = False) -> None:
        self.reload(quiet=not force)

    def on_settings_changed(self) -> None:
        """Re-read the global simple/complex mode after a settings mutation."""

        self._mode = self._read_mode()
        self.reload(quiet=True)

    def _read_mode(self) -> str:
        """Read ``settings.mode`` (``simple`` / ``complex``), defaulting to ``simple``."""

        settings = getattr(self.container, "settings", None)
        mode = "simple"
        if settings is not None:
            with suppress(Exception):
                mode = str(settings.get().get("mode") or "simple")
        return mode if mode in {"simple", "complex"} else "simple"

    def reload(self, quiet: bool = False) -> None:
        self._token += 1
        token = self._token
        if not quiet:
            self.loading("正在读取 AI 漫剧项目库…")

        def _work() -> dict[str, Any]:
            drama = self._drama
            projects = drama.list_projects()
            for summary in projects:
                with suppress(Exception):
                    storage = drama.project_storage(str(summary.get("id") or ""))
                    summary["storage_bytes"] = storage["bytes"]
                    summary["storage_files"] = storage["files"]
            capabilities = drama.capabilities()
            templates = drama.list_templates()
            with suppress(Exception):
                interrupted = drama.interrupted_projects()
            project: dict[str, Any] | None = None
            progress: dict[str, Any] | None = None
            tasks: list[dict[str, Any]] = []
            logs: list[dict[str, Any]] = []
            if self._project_id:
                try:
                    project = drama.get_project(self._project_id)
                    progress = drama.progress(self._project_id)
                    tasks = drama.list_tasks(self._project_id, limit=10)
                    logs = drama.project_logs(self._project_id, limit=30)
                except drama_models.DramaError:
                    self._project_id = None
                    project = None
            return {
                "projects": projects,
                "capabilities": capabilities,
                "templates": templates,
                "interrupted": interrupted,
                "project": project,
                "progress": progress,
                "tasks": tasks,
                "logs": logs,
            }

        def _ok(data: dict[str, Any]) -> None:
            if token != self._token:
                return
            self._mode = self._read_mode()
            self._projects = data.get("projects") or []
            self._capabilities = data.get("capabilities") or {}
            self._templates = data.get("templates") or {}
            self._project = data.get("project")
            self._progress = data.get("progress")
            self._tasks = data.get("tasks") or []
            self._logs = data.get("logs") or []
            self._interrupted = data.get("interrupted") or []
            if self._project is None:
                self._project_id = None
                self._current_episode = None
            else:
                self._project_id = str(self._project.get("id") or self._project_id or "")
                self._ensure_current_episode(self._project)
            self._loaded = True
            self.loaded = True
            self._render()

        def _err(message: str) -> None:
            if token != self._token:
                return
            self._loaded = True
            self.loaded = True
            self.error(message, retry=lambda: self.reload(quiet=False))

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- helpers
    def notify(self, message: str, tone: str = "info", ms: int | None = None) -> None:
        if self.ctx is not None and hasattr(self.ctx, "toast"):
            self.ctx.toast(message, tone, ms)

    def _missing_caps(self) -> list[dict[str, Any]]:
        """Capability reports that are preview-only (real provider unavailable)."""

        missing: list[dict[str, Any]] = []
        for kind in drama_models.PROVIDER_KINDS:
            if self._mode == "simple" and kind in SIMPLE_SKIP_STAGES:
                continue
            info = self._capabilities.get(kind) or {}
            if not info.get("available"):
                item = dict(info)
                item["kind"] = kind
                missing.append(item)
        return missing

    def _navigate_prep(self, kind: str) -> None:
        target = PREP_TARGETS.get(kind) or ("runtime_settings", {})
        if self.ctx is not None and hasattr(self.ctx, "navigate"):
            self.ctx.navigate(target[0], dict(target[1]))

    def _project_dir(self, project_id: str) -> Path | None:
        try:
            return self._drama.store.project_dir(project_id)
        except drama_models.DramaError:
            return None

    def _open_folder(self, directory: Path | None) -> None:
        if directory is not None and directory.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _open_project_folder(self, project_id: str) -> None:
        self._open_folder(self._project_dir(project_id))

    def _render_prep_banner(self, card: Card) -> None:
        """缺口清单：每项一句人话 + 去准备按钮；复用于页头 / 向导 / 概览。"""

        missing = self._missing_caps()
        if not missing:
            return
        card.box.addWidget(
            label(
                "还没准备好真实生成环境：下列能力当前只能生成占位预览，不会冒充真实结果。先按提示准备，"
                "或继续体验预览（不会出真实成片）。",
                "warn",
                wrap=True,
            )
        )
        for info in missing:
            kind = str(info.get("kind") or "")
            name = str(info.get("label") or kind)
            detail = str(info.get("detail") or "")
            hint = str(info.get("hint") or "")
            row = QHBoxLayout()
            row.addWidget(badge(name, "amber"), 0)
            text = detail or hint
            row.addWidget(label(text, "small", wrap=True), 1)
            prep_btn = make_button("去准备", "secondary", size="xs")
            prep_btn.clicked.connect(lambda _=False, k=kind: self._navigate_prep(k))
            row.addWidget(prep_btn, 0)
            card.box.addLayout(row)
            if hint:
                card.box.addWidget(label(f"怎么准备：{hint}", "muted", wrap=True))
        card.box.addWidget(label(PRIVACY_NOTE, "muted", wrap=True))

    def _render_simple_prep(self, card: Card) -> None:
        """简单模式：一句总览 + 每项一行状态 + 一个主按钮；术语收进可展开详情。"""

        missing = self._missing_caps()
        if not missing:
            return
        simple_names = {
            "llm": "写故事",
            "image": "生成画面",
            "video": "生成镜头视频",
            "voice": "配音与音效",
            "upscale": "画面变高清",
            "compose": "合成成片",
        }
        installed_count = sum(1 for m in missing if m.get("installed"))
        if installed_count:
            overview = f"已经找到本机的制作环境，还有 {len(missing)} 项需要准备或启动。"
        else:
            overview = f"还差 {len(missing)} 项制作环境，准备好就能正式出片。"
        card.box.addWidget(label(overview, "warn", wrap=True))
        details_rows: list[tuple[str, str]] = []
        for info in missing:
            kind = str(info.get("kind") or "")
            name = simple_names.get(kind, str(info.get("label") or kind))
            installed = bool(info.get("installed"))
            running = bool(info.get("running"))
            if info.get("available"):
                state = "已就绪"
            elif installed and running:
                state = "已找到，需选一下工作流"
            elif installed:
                state = "已安装，未启动" if kind != "voice" else "已安装，服务未启动"
            else:
                state = "还需要准备"
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label(name, "small"), 0)
            row.addStretch(1)
            if kind in KIND_STAGE_BIND and kind != "voice" and info.get("workflows_found"):
                bind_btn = make_button("选择工作流", "ghost", size="xs")
                bind_btn.clicked.connect(lambda _=False, k=kind: self._open_workflow_bind_dialog(k))
                row.addWidget(bind_btn, 0)
            if kind == "voice":
                tts_btn = make_button("配音设置", "ghost", size="xs")
                tts_btn.clicked.connect(lambda _=False: self._open_tts_settings_dialog())
                row.addWidget(tts_btn, 0)
            row.addWidget(label(state, "muted"), 0)
            card.box.addLayout(row)

            technical = str(info.get("detail") or "")
            hint = str(info.get("hint") or "")
            details_rows.append((name, "\n".join(x for x in (technical, f"怎么准备：{hint}" if hint else "") if x)))

        has_autostart = any(m.get("can_autostart") for m in missing)
        action_text = "启动并检测" if has_autostart else "去准备"
        row = QHBoxLayout()
        row.setSpacing(8)
        action_btn = make_button(action_text, "primary", size="sm", icon_name="settings")
        action_buttons = getattr(self, "_action_buttons", None)
        if action_buttons is not None:
            action_buttons["prep"] = action_btn
        action_btn.clicked.connect(lambda: self._simple_prep_action(missing))
        row.addWidget(action_btn)
        detail_btn = make_button("查看详情", "ghost", size="sm")
        row.addWidget(detail_btn)
        row.addStretch(1)
        card.box.addLayout(row)

        details = QWidget()
        dbox = QVBoxLayout(details)
        dbox.setContentsMargins(0, 0, 0, 0)
        dbox.setSpacing(4)
        for name, text in details_rows:
            dbox.addWidget(label(f"{name}：{text}", "muted", wrap=True))
        details.setVisible(False)
        detail_btn.clicked.connect(lambda: details.setVisible(not details.isVisible()))
        card.box.addWidget(details)
        card.box.addWidget(label(SIMPLE_LOCAL_NOTE, "muted", wrap=True))

    def _simple_prep_action(self, missing: list[dict[str, Any]]) -> None:
        """One primary action: start an installed ComfyUI, re-detect, or go to the prep page."""

        auto = next((m for m in missing if m.get("can_autostart")), None)
        if auto is not None:
            workbench = getattr(self.container, "workbench", None)
            if workbench is not None and hasattr(workbench, "enter_comfyui"):

                def _ok(_result: Any) -> None:
                    with suppress(Exception):
                        self._drama.providers.invalidate()
                    self.notify("已启动制作环境，正在重新检测…", "success", 2200)
                    self.reload(quiet=True)

                def _err(message: str) -> None:
                    self.notify(f"启动没成功：{message}", "error", 3600)

                self.notify("正在启动制作环境…", "info", 1800)
                self._run_action("prep", workbench.enter_comfyui, _ok, _err)
                return
        first = missing[0] if missing else {"kind": "image"}
        self._navigate_prep(str(first.get("kind") or "image"))

    # ------------------------------------------------------------- workflow bind
    def _open_workflow_bind_dialog(self, kind: str) -> None:
        """Pick a discovered ComfyUI workflow and bind it to a drama stage."""

        stage = KIND_STAGE_BIND.get(kind, kind)
        cap = self._capabilities.get(kind) or {}
        workflows = self._capabilities.get("all_workflows") or cap.get("workflows_found") or []
        recommended = {str(w.get("rel") or w.get("path") or "") for w in (cap.get("workflows_found") or [])}
        bindings = self._capabilities.get("workflow_bindings") or {}
        current = bindings.get(stage) or {}

        stage_text = drama_models.STAGE_LABELS.get(stage, stage)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"指定工作流 · {stage_text}")
        dialog.resize(560, 430)
        layout = QVBoxLayout(dialog)

        layout.addWidget(
            label(f"环节：{stage_text}。选一个本机已经找到的 ComfyUI 工作流给这个环节用。", "small", wrap=True)
        )
        current_text = (
            f"当前使用：{current.get('name') or current.get('workflow_ref', {}).get('path') or '还没指定'}"
            if current
            else "当前使用：还没指定"
        )
        layout.addWidget(label(current_text, "muted"))

        combo = QComboBox()
        if not workflows:
            combo.addItem("（未发现可用工作流）", {})
        for entry in workflows:
            origin = str(entry.get("origin") or "user")
            rel = str(entry.get("rel") or entry.get("path") or "")
            tag = "推荐 · " if rel in recommended else ""
            combo.addItem(f"{tag}{rel}（{origin}）", entry)
        layout.addWidget(combo)
        result_label = label(
            "使用前可先点「校验 / 试运行」：先检查工作流格式、节点、模型和子图边界，不会真正生成或占用显存。"
            "没有发现本机工作流时，可直接选择任意工作流 JSON，或从内置模板导入示例包（未配置 ComfyUI 也可先校验）。",
            "small",
            wrap=True,
        )
        layout.addWidget(result_label)

        manual_row = QHBoxLayout()
        manual_row.setSpacing(8)
        pick_file_btn = make_button("选择工作流 JSON…", "ghost", size="xs", icon_name="folder")
        import_pack_btn = make_button("从内置模板导入…", "ghost", size="xs")
        manual_row.addWidget(pick_file_btn)
        manual_row.addWidget(import_pack_btn)
        manual_row.addStretch(1)
        layout.addLayout(manual_row)

        def _set_custom_workflow(path: Path, *, label_text: str, origin: str = "user") -> None:
            entry = {"path": str(path), "rel": path.name, "origin": origin, "name": path.name}
            combo.addItem(label_text, entry)
            combo.setCurrentIndex(combo.count() - 1)

        def _pick_workflow_file() -> None:
            start = str(Path.home())
            picked, _ = QFileDialog.getOpenFileName(
                dialog,
                "选择 ComfyUI 工作流 JSON",
                start,
                "ComfyUI 工作流 (*.json);;所有文件 (*)",
            )
            if not picked:
                return
            workflow_path = Path(picked)
            _set_custom_workflow(workflow_path, label_text=f"手动选择 · {workflow_path.name}（本机文件）")
            result_label.setText(
                f"已选择本机工作流文件：{workflow_path}。可点「校验 / 试运行」先检查格式、节点与模型；"
                "没有 ComfyUI 环境时仍可绑定并在准备好环境后执行。"
            )

        def _import_template_pack() -> None:
            try:
                pack_items = list((self._drama.list_templates("workflow_packs") or {}).get("items") or [])
            except drama_models.DramaError as exc:
                self.notify(f"读取内置模板失败：{exc}", "error", 3200)
                return
            candidates: list[dict[str, Any]] = []
            for pack in pack_items:
                if not isinstance(pack, dict):
                    continue
                graph = pack.get("workflow")
                if not isinstance(graph, dict) or not graph:
                    graph = pack.get("fallback_workflow")
                if isinstance(graph, dict) and graph:
                    candidates.append(pack)
            candidates.sort(key=lambda p: 0 if str(p.get("stage") or "") == stage else 1)
            if not candidates:
                self.notify("内置模板库里没有可导入的工作流示例", "warn", 2400)
                return
            labels = [f"{p.get('name') or p.get('id')} · {p.get('stage') or 'workflow'}" for p in candidates]
            choice, accepted = QInputDialog.getItem(
                dialog,
                "从内置模板导入工作流",
                "选择一个内置示例包（外机没有蓝图/ComfyUI 也能先导入并校验）：",
                labels,
                0,
                False,
            )
            if not accepted:
                return
            pack = candidates[labels.index(choice)]
            inline_graph = pack.get("workflow")
            graph = inline_graph if isinstance(inline_graph, dict) and inline_graph else pack.get("fallback_workflow")
            if not isinstance(graph, dict) or not graph:
                self.notify("该模板没有可导出的工作流图", "warn", 2400)
                return
            export_dir = Path(self._drama.store.root) / "workflow_examples"
            export_dir.mkdir(parents=True, exist_ok=True)
            target = export_dir / f"{str(pack.get('id') or 'workflow')}.json"
            try:
                target.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except OSError as exc:
                self.notify(f"导出内置示例失败：{exc}", "error", 3200)
                return
            _set_custom_workflow(
                target,
                label_text=f"内置示例包 · {pack.get('name') or pack.get('id')}（{pack.get('stage') or ''}）",
                origin="example",
            )
            result_label.setText(
                f"已导入内置示例包并生成可绑定文件：{target}。\n"
                "可点「校验 / 试运行」检查节点与模型；当前没有 ComfyUI 时，缺失的节点/模型会如实列出，"
                "绑定会在你之后准备好环境并启动时生效。"
            )

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("用这个工作流")
        validate_btn = make_button("校验 / 试运行", "ghost", size="xs")
        buttons.addButton(validate_btn, QDialogButtonBox.ButtonRole.ActionRole)
        unbind_btn = make_button("取消指定", "ghost", size="xs")
        buttons.addButton(unbind_btn, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def _selected_ref() -> dict[str, str]:
            entry_data = combo.currentData() or {}
            return {
                "path": str(entry_data.get("path") or entry_data.get("rel") or ""),
                "origin": str(entry_data.get("origin") or "user"),
            }

        def _validate() -> None:
            ref = _selected_ref()
            if not ref["path"]:
                result_label.setText("没有可校验的工作流，请先选择工作流 JSON 或从内置模板导入。")
                return
            try:
                report = self._drama.validate_workflow_ref(stage, ref)
            except drama_models.DramaError as exc:
                result_label.setText(f"校验失败：{exc}")
                return
            lines: list[str] = []
            if report.get("valid"):
                lines.append(f"校验通过：可以试运行（{report.get('graph_nodes', 0)} 个节点）。")
            else:
                lines.append("校验未通过：该工作流暂不能直接执行。")
            blockers = (
                list(report.get("errors") or [])
                + list(report.get("missing_models") or [])
                + list(report.get("placeholders") or [])
            )
            if blockers:
                lines.append("问题：" + "；".join(str(x) for x in blockers[:4]))
            if report.get("unknown_nodes"):
                lines.append("未识别节点：" + "、".join(str(x) for x in report["unknown_nodes"][:4]))
            if report.get("boundary"):
                lines.append("边界：" + str(report["boundary"]))
            result_label.setText("\n".join(lines))
            dialog.adjustSize()

        def _bind() -> None:
            entry = combo.currentData() or {}
            if not entry:
                self.notify("还没有可用的工作流", "warn", 2200)
                return
            ref = {
                "path": str(entry.get("path") or entry.get("rel") or ""),
                "origin": str(entry.get("origin") or "user"),
            }
            if not ref["path"]:
                return
            try:
                bound = self._drama.bind_workflow(
                    stage, ref, name=str(entry.get("rel") or entry.get("path") or ref["path"])
                )
            except drama_models.DramaError as exc:
                self.notify(f"没保存成功：{exc}", "error", 3200)
                return
            saved_path = str((bound.get("workflow_ref") or {}).get("path") or ref["path"])
            self.notify(f"已指定工作流：{saved_path}", "success", 2200)
            dialog.accept()
            self.reload(quiet=True)

        def _unbind() -> None:
            try:
                self._drama.unbind_workflow(stage)
            except drama_models.DramaError as exc:
                self.notify(f"取消指定失败：{exc}", "error", 3200)
                return
            self.notify("已取消指定", "info", 2000)
            dialog.accept()
            self.reload(quiet=True)

        ok_btn.clicked.connect(_bind)
        validate_btn.clicked.connect(_validate)
        unbind_btn.clicked.connect(_unbind)
        pick_file_btn.clicked.connect(_pick_workflow_file)
        import_pack_btn.clicked.connect(_import_template_pack)

    def _open_tts_settings_dialog(self) -> None:
        """Configure local TTS: start detected IndexTTS/CosyVoice and register its endpoint."""

        cap = self._capabilities.get("voice") or {}
        projects = cap.get("local_projects") or []
        dialog = QDialog(self)
        dialog.setWindowTitle("配音设置 · 本机 TTS")
        dialog.resize(620, 420)
        layout = QVBoxLayout(dialog)
        layout.addWidget(
            label(
                "配音服务要先在这台电脑上启动。点「使用这个服务」后，应用会先确认它真的能连上，再显示配音可用。",
                "small",
                wrap=True,
            )
        )

        def _register(name: str, url: str, *, engine: str = "local_tts", path: str = "", command: str = "") -> None:
            url = url.strip()
            if not url:
                self.notify("服务地址不能为空", "warn", 2400)
                return
            if not url.startswith(("http://", "https://")):
                url = "http://" + url
            try:
                self._drama.register_adapter(
                    "voice",
                    name.strip() or "本地 TTS",
                    {
                        "engine": engine,
                        "base_url": url,
                        "project_path": path,
                        "start_command": command,
                    },
                )
            except drama_models.DramaError as exc:
                self.notify(f"保存失败：{exc}", "error", 3200)
                return
            self.notify(f"已记录配音服务：{url}（稍后会检查能否连上）", "success", 2600)
            with suppress(Exception):
                self._drama.providers.invalidate()
            self.reload(quiet=True)

        for project in projects:
            path = str(project.get("path") or "")
            port = project.get("port") or ""
            url = str(project.get("probe_url") or (f"http://127.0.0.1:{port}/" if port else ""))
            command = str(project.get("start_command") or "")
            running = bool(project.get("running"))
            card = Card()
            card.box.addWidget(label(str(project.get("name") or "本地 TTS"), "h3"))
            card.box.addWidget(
                label(
                    f"目录：{path}　·　模型文件：{project.get('models') or '未确认'}　·　"
                    f"状态：{'已运行' if running else '已安装，服务未启动'}",
                    "small",
                    wrap=True,
                )
            )
            card.box.addWidget(label(f"启动命令：{command or '—'}", "muted", wrap=True))
            row = QHBoxLayout()
            start_btn = make_button("启动并检测", "secondary", size="xs")
            register_btn = make_button("使用这个服务", "ghost", size="xs")
            row.addWidget(start_btn)
            row.addWidget(register_btn)
            row.addStretch(1)
            card.box.addLayout(row)

            def _start(
                btn: QPushButton = start_btn,
                project: dict = project,
                cwd: str = path,
            ) -> None:
                argv_raw = project.get("start_argv")
                if not isinstance(argv_raw, list) or not argv_raw or not str(argv_raw[0]).strip():
                    self.notify("无法自动启动该服务，请手动启动后点「使用这个服务」", "warn", 3200)
                    return
                argv = [str(part) for part in argv_raw]
                exe = argv[0]
                if not (Path(exe).is_file() or exe == "python"):
                    self.notify("无法自动启动该服务，请手动启动后点「使用这个服务」", "warn", 3200)
                    return
                if not btn.isEnabled():
                    return
                btn.setEnabled(False)
                try:
                    subprocess.Popen(
                        list(argv),
                        cwd=cwd or None,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        **hidden_subprocess_kwargs(),
                    )
                except OSError as exc:
                    btn.setEnabled(True)
                    self.notify(f"启动失败：{exc}", "error", 3600)
                    return
                self.notify("已发出启动命令，稍后自动重新检测…", "info", 2600)

                def _finish() -> None:
                    btn.setEnabled(True)
                    with suppress(Exception):
                        self._drama.providers.invalidate()
                    self.reload(quiet=True)
                    dialog.accept()

                QTimer.singleShot(3500, _finish)

            project_name = str(project.get("name") or "本地 TTS")
            project_engine = str(project.get("engine") or "local_tts")
            register_btn.clicked.connect(
                lambda _=False, n=project_name, u=url, e=project_engine, p=path, c=command: _register(
                    n, u, engine=e, path=p, command=c
                )
            )
            start_btn.clicked.connect(_start)
            layout.addWidget(card)

        manual = Card()
        manual.box.addWidget(label("手动填写配音服务", "h3"))
        manual.box.addWidget(label("名称", "small"))
        name_edit = QLineEdit("本地 TTS")
        manual.box.addWidget(name_edit)
        manual.box.addWidget(label("服务地址（支持 OpenAI 兼容 /audio/speech 或本地 WebUI 地址）", "small"))
        url_edit = QLineEdit(TTS_DEFAULT_ENDPOINT)
        manual.box.addWidget(url_edit)
        manual_row = QHBoxLayout()
        manual_btn = make_button("使用这个服务", "primary", size="xs")
        close_btn = make_button("关闭", "ghost", size="xs")
        manual_row.addWidget(manual_btn)
        manual_row.addStretch(1)
        manual_row.addWidget(close_btn)
        manual.box.addLayout(manual_row)
        manual_btn.clicked.connect(lambda _=False: _register(name_edit.text(), url_edit.text(), engine="local_tts"))
        close_btn.clicked.connect(dialog.accept)
        layout.addWidget(manual)
        dialog.exec()

    def _cancel_task(self, task: dict[str, Any]) -> None:
        task_id = str(task.get("id") or "")
        if not task_id:
            return
        if not self._confirm(
            "取消任务",
            "确定取消该任务吗？已完成的步骤会保留，未完成的镜头可之后重跑。",
            "取消任务",
            danger=True,
        ):
            return

        def _work() -> dict[str, Any]:
            return self._drama.cancel_task(task_id)

        def _ok(_result: Any) -> None:
            self.notify("任务已取消", "info", 2200)
            self._reload_project_state()

        def _err(message: str) -> None:
            self.notify(f"取消失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _confirm_delete_approved(self, preview: dict[str, Any]) -> bool:
        """Second-confirmation dialog for projects containing approved assets.

        The delete button stays disabled until the user checks the warning
        checkbox and types the project title verbatim.  Returns True only on
        explicit confirmation; a "keep approved" branch is intentionally not
        offered from this destructive action.
        """

        title = str(preview.get("title") or "未命名项目")
        approved_chars = int(preview.get("characters_approved") or 0)
        approved_assets = int(preview.get("assets_approved") or 0)
        dialog = QDialog(self)
        dialog.setWindowTitle("删除定稿项目 · 二次确认")
        dialog.resize(460, 320)
        layout = QVBoxLayout(dialog)

        layout.addWidget(
            label(
                "该项目包含已定稿资产，删除后无法找回：",
                "warn",
                wrap=True,
            )
        )
        summary = QPlainTextEdit()
        summary.setReadOnly(True)
        summary.setPlainText(
            "\n".join(
                [
                    f"项目：《{title}》",
                    f"定稿角色 {approved_chars} 个 · 定稿资产 {approved_assets} 个",
                    f"将删除产物文件 {preview.get('file_count', 0)} 个，"
                    f"占用 {_fmt_bytes(preview.get('storage_bytes') or 0)}；"
                    f"剧集 {preview.get('episodes', 0)} 集、镜头 {preview.get('shots', 0)} 个、"
                    f"成片 / 导出 {preview.get('exports', 0)} 份。",
                    "同时删除全部产物文件、任务记录与日志，操作不可恢复。",
                ]
            )
        )
        layout.addWidget(summary)

        ack = QCheckBox("我已知晓将删除定稿角色 / 定稿资产，且无法找回")
        layout.addWidget(ack)
        layout.addWidget(label("请输入项目标题以确认删除：", "small"))
        title_input = QLineEdit()
        title_input.setPlaceholderText(title)
        layout.addWidget(title_input)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText("确认删除定稿项目")
        ok_btn.setEnabled(False)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def _refresh(*_args: Any) -> None:
            ready = ack.isChecked() and title_input.text().strip() == title
            ok_btn.setEnabled(ready)

        ack.toggled.connect(_refresh)
        title_input.textChanged.connect(_refresh)
        buttons.accepted.connect(dialog.accept)
        _refresh()
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _delete_project(self, project_id: str) -> None:
        try:
            preview = self._drama.project_delete_preview(project_id)
        except drama_models.DramaError as exc:
            self.notify(f"无法读取项目：{exc}", "error", 3200)
            return
        title = str(preview.get("title") or "未命名项目")
        lines = [
            f"项目：《{title}》",
            f"将删除产物文件 {preview['file_count']} 个，占用 {_fmt_bytes(preview['storage_bytes'])}；",
            f"包含角色 {preview['characters']} 个（其中定稿 {preview['characters_approved']} 个）、"
            f"资产 {preview.get('assets', 0)} 个（其中定稿 {preview.get('assets_approved', 0)} 个）、"
            f"剧集 {preview['episodes']} 集、镜头 {preview['shots']} 个、成片 / 导出 {preview['exports']} 份。",
            "同时删除该项目的全部产物文件、任务记录与日志，操作不可恢复。",
        ]
        requires_approved_confirm = bool(preview.get("has_approved"))
        if requires_approved_confirm:
            lines.append("注意：该项目含已拍板定稿的角色 / 资产，需要二次确认。")
            confirmed = self._confirm_delete_approved(preview)
        else:
            confirmed = self._confirm(
                "删除项目",
                "\n".join(lines),
                "确认删除",
                danger=True,
            )
        if not confirmed:
            return

        def _work() -> bool:
            # 用户已在上方完成可见确认；现在才签发绑定本项目的一次性服务层令牌。
            token = self._drama.issue_delete_token(project_id, force_approved=requires_approved_confirm)
            return bool(
                self._drama.delete_project(
                    project_id,
                    confirm_approved=requires_approved_confirm,
                    confirm_token=token,
                )
            )

        def _ok(removed: Any) -> None:
            if removed:
                self.notify("项目及其产物已删除", "success", 2600)
                if self._project_id == project_id:
                    self._project_id = None
                    self._project = None
                    self._current_episode = None
                self.reload(quiet=True)
            else:
                self.notify("项目不存在或已被删除", "warn", 2200)

        def _err(message: str) -> None:
            self.notify(f"删除失败：{message}", "error", 3200)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _reload_project_state(self) -> None:
        """Synchronously re-read the selected project and repaint (small data)."""

        if not self._project_id:
            return
        try:
            self._project = self._drama.get_project(self._project_id)
            self._progress = self._drama.progress(self._project_id)
            self._tasks = self._drama.list_tasks(self._project_id, limit=10)
            self._logs = self._drama.project_logs(self._project_id, limit=30)
            self._ensure_current_episode(self._project)
        except drama_models.DramaError:
            self._project = None
            self._project_id = None
            self._current_episode = None
        self._render()

    def _ensure_current_episode(self, project: dict[str, Any] | None) -> None:
        """Keep the selected episode across refreshes; fall back to the first one."""

        episodes = (project or {}).get("episodes") or []
        ids = [str(ep.get("id") or "") for ep in episodes]
        if not ids:
            self._current_episode = None
            return
        if self._current_episode not in ids:
            self._current_episode = ids[0]

    def _current_episode_obj(self) -> dict[str, Any] | None:
        episodes = (self._project or {}).get("episodes") or []
        if not episodes:
            return None
        for episode in episodes:
            if str(episode.get("id") or "") == self._current_episode:
                return episode
        return episodes[0]

    def _confirm(self, title: str, text: str, ok: str = "确定", *, danger: bool = False) -> bool:
        ctx = self.ctx
        if ctx is not None and hasattr(ctx, "confirm"):
            try:
                return bool(ctx.confirm(title, text, ok, danger=danger))
            except TypeError:
                return bool(ctx.confirm(title, text, ok))
        answer = QMessageBox.question(
            self,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _set_busy(self, action: str, busy: bool) -> None:
        btn = self._action_buttons.get(action)
        if btn is None:
            return
        if busy:
            if btn.property("_idle_text") is None:
                btn.setProperty("_idle_text", btn.text())
            btn.setEnabled(False)
            return
        original = btn.property("_idle_text")
        if isinstance(original, str):
            btn.setText(original)
            btn.setProperty("_idle_text", None)
        btn.setEnabled(True)

    def _run_action(
        self,
        action: str,
        fn: Callable[[], Any],
        on_ok: Callable[[Any], None],
        on_err: Callable[[str], None],
    ) -> None:
        self._set_busy(action, True)

        def _ok(result: Any) -> None:
            self._set_busy(action, False)
            on_ok(result)

        def _err(message: str) -> None:
            self._set_busy(action, False)
            on_err(message)

        run_task(fn, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- render
    def _render(self) -> None:
        # 页面隐藏期间不重建界面：后台刷新只更新数据，回到页面时再统一绘制。
        if self._hidden:
            return
        self.clear()
        self._action_buttons.clear()
        self._shot_buttons.clear()
        if self._mode == "simple":
            self._render_wizard()
            self.add_stretch()
            return
        self._render_header()
        self._render_interrupted_banner()
        if not self._projects:
            self._render_empty()
            self.add_stretch()
            return
        self._render_library()
        if self._project is not None:
            self._render_overview()
            self._render_routing()
            self._render_setup()
            self._render_stages()
            self._render_board()
            self._render_assets_panel()
            self._render_tasks_logs()
            self._render_templates()
        self.add_stretch()

    def _render_interrupted_banner(self) -> None:
        """「继续上次」横幅：被中断 / 失败后未完成的项目，一键回到续跑流程。"""

        if not self._interrupted:
            return
        card = Card()
        card.box.addWidget(label("上次制作被中断", "h3"))
        for item in self._interrupted:
            pid = str(item.get("project_id") or "")
            title = str(item.get("title") or "未命名项目")
            stage_label = str(item.get("stage_label") or "未完成阶段")
            done = int(item.get("shots_done") or 0)
            total = int(item.get("shots_total") or 0)
            failed = int(item.get("shots_failed") or 0)
            summary = f"《{title}》· 在「{stage_label}」中断，已完成 {done}/{total} 镜头"
            if failed:
                summary += f" · {failed} 镜头失败"
            row = QHBoxLayout()
            row.addWidget(label(summary, "small", wrap=True), 1)
            if pid == self._project_id:
                btn = make_button("继续上次", "primary", size="xs", icon_name="play")
                btn.clicked.connect(self.continue_project)
            else:
                btn = make_button("继续", "secondary", size="xs")
                btn.clicked.connect(lambda _=False, p=pid: self.select_project(p))
            row.addWidget(btn, 0)
            card.box.addLayout(row)
        card.box.addWidget(label("已完成的步骤会保留；失败镜头可在续跑后用「重跑失败镜头」处理。", "muted", wrap=True))
        self.body.addWidget(card)

    def _render_header(self) -> None:
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("AI 漫剧", "h2"))
        preview_mode = bool(self._capabilities.get("preview_mode"))
        if preview_mode:
            top.addWidget(badge("占位预览模式", "amber"))
        top.addStretch(1)
        new_btn = make_button("新建项目", "primary", size="sm", icon_name="deploy")
        new_btn.setToolTip(
            "一键创建空白项目（未命名漫剧 + 1 个空白剧集）并进入详情，之后在「项目设定」里随时选题材与生成分镜"
        )
        new_btn.clicked.connect(self.quick_create_blank_project)
        tpl_btn = make_button("从模板新建", "secondary", size="sm", icon_name="layers")
        tpl_btn.setToolTip("次要入口：一次性选题材 / 项目模板 / 梗概，直接按模板生成分镜")
        tpl_btn.clicked.connect(self._open_new_project)
        import_btn = make_button("导入项目", "secondary", size="sm", icon_name="external")
        import_btn.clicked.connect(self.import_project)
        refresh_btn = make_button("刷新", "ghost", size="sm", icon_name="refresh")
        refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        top.addWidget(new_btn)
        top.addWidget(tpl_btn)
        top.addWidget(import_btn)
        top.addWidget(refresh_btn)
        card.box.addLayout(top)

        cap_host = QWidget()
        cap_row = FlowLayout(cap_host, margin=0, h_spacing=6, v_spacing=6)
        for kind in drama_models.PROVIDER_KINDS:
            info = self._capabilities.get(kind) or {}
            name = str(info.get("label") or kind)
            available = bool(info.get("available"))
            cap_badge = badge(name, "green" if available else "gray")
            tip = str(info.get("detail") or "")
            hint = str(info.get("hint") or "")
            if hint:
                tip = f"{tip}\n怎么准备：{hint}" if tip else f"怎么准备：{hint}"
            cap_badge.setToolTip(tip)
            cap_row.addWidget(cap_badge)
            if info.get("simulated"):
                cap_row.addWidget(badge("占位预览", "amber"))
        card.box.addWidget(cap_host)

        if preview_mode:
            card.box.addWidget(
                label(
                    "当前是预览模式：还没准备好的环节只显示占位内容，不会假装已经生成。",
                    "muted",
                    wrap=True,
                )
            )
        self._render_prep_banner(card)
        self.body.addWidget(card)

    def _render_empty(self) -> None:
        card = Card()
        card.box.addWidget(label("还没有 AI 漫剧项目", "h2"))
        card.box.addWidget(
            label(
                "点「新建项目」即可一键建好空白项目（默认标题「未命名漫剧」、1 个空白剧集），"
                "进入详情后再选题材、写梗概并生成分镜；也可以「从模板新建」或导入已有项目包。",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        new_btn = make_button("新建项目", "primary", size="sm")
        new_btn.clicked.connect(self.quick_create_blank_project)
        tpl_btn = make_button("从模板新建", "secondary", size="sm")
        tpl_btn.clicked.connect(self._open_new_project)
        import_btn = make_button("导入项目", "secondary", size="sm")
        import_btn.clicked.connect(self.import_project)
        row.addWidget(new_btn)
        row.addWidget(tpl_btn)
        row.addWidget(import_btn)
        row.addStretch(1)
        card.box.addLayout(row)
        self.body.addWidget(card)

    def _render_library(self) -> None:
        self.body.addWidget(label("项目库", "h3"))
        for summary in self._projects:
            self.body.addWidget(self._project_card(summary))

    def _project_meta_line(self, summary: dict[str, Any]) -> str:
        genre = str(summary.get("genre_name") or summary.get("genre") or "").strip() or "尚未选择题材"
        episodes = int(summary.get("episodes") or 0)
        shots = int(summary.get("shots") or 0)
        characters = int(summary.get("characters") or 0)
        assets = int(summary.get("assets") or 0)
        size = _fmt_bytes(summary.get("storage_bytes"))
        return f"题材：{genre} · 集数 {episodes} · 镜头 {shots} · 角色 {characters} · 资产 {assets} · 占用 {size}"

    def _project_card(self, summary: dict[str, Any]) -> Card:
        card = Card(flat=True, margins=(14, 12, 14, 12), spacing=6)
        row = QHBoxLayout()
        pid = str(summary.get("id") or "")
        row.addWidget(label(str(summary.get("title") or "未命名项目"), "h3"), 1)
        if pid and pid == self._project_id:
            row.addWidget(badge("当前打开", "green"))
        if summary.get("needs_genre"):
            row.addWidget(badge("待选题材", "amber"))
        if summary.get("preview_only"):
            row.addWidget(badge("占位预览", "amber"))
        failed = int(summary.get("shots_failed") or 0)
        if failed:
            row.addWidget(badge(f"{failed} 镜头失败", "red"))
        pending = int(summary.get("pending_approval") or 0)
        if pending:
            row.addWidget(badge(f"待拍板 {pending}", "cyan"))
        card.box.addLayout(row)
        card.box.addWidget(label(self._project_meta_line(summary), "small", wrap=True))
        percent = int(summary.get("percent") or 0)
        card.box.addWidget(ProgressBar(percent, "lime" if percent >= 100 else "cyan"))
        sub = QHBoxLayout()
        stage = str(summary.get("current_stage") or "")
        stage_label = drama_models.STAGE_LABELS.get(stage, "—") if stage else "已完成"
        sub.addWidget(label(f"当前阶段：{stage_label}", "small"))
        sub.addStretch(1)
        sub.addWidget(label(f"更新于 {fmt_time(summary.get('updated_at'))}", "small"))
        card.box.addLayout(sub)
        btn_row = QHBoxLayout()
        btn = make_button("打开项目", "ghost", size="xs")
        btn.clicked.connect(lambda _=False, p=pid: self.select_project(p))
        btn_row.addWidget(btn)
        folder_btn = make_button("打开文件夹", "ghost", size="xs")
        directory = self._project_dir(pid)
        folder_btn.setEnabled(directory is not None and directory.is_dir())
        folder_btn.clicked.connect(lambda _=False, p=pid: self._open_project_folder(p))
        btn_row.addWidget(folder_btn)
        delete_btn = make_button("删除项目", "ghost", size="xs")
        delete_btn.setProperty("danger", True)
        delete_btn.clicked.connect(lambda _=False, p=pid: self._delete_project(p))
        btn_row.addWidget(delete_btn)
        btn_row.addStretch(1)
        card.box.addLayout(btn_row)
        return card

    def select_project(self, project_id: str) -> None:
        if not project_id:
            return
        if project_id != self._project_id:
            self._current_episode = None
            self._setup_choice = None
        self._project_id = project_id
        self.reload(quiet=True)

    # ------------------------------------------------- simple 模式向导视图
    def _render_wizard(self) -> None:
        """简单模式独立向导：一句话想法 + 题材 → 默认参数 → 一键生成 → 进度 → 继续 / 重新生成。"""

        # 已有项目时按进度恢复向导状态（完成 / 进行中）。
        if self._wizard_state == "form" and self._project is not None:
            progress = self._progress or {}
            self._wizard_state = "done" if int(progress.get("percent") or 0) >= 100 else "working"

        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("AI 漫剧", "h2"))
        top.addWidget(badge("简单模式", "green"))
        top.addStretch(1)
        refresh_btn = make_button("刷新", "ghost", size="sm", icon_name="refresh")
        refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        top.addWidget(refresh_btn)
        card.box.addLayout(top)
        card.box.addWidget(label("一句话想法 + 选择题材，其余参数自动取默认值，一键开始生成。", "muted", wrap=True))
        self.body.addWidget(card)
        self._render_simple_routing_notice()

        if self._wizard_state == "working" and self._wizard_finished():
            self._wizard_state = "done"
            self._wz_stop_polling()

        if self._wizard_state == "form":
            self._wz_render_form()
        elif self._wizard_state == "working":
            self._wz_render_progress()
        elif self._wizard_state == "done":
            self._wz_render_done()
        else:
            self._wz_render_error()

    def _wz_render_form(self) -> None:
        prep_card = Card()
        self._render_simple_prep(prep_card)
        if self._missing_caps():
            self.body.addWidget(prep_card)

        card = Card()
        card.box.addWidget(label("一句话想法", "h3"))
        self._wz_idea = QPlainTextEdit()
        self._wz_idea.setPlaceholderText(
            "用一句话说说你想做的漫剧，例如：重回被陷害的那一天，她要把欠下的债连本带利讨回来"
        )
        self._wz_idea.setFixedHeight(84)
        card.box.addWidget(self._wz_idea)

        card.box.addWidget(label("选择题材", "h3"))
        self._wz_genre_combo = QComboBox()
        self._wz_genre_combo.setMinimumWidth(260)
        for genre in self._genre_list():
            gid = str(genre.get("id") or "")
            if not gid:
                continue
            source_label = str(genre.get("source_label") or ("内置" if genre.get("builtin") else "自定义"))
            self._wz_genre_combo.addItem(f"{genre.get('name') or gid} · {source_label}", gid)
        if self._wz_genre_combo.count() == 0:
            self._wz_genre_combo.addItem("（暂无可选题材）", "")
        card.box.addWidget(self._wz_genre_combo)

        self._wz_genre_hint = label("", "small", wrap=True)
        card.box.addWidget(self._wz_genre_hint)
        self._wz_genre_combo.currentIndexChanged.connect(lambda _idx: self._wz_update_genre_hint())
        self._wz_update_genre_hint()

        card.box.addWidget(label("不用调参数，默认设置就够用。", "muted", wrap=True))
        row = QHBoxLayout()
        missing = self._missing_caps()
        if missing:
            preview_btn = make_button("先看看预览效果", "ghost", size="sm")
            preview_btn.setToolTip("先看预览效果；准备好环境后再生成正式成片")
            preview_btn.clicked.connect(self._wizard_start)
            row.addWidget(preview_btn)
        else:
            self._wz_generate_btn = make_button("一键生成", "primary", size="sm", icon_name="play")
            self._wz_generate_btn.clicked.connect(self._wizard_start)
            row.addWidget(self._wz_generate_btn)
        row.addStretch(1)
        card.box.addLayout(row)
        if not missing:
            card.box.addWidget(label(SIMPLE_LOCAL_NOTE, "muted", wrap=True))
        self.body.addWidget(card)

    def _wz_update_genre_hint(self) -> None:
        if self._wz_genre_hint is None or self._wz_genre_combo is None:
            return
        genre = self._genre_by_id(str(self._wz_genre_combo.currentData() or ""))
        if genre is None:
            self._wz_genre_hint.setText("")
            return
        parts = [str(genre.get("description") or "").strip()]
        tags = [str(t) for t in (genre.get("tags") or [])]
        if tags:
            parts.append("标签：" + "、".join(tags))
        self._wz_genre_hint.setText("　".join(p for p in parts if p))

    def _wz_render_progress(self) -> None:
        progress = self._progress or {}
        percent = int(progress.get("percent") or 0)
        stage = str(progress.get("current_stage") or "")
        stage_label = drama_models.STAGE_LABELS.get(stage, "—") if stage else "—"
        shots_done = int(progress.get("shots_done") or 0)
        shots_total = int(progress.get("shots_total") or 0)
        failed = int(progress.get("shots_failed") or 0)

        card = Card()
        card.box.addWidget(label("正在生成…", "h3"))
        status_line = f"当前阶段：{stage_label} · 镜头 {shots_done}/{shots_total}"
        if failed:
            status_line += f" · 失败 {failed}"
        card.box.addWidget(label(status_line, "small", wrap=True))
        card.box.addWidget(ProgressBar(percent, "lime" if percent >= 100 else "cyan"))

        message, speed_text = self._wizard_latest_progress()
        if message:
            card.box.addWidget(label(message, "small", wrap=True))
        if speed_text:
            card.box.addWidget(label(speed_text, "small", wrap=True))
        latest_log = self._logs[0] if self._logs else None
        if latest_log:
            card.box.addWidget(label(str(latest_log.get("message") or ""), "muted", wrap=True))
        if self._wizard_error:
            card.box.addWidget(label(self._wizard_error, "error", wrap=True))
        self.body.addWidget(card)

    def _wz_render_done(self) -> None:
        progress = self._progress or {}
        percent = int(progress.get("percent") or 0)
        shots_done = int(progress.get("shots_done") or 0)
        shots_total = int(progress.get("shots_total") or 0)
        failed = int(progress.get("shots_failed") or 0)
        title = str((self._project or {}).get("title") or "未命名漫剧")

        card = Card()
        card.box.addWidget(label("制作完成", "h3"))
        summary = f"《{title}》· 镜头 {shots_done}/{shots_total}"
        if failed:
            summary += f" · 失败 {failed}"
        card.box.addWidget(label(summary, "small", wrap=True))
        card.box.addWidget(ProgressBar(percent, "lime"))
        preview = 0
        if self._tasks:
            result_info = self._tasks[0].get("result") or {}
            preview = int(result_info.get("preview") or 0)
        if preview:
            card.box.addWidget(
                label(
                    "有几项制作环境还没准备好，这次先给你看的是预览效果，不是正式成片；准备好后再生成就会出正式结果。",
                    "muted",
                    wrap=True,
                )
            )
        card.box.addWidget(label(SIMPLE_LOCAL_NOTE, "muted", wrap=True))
        message, _speed = self._wizard_latest_progress()
        if message:
            card.box.addWidget(label(message, "muted", wrap=True))

        row = QHBoxLayout()
        self._wz_continue_btn = make_button("继续生成下一集 / 下一段", "primary", size="sm", icon_name="play")
        self._wz_continue_btn.clicked.connect(self._wizard_continue)
        self._wz_rerun_btn = make_button("重新生成", "secondary", size="sm", icon_name="refresh")
        self._wz_rerun_btn.setToolTip("新建一个项目并重新生成；旧项目会保留在项目库中")
        self._wz_rerun_btn.clicked.connect(self._wizard_regenerate)
        row.addWidget(self._wz_continue_btn)
        row.addWidget(self._wz_rerun_btn)
        row.addStretch(1)
        card.box.addLayout(row)
        self.body.addWidget(card)

    def _wz_render_error(self) -> None:
        card = Card()
        card.box.addWidget(label("生成失败", "h3"))
        card.box.addWidget(label(self._wizard_error or "生成过程中出现未知错误。", "error", wrap=True))
        row = QHBoxLayout()
        self._wz_retry_btn = make_button("重试", "primary", size="sm", icon_name="refresh")
        self._wz_retry_btn.clicked.connect(self._wizard_retry)
        row.addWidget(self._wz_retry_btn)
        row.addStretch(1)
        card.box.addLayout(row)
        self.body.addWidget(card)

    def _wizard_latest_progress(self) -> tuple[str, str]:
        """Latest task progress message;透传已用时 / 预计剩余时间文本（若任务元数据里有）。"""

        task = self._tasks[0] if self._tasks else None
        if not task:
            return "", ""
        prog = task.get("progress") or {}
        message = str(prog.get("message") or "")
        elapsed = str(prog.get("elapsed_text") or "")
        eta = str(prog.get("eta_text") or prog.get("eta") or "")
        parts = [f"已用时 {elapsed}" if elapsed else "", eta]
        speed_text = " · ".join(p for p in parts if p)
        return message, speed_text

    def _wizard_busy_task(self) -> bool:
        return any(str(task.get("status") or "") in {"queued", "running"} for task in self._tasks)

    def _wizard_finished(self) -> bool:
        # 后台任务仍在执行期间不提前判定完成，避免任务列表尚未刷新时被误判为结束。
        if self._wizard_busy:
            return False
        progress = self._progress or {}
        if int(progress.get("percent") or 0) >= 100:
            return True
        return not self._wizard_busy_task()

    def _wizard_start(self) -> None:
        if self._wizard_busy:
            return
        idea = self._wz_idea.toPlainText().strip() if self._wz_idea is not None else self._wizard_idea
        genre_id = (
            str(self._wz_genre_combo.currentData() or "") if self._wz_genre_combo is not None else self._wizard_genre
        )
        if not idea:
            self.notify("先用一句话描述你想做的漫剧", "warn", 2600)
            return
        if not genre_id:
            self.notify("请先选择题材", "warn", 2600)
            return
        self._wizard_idea = idea
        self._wizard_genre = genre_id
        self._wizard_episode_added = False
        self._wizard_busy = True
        self._wizard_state = "working"
        self._wizard_error = ""
        self._wizard_last_action = "create"
        self._render_wizard()
        run_task(
            lambda: self._wizard_build_and_run(idea, genre_id),
            on_ok=self._wizard_after_ok,
            on_err=self._wizard_after_err,
        )
        self._wz_start_polling()

    def _wizard_build_and_run(self, idea: str, genre_id: str) -> dict[str, Any]:
        # 默认参数：标题留空（服务回落默认名）、1 集、不覆盖风格包 / 模板；模型、分辨率、
        # 分镜数、时长、配音等全部沿用服务默认值，不向用户暴露。
        project = self._drama.create_project({"title": "", "genre": genre_id, "premise": idea, "episodes": 1})
        pid = str(project.get("id") or "")
        if drama_models.shot_total(project) == 0:
            self._drama.apply_genre(pid, {"genre": genre_id, "mode": "replace", "premise": idea})
            project = self._drama.get_project(pid)
        result = self._drama.continue_project(pid, skip_stages=list(SIMPLE_SKIP_STAGES))
        return {"project_id": pid, "result": result}

    def _wizard_after_ok(self, result: Any) -> None:
        data = result if isinstance(result, dict) else {}
        pid = str(data.get("project_id") or "")
        if pid:
            self._project_id = pid
            self._current_episode = None
        self._wizard_busy = False
        self._wizard_episode_added = False
        self._wz_stop_polling()
        with suppress(drama_models.DramaError):
            self._projects = self._drama.list_projects()
        self._reload_project_state()
        self._wizard_state = "done"
        task_raw = data.get("result")
        task: dict[str, Any] = task_raw if isinstance(task_raw, dict) else {}
        result_info: dict[str, Any] = task.get("result") or {}
        preview = int(result_info.get("preview") or 0)
        message = str(result_info.get("message") or "制作完成")
        self.notify(
            f"{message}（其中 {preview} 项还是预览效果）" if preview else message,
            "success",
            3000,
        )
        self._render_wizard()

    def _wizard_after_err(self, message: str) -> None:
        self._wizard_busy = False
        self._wz_stop_polling()
        self._wizard_state = "error"
        self._wizard_error = message
        self._render_wizard()

    def _wizard_continue(self) -> None:
        if self._wizard_busy:
            return
        if not self._project_id:
            self.notify("项目还没准备好，请先点「重新生成」创建项目。", "warn", 2800)
            return
        if not self._wizard_episode_added:
            episode = self.add_episode(title="", summary="", scenes_source="genre")
            if episode is None:
                return
            self._wizard_episode_added = True
        self._wizard_busy = True
        self._wizard_state = "working"
        self._wizard_error = ""
        self._wizard_last_action = "continue"
        self._render_wizard()
        run_task(
            lambda: self._drama.continue_project(self._project_id, skip_stages=list(SIMPLE_SKIP_STAGES)),
            on_ok=self._wizard_after_ok,
            on_err=self._wizard_after_err,
        )
        self._wz_start_polling()

    def _wizard_regenerate(self) -> None:
        self._wz_stop_polling()
        self._wizard_busy = False
        self._wizard_state = "form"
        self._wizard_error = ""
        self._wizard_last_action = "create"
        self._wizard_idea = ""
        self._wizard_genre = ""
        self._wizard_episode_added = False
        self._project_id = None
        self._project = None
        self._current_episode = None
        self.reload(quiet=True)
        self._render_wizard()

    def _wizard_retry(self) -> None:
        if self._wizard_last_action == "continue":
            self._wizard_continue()
        else:
            self._wizard_start()

    def _wz_start_polling(self) -> None:
        if self._wz_timer is None:
            self._wz_timer = QTimer(self)
            self._wz_timer.setInterval(1500)
            self._wz_timer.timeout.connect(lambda: self.reload(quiet=True))
        self._wz_timer.start()

    def _wz_stop_polling(self) -> None:
        if self._wz_timer is not None:
            self._wz_timer.stop()

    # ------------------------------------------------------------- detail: overview
    def _render_overview(self) -> None:
        project = self._project or {}
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label(str(project.get("title") or "未命名项目"), "h2"))
        genre_id = str(project.get("genre") or "").strip()
        genre_info = self._genre_by_id(genre_id) if genre_id else None
        if genre_id:
            top.addWidget(badge(f"题材 {genre_info.get('name') if genre_info else genre_id}", "gray"))
            if genre_info is not None:
                source_label = str(
                    genre_info.get("source_label") or ("内置" if genre_info.get("builtin") else "自定义")
                )
                top.addWidget(badge(source_label, "gray" if genre_info.get("builtin") else "purple"))
        else:
            top.addWidget(badge("尚未选择题材", "amber"))
        style = project.get("style") or {}
        pack = str(style.get("style_pack") or "—")
        top.addWidget(badge(f"风格包 {pack}", "cyan"))
        episodes = project.get("episodes") or []
        top.addWidget(badge(f"{len(episodes)} 集", "gray"))
        top.addStretch(1)
        edit_btn = make_button("编辑信息", "ghost", size="sm")
        edit_btn.setToolTip("修改项目标题、题材、梗概与备注（随时可改）")
        edit_btn.clicked.connect(self.open_edit_project)
        top.addWidget(edit_btn)
        card.box.addLayout(top)

        if not genre_id:
            card.box.addWidget(
                label(
                    f"{NEEDS_GENRE_HINT} —— 在下方「项目设定 / 题材与分镜」里选择内置或自定义题材，"
                    "点「应用题材并生成分镜」即可。",
                    "warn",
                    wrap=True,
                )
            )
        synopsis = str(project.get("logline") or project.get("synopsis") or "")
        if synopsis:
            card.box.addWidget(label(synopsis, "muted", wrap=True))
        notes = str(project.get("notes") or "")
        if notes:
            card.box.addWidget(label(f"备注：{notes}", "small", wrap=True))
        card.box.addWidget(label(PROJECT_EDITABLE_HINT, "small", wrap=True))

        row = QHBoxLayout()
        row.setSpacing(8)
        continue_btn = make_button("继续制作", "primary", size="sm", icon_name="play")
        continue_btn.clicked.connect(self.continue_project)
        rerun_btn = make_button("重跑失败镜头", "secondary", size="sm", icon_name="refresh")
        rerun_btn.clicked.connect(self.rerun_failed)
        checklist_btn = make_button("成片清单预览", "secondary", size="sm", icon_name="book")
        checklist_btn.clicked.connect(self.show_checklist)
        export_btn = make_button("导出项目", "ghost", size="sm", icon_name="export")
        export_btn.clicked.connect(self.export_project)
        prompts_btn = make_button("重新生成提示词", "ghost", size="sm", icon_name="bolt")
        prompts_btn.clicked.connect(self.regenerate_prompts)
        storyboard_btn = make_button("重新生成分镜", "ghost", size="sm", icon_name="layers")
        storyboard_btn.clicked.connect(self.generate_storyboard)
        folder_btn = make_button("打开文件夹", "ghost", size="sm", icon_name="folder")
        folder_btn.clicked.connect(lambda: self._open_project_folder(self._project_id or ""))
        delete_btn = make_button("删除项目", "ghost", size="sm")
        delete_btn.clicked.connect(lambda: self._delete_project(self._project_id or ""))
        for action, btn in (
            ("continue", continue_btn),
            ("rerun", rerun_btn),
            ("checklist", checklist_btn),
            ("export", export_btn),
            ("prompts", prompts_btn),
            ("storyboard", storyboard_btn),
        ):
            self._action_buttons[action] = btn
            row.addWidget(btn)
        row.addWidget(folder_btn)
        row.addWidget(delete_btn)
        row.addStretch(1)
        card.box.addLayout(row)
        self._render_overview_cloud_notice(card)
        self.body.addWidget(card)

    # ------------------------------------------------------------- routing: local / cloud
    def _routing_data(self) -> dict[str, Any] | None:
        """Read the stage routing options from the backend; tolerate missing / failing backend."""

        if not self._project_id:
            return None
        fetch = getattr(self._drama, "routing_options", None)
        if not callable(fetch):
            return None
        try:
            data = fetch(self._project_id)
        except drama_models.DramaError:
            return None
        return data if isinstance(data, dict) else None

    def _cloud_stage_labels(self, routing: dict[str, Any], active_ids: list[str]) -> list[str]:
        """Human labels for the stages currently routed to the cloud."""

        stages = routing.get("stages") or []
        by_id = {str(s.get("stage")): s for s in stages}
        labels: list[str] = []
        for sid in active_ids:
            stage = by_id.get(str(sid))
            if stage is None:
                continue
            labels.append(str(stage.get("label") or drama_models.STAGE_LABELS.get(str(sid), sid)))
        if labels:
            return labels
        for stage in stages:
            if str(stage.get("mode") or "local") == "cloud":
                labels.append(str(stage.get("label") or stage.get("stage")))
        return labels

    def _render_overview_cloud_notice(self, card: Card) -> None:
        """Warn next to the continue buttons when any stage is routed to an external service."""

        routing = self._routing_data()
        if not routing or not routing.get("has_cloud_routes"):
            return
        labels = self._cloud_stage_labels(routing, [str(s) for s in (routing.get("active_cloud_stages") or [])])
        target = "、".join(labels) if labels else "部分环节"
        card.box.addWidget(label(f"已启用云端：{target}（对应素材将发送到外部服务）", "warn", wrap=True))

    def _render_routing(self) -> None:
        """专业模式：逐环节选择本机 / 云端模型路由（简单模式不展示完整配置面板）。"""

        routing = self._routing_data()
        if routing is None:
            return
        stages = routing.get("stages") or []
        if not stages:
            return
        endpoints = routing.get("endpoints") or []
        self._route_eligible = [ep for ep in endpoints if ep.get("cloud_eligible") and ep.get("enabled")]
        has_cloud = bool(routing.get("has_cloud_routes"))
        active_ids = [str(s) for s in (routing.get("active_cloud_stages") or [])]

        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("分环节模型路由", "h3"))
        top.addStretch(1)
        if has_cloud:
            top.addWidget(badge("已启用云端", "red"))
        card.box.addLayout(top)

        notice = str(routing.get("external_notice") or "").strip()
        if notice:
            card.box.addWidget(label(notice, "muted", wrap=True))

        cloud_labels = self._cloud_stage_labels(routing, active_ids)
        if has_cloud and cloud_labels:
            card.box.addWidget(
                label(f"已启用云端：{'、'.join(cloud_labels)}（素材将发送到外部服务）", "warn", wrap=True)
            )

        if not self._route_eligible:
            card.box.addWidget(
                label(
                    "当前没有可用的公网外部模型服务；可到「设置 → 外部模型服务」添加兼容 OpenAI 的服务后再选择云端。",
                    "muted",
                    wrap=True,
                )
            )
            guide_row = QHBoxLayout()
            guide_btn = make_button("前往添加外部模型服务", "secondary", size="xs", icon_name="settings")
            guide_btn.setToolTip("跳转到设置页的外部模型服务配置")
            guide_btn.clicked.connect(lambda: self._navigate_prep("voice"))
            guide_row.addWidget(guide_btn)
            guide_row.addStretch(1)
            card.box.addLayout(guide_row)

        self._route_rows = []
        for stage in stages:
            self._routing_stage_row(card, stage)
        self.body.addWidget(card)

    def _eligible_endpoint(self, endpoint_id: str) -> dict[str, Any] | None:
        for ep in getattr(self, "_route_eligible", []) or []:
            if str(ep.get("id") or "") == endpoint_id:
                return ep
        return None

    def _routing_stage_row(self, card: Card, stage: dict[str, Any]) -> None:
        stage_id = str(stage.get("stage") or "")
        label_text = str(stage.get("label") or drama_models.STAGE_LABELS.get(stage_id, stage_id))
        mode = str(stage.get("mode") or "local")
        supported = bool(stage.get("cloud_supported"))
        local_ready = bool(stage.get("local_ready"))
        cloud_ready = bool(stage.get("cloud_ready"))
        note = str(stage.get("note") or "")

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label(label_text, "small"), 1)
        if not supported:
            head.addWidget(badge("仅本机", "gray"), 0)
        elif mode == "cloud":
            head.addWidget(badge("云端", "red"), 0)
        else:
            head.addWidget(badge("本机", "green"), 0)
        status_parts: list[str] = []
        if local_ready:
            status_parts.append("本机可用")
        if cloud_ready:
            status_parts.append("云端可用")
        if note:
            status_parts.append(note)
        if status_parts:
            head.addWidget(label(" · ".join(status_parts), "muted"), 0)
        card.box.addLayout(head)

        mode_combo = QComboBox()
        mode_combo.addItem("本机", "local")
        mode_combo.addItem("云端", "cloud")
        if mode == "cloud":
            mode_combo.setCurrentIndex(1)
        if not supported:
            cloud_idx = mode_combo.findData("cloud")
            mode_model = mode_combo.model()
            if isinstance(mode_model, QStandardItemModel):
                cloud_item = mode_model.item(cloud_idx)
                if cloud_item is not None:
                    cloud_item.setEnabled(False)

        endpoint_combo = QComboBox()
        endpoint_combo.setMinimumWidth(200)
        current_ep = str(stage.get("endpoint_id") or "")
        for ep in self._route_eligible:
            ep_id = str(ep.get("id") or "")
            models = [str(m) for m in (ep.get("models") or [])]
            hint = " · ".join(models[:3])
            text = str(ep.get("name") or ep_id) + (f"（{hint}）" if hint else "")
            endpoint_combo.addItem(text, ep_id)
        ep_idx = endpoint_combo.findData(current_ep)
        if ep_idx >= 0:
            endpoint_combo.setCurrentIndex(ep_idx)

        model_combo = QComboBox()
        model_combo.setEditable(True)
        model_combo.setMinimumWidth(180)
        self._populate_route_models(model_combo, endpoint_combo, stage)

        voice_edit: QLineEdit | None = None
        if stage_id == "voice":
            voice_edit = QLineEdit(str(stage.get("voice") or ""))
            voice_edit.setPlaceholderText("音色 / 音色名称（可留空）")

        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        ctrl.addWidget(label("运行方式", "small"), 0)
        ctrl.addWidget(mode_combo, 0)
        ctrl.addWidget(label("外部服务", "small"), 0)
        ctrl.addWidget(endpoint_combo, 1)
        ctrl.addWidget(label("模型", "small"), 0)
        ctrl.addWidget(model_combo, 1)
        if voice_edit is not None:
            ctrl.addWidget(label("音色", "small"), 0)
            ctrl.addWidget(voice_edit, 1)
        save_btn = make_button("保存", "secondary", size="xs", icon_name="check")
        save_btn.setToolTip("保存该环节的本机 / 云端路由")
        ctrl.addWidget(save_btn, 0)
        card.box.addLayout(ctrl)

        def _sync_controls(*_: Any) -> None:
            use_cloud = mode_combo.currentData() == "cloud"
            endpoint_combo.setEnabled(use_cloud)
            model_combo.setEnabled(use_cloud)
            if voice_edit is not None:
                voice_edit.setEnabled(use_cloud)
            if use_cloud:
                self._populate_route_models(model_combo, endpoint_combo, stage)

        mode_combo.currentIndexChanged.connect(_sync_controls)
        endpoint_combo.currentIndexChanged.connect(_sync_controls)
        _sync_controls()

        save_btn.clicked.connect(
            lambda _=False: self._save_stage_routing(stage, mode_combo, endpoint_combo, model_combo, voice_edit)
        )
        self._route_rows.append(
            {
                "stage": stage_id,
                "mode": mode_combo,
                "endpoint": endpoint_combo,
                "model": model_combo,
                "voice": voice_edit,
                "save": save_btn,
            }
        )

    def _populate_route_models(self, model_combo: QComboBox, endpoint_combo: QComboBox, stage: dict[str, Any]) -> None:
        ep = self._eligible_endpoint(str(endpoint_combo.currentData() or ""))
        raw_models = ep.get("models") if ep else []
        models = [str(m) for m in (raw_models or [])]
        current = str(stage.get("model") or "")
        model_combo.blockSignals(True)
        model_combo.clear()
        for model in models:
            model_combo.addItem(model)
        if current:
            hit = model_combo.findText(current)
            if hit >= 0:
                model_combo.setCurrentIndex(hit)
            else:
                model_combo.setEditText(current)
        model_combo.blockSignals(False)

    def _save_stage_routing(
        self,
        stage: dict[str, Any],
        mode_combo: QComboBox,
        endpoint_combo: QComboBox,
        model_combo: QComboBox,
        voice_edit: QLineEdit | None,
    ) -> None:
        pid = self._project_id
        if not pid:
            return
        stage_id = str(stage.get("stage") or "")
        mode = str(mode_combo.currentData() or "local")
        supported = bool(stage.get("cloud_supported"))
        if mode == "cloud" and not supported:
            self.notify("该环节只支持本机生成，无法切换到云端", "warn", 2600)
            return

        payload: dict[str, Any] = {"mode": mode}
        if voice_edit is not None:
            payload["voice"] = voice_edit.text().strip()

        if mode == "cloud":
            endpoint_id = str(endpoint_combo.currentData() or "")
            model = model_combo.currentText().strip()
            if not endpoint_id:
                self.notify("请先选择一个可用的外部模型服务", "warn", 2600)
                return
            if not model:
                self.notify("请填写或选择模型名称", "warn", 2600)
                return
            # 保存云端路由前必须显式确认外发；取消则不调用后端保存。
            if not self._confirm("启用云端生成", CLOUD_EXFIL_NOTICE, ok="继续使用云端"):
                self.notify("已取消，云端路由未保存", "info", 2600)
                return
            payload.update({"endpoint_id": endpoint_id, "model": model})

        update = getattr(self._drama, "update_stage_routing", None)
        if not callable(update):
            self.notify("当前版本暂不支持分环节路由保存", "error", 3200)
            return
        try:
            updated = update(pid, stage_id, payload)
        except drama_models.DramaError as exc:
            self.notify(f"保存失败：{exc}", "error", 3200)
            return
        if isinstance(updated, dict):
            self._project = updated
        self._reload_project_state()
        self.notify("已保存分环节模型路由", "success", 2200)

    def _render_simple_routing_notice(self) -> None:
        """简单模式：不展示配置面板，仅在已有云端路由时给出一行外发提示。"""

        routing = self._routing_data()
        if not routing or not routing.get("has_cloud_routes"):
            return
        labels = self._cloud_stage_labels(routing, [str(s) for s in (routing.get("active_cloud_stages") or [])])
        target = "、".join(labels) if labels else "部分环节"
        card = Card(flat=True, margins=(14, 12, 14, 12), spacing=6)
        card.box.addWidget(
            label(f"已启用云端：{target}（对应素材将发送到外部服务）；其余环节仍在本机生成。", "warn", wrap=True)
        )
        self.body.addWidget(card)

    # ------------------------------------------------------------- detail: setup
    def _genre_list(self) -> list[dict[str, Any]]:
        templates = self._templates or {}
        return list(((templates.get("templates") or {}).get("genres")) or [])

    def _style_list(self) -> list[dict[str, Any]]:
        templates = self._templates or {}
        return list(((templates.get("templates") or {}).get("style_packs")) or [])

    def _genre_by_id(self, genre_id: str | None) -> dict[str, Any] | None:
        gid = str(genre_id or "").strip()
        if not gid:
            return None
        for genre in self._genre_list():
            if str(genre.get("id") or "") == gid:
                return genre
        return None

    def _refresh_templates_sync(self) -> None:
        with suppress(drama_models.DramaError):
            self._templates = self._drama.list_templates()

    def _update_genre_info(self) -> None:
        info_label = self._genre_info_label
        if info_label is None:
            return
        gid = str(self._genre_combo.currentData() or "") if self._genre_combo is not None else ""
        genre = self._genre_by_id(gid)
        if genre is None:
            info_label.setText(
                "尚未选择题材：从下拉框选一个内置或自定义题材，或点「＋ 自定义题材」新建一个"
                "（可基于某个题材模板复制骨架，也可从零生成通用分镜骨架）。"
            )
            return
        story = genre.get("story") or {}
        scenes = story.get("scenes") or []
        shots = sum(len(scene.get("shots") or []) for scene in scenes)
        source_label = str(genre.get("source_label") or ("内置" if genre.get("builtin") else "自定义"))
        base_genre = str(genre.get("base_genre") or "")
        if base_genre:
            origin = f"基于 {base_genre} 骨架"
        elif genre.get("builtin"):
            origin = "内置骨架"
        else:
            origin = "通用骨架（从零）"
        parts = [f"{genre.get('name') or gid} · [{source_label}] {origin}", str(genre.get("description") or "").strip()]
        parts.append(
            f"角色 {len(story.get('characters') or [])} · 资产 {len(story.get('assets') or [])}"
            f" · 场景 {len(scenes)} · 镜头 {shots} · 风格包 {genre.get('style_pack') or '-'}"
        )
        tags = "、".join(str(tag) for tag in (genre.get("tags") or []))
        if tags:
            parts.append(f"标签：{tags}")
        info_label.setText("　".join(parts))

    def _render_setup(self) -> None:
        """「项目设定 / 题材与分镜」：随时选题材 / 风格包 / 梗概并应用生成分镜，管理自定义题材。"""

        project = self._project or {}
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("项目设定 / 题材与分镜", "h2"))
        top.addStretch(1)
        genre_id = str(project.get("genre") or "").strip()
        genre_info = self._genre_by_id(genre_id) if genre_id else None
        if genre_id:
            top.addWidget(badge(f"当前题材：{genre_info.get('name') if genre_info else genre_id}", "cyan"))
            source_label = str(genre_info.get("source_label") or "内置") if genre_info else "未知"
            top.addWidget(badge(source_label, "gray" if genre_info and genre_info.get("builtin") else "purple"))
        else:
            top.addWidget(badge("尚未选择题材", "amber"))
        episodes = project.get("episodes") or []
        existing_shots = sum(len(scene.get("shots") or []) for ep in episodes for scene in ep.get("scenes") or [])
        if existing_shots:
            top.addWidget(badge(f"已有 {existing_shots} 个镜头", "gray"))
        card.box.addLayout(top)
        if not genre_id:
            card.box.addWidget(
                label(
                    f"{NEEDS_GENRE_HINT}：选好题材（没有合适的就点「＋ 自定义题材」新建），需要的话补一句梗概，"
                    "再点下面的「应用题材并生成分镜」。",
                    "warn",
                    wrap=True,
                )
            )

        genre_row = QHBoxLayout()
        genre_row.setSpacing(6)
        genre_row.addWidget(label("题材", "small"))
        self._genre_combo = QComboBox()
        self._genre_combo.setMinimumWidth(240)
        choice = self._setup_choice
        self._setup_choice = None
        selected_genre = choice if choice is not None else genre_id
        if not selected_genre:
            self._genre_combo.addItem("（尚未选择题材，请选择…）", "")
        seen: set[str] = set()
        for genre in self._genre_list():
            gid = str(genre.get("id") or "")
            if not gid or gid in seen:
                continue
            source_label = str(genre.get("source_label") or ("内置" if genre.get("builtin") else "自定义"))
            self._genre_combo.addItem(f"{genre.get('name') or gid} · {source_label}", gid)
            seen.add(gid)
        if selected_genre and selected_genre not in seen:
            self._genre_combo.addItem(f"{selected_genre}（当前，模板缺失）", selected_genre)
        idx = self._genre_combo.findData(selected_genre)
        if idx < 0:
            idx = 0
        self._genre_combo.setCurrentIndex(idx)
        genre_row.addWidget(self._genre_combo, 1)
        add_genre_btn = make_button("＋ 自定义题材", "secondary", size="xs")
        add_genre_btn.setToolTip("新建自定义题材：名称/简介/标签/风格包，可选基于某题材模板复制骨架或从零生成通用骨架")
        add_genre_btn.clicked.connect(self.open_create_genre)
        edit_genre_btn = make_button("编辑 / 另存为自定义", "ghost", size="xs")
        edit_genre_btn.setToolTip("自定义题材可直接编辑；内置题材会先复制一份自定义题材再编辑（内置不可覆盖）")
        edit_genre_btn.clicked.connect(lambda: self.open_edit_genre())
        del_genre_btn = make_button("删除自定义题材", "ghost", size="xs")
        del_genre_btn.setToolTip("删除所选的自定义题材（需确认；内置题材不可删除）")
        del_genre_btn.clicked.connect(self.delete_selected_genre)
        genre_row.addWidget(add_genre_btn)
        genre_row.addWidget(edit_genre_btn)
        genre_row.addWidget(del_genre_btn)
        card.box.addLayout(genre_row)

        self._genre_info_label = label("", "small", wrap=True)
        card.box.addWidget(self._genre_info_label)

        style_row = QHBoxLayout()
        style_row.setSpacing(6)
        style_row.addWidget(label("风格包", "small"))
        self._style_combo = QComboBox()
        self._style_combo.addItem("（沿用题材默认风格包）", "")
        # 尚未选题材（先建后选）时不预选默认风格包，首次应用题材会用该题材的风格包。
        style_id = str((project.get("style") or {}).get("style_pack") or "") if genre_id else ""
        for pack in self._style_list():
            pid = str(pack.get("id") or "")
            if pid:
                self._style_combo.addItem(f"{pack.get('name') or pid} · {pid}", pid)
        style_idx = self._style_combo.findData(style_id)
        if style_idx >= 0:
            self._style_combo.setCurrentIndex(style_idx)
        style_row.addWidget(self._style_combo, 1)
        card.box.addLayout(style_row)

        card.box.addWidget(label("梗概（可留空：应用题材时采用题材默认梗概；已写好的梗概会保留）", "small"))
        self._premise_edit = QPlainTextEdit(str(project.get("logline") or project.get("synopsis") or ""))
        self._premise_edit.setPlaceholderText(
            "一句话梗概或核心冲突，例如：重回被陷害的那一天，她要把欠下的债连本带利讨回来"
        )
        self._premise_edit.setFixedHeight(64)
        card.box.addWidget(self._premise_edit)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        mode_row.addWidget(label("生成方式", "small"))
        self._mode_combo = QComboBox()
        for mode_id, mode_label in APPLY_GENRE_MODE_LABELS:
            self._mode_combo.addItem(mode_label, mode_id)
        mode_row.addWidget(self._mode_combo, 1)
        apply_btn = make_button("应用题材并生成分镜", "primary", size="sm", icon_name="play")
        apply_btn.setToolTip("按所选题材 / 风格包 / 梗概生成或补全场景与镜头；已有分镜时重新生成会先确认覆盖")
        apply_btn.clicked.connect(self.apply_selected_genre)
        mode_row.addWidget(apply_btn)
        self._action_buttons["apply_genre"] = apply_btn
        card.box.addLayout(mode_row)
        card.box.addWidget(
            label(
                "随时可切换题材：已有分镜时「重新生成分镜」会先弹确认，也可选「仅补全空项」保留现有分镜。"
                "项目标题、备注、已有角色/资产（含定稿与引用）始终保留，缺失的角色/资产自动补齐；内置题材不可删除或覆盖，可另存为自定义。",
                "muted",
                wrap=True,
            )
        )
        self._genre_combo.currentIndexChanged.connect(lambda _idx: self._update_genre_info())
        self._update_genre_info()
        self.body.addWidget(card)

    def _project_has_shots(self) -> bool:
        episodes = (self._project or {}).get("episodes") or []
        return any(scene.get("shots") for ep in episodes for scene in ep.get("scenes") or [])

    def apply_selected_genre(self) -> dict[str, Any] | None:
        """Read the setup widgets and apply the chosen genre (UI entry for 应用题材并生成分镜)."""

        if not self._project_id:
            self.notify("请先选择项目", "warn", 2200)
            return None
        genre_choice = str(self._genre_combo.currentData() or "") if self._genre_combo is not None else ""
        premise = self._premise_edit.toPlainText().strip() if self._premise_edit is not None else ""
        style_choice = str(self._style_combo.currentData() or "") if self._style_combo is not None else ""
        mode_choice = str(self._mode_combo.currentData() or "") if self._mode_combo is not None else ""
        current_genre = str((self._project or {}).get("genre") or "")
        current_style = str(((self._project or {}).get("style") or {}).get("style_pack") or "")
        genre_choice = genre_choice or current_genre
        if style_choice and style_choice == current_style and genre_choice != current_genre:
            # 切换题材且未手动改风格包 → 交给服务层采用新题材的默认风格包。
            style_choice = ""
        return self.apply_genre(genre=genre_choice, premise=premise, style_pack=style_choice, mode=mode_choice or None)

    def apply_genre(
        self,
        *,
        genre: str | None = None,
        premise: str | None = None,
        style_pack: str | None = None,
        mode: str | None = None,
        confirm: bool = True,
    ) -> dict[str, Any] | None:
        """Apply a genre to the current project (via ``DramaService.apply_genre``).

        ``mode``: ``replace`` rebuilds scenes/shots (asks for confirmation when the project
        already has shots), ``fill`` only fills empty episodes / missing characters & assets.
        Project title / notes / existing characters & assets always survive.
        """

        pid = self._project_id
        if not pid:
            self.notify("请先选择项目", "warn", 2200)
            return None
        genre_id = str(genre if genre is not None else "").strip() or str((self._project or {}).get("genre") or "")
        if not genre_id:
            self.notify("请先选择题材，再点「应用题材并生成分镜」", "warn", 3000)
            return None
        mode_raw = str(mode or "").strip().lower()
        if mode_raw in {"", "replace", "regenerate", "overwrite", "rebuild", "full"}:
            apply_mode = "replace"
        elif mode_raw in {"fill", "empty", "append", "keep"}:
            apply_mode = "fill"
        else:
            self.notify(f"未知的生成方式：{mode_raw}（可选 replace / fill）", "warn", 3000)
            return None
        project = self._project or {}
        existing_shots = sum(
            len(scene.get("shots") or []) for ep in project.get("episodes") or [] for scene in ep.get("scenes") or []
        )
        if apply_mode == "replace" and existing_shots > 0 and confirm:
            genre_info = self._genre_by_id(genre_id)
            genre_name = str(genre_info.get("name")) if genre_info else genre_id
            episodes = len(project.get("episodes") or [])
            ok = self._confirm(
                "覆盖现有分镜",
                f"将按题材「{genre_name}」重新生成 {episodes} 集的场景与镜头，现有分镜上的阶段产物记录会被替换。\n"
                "项目标题、备注、已有角色/资产（含定稿与引用）都会保留，题材缺失的角色/资产会自动补齐。\n"
                "（不想覆盖现有分镜？取消后把生成方式改为「仅补全空项」再应用。）",
                "覆盖并生成",
                danger=True,
            )
            if not ok:
                return None
        payload: dict[str, Any] = {"genre": genre_id, "mode": apply_mode}
        if premise is not None:
            payload["premise"] = premise
        if style_pack:
            payload["style_pack"] = style_pack
        try:
            result = self._drama.apply_genre(pid, payload)
        except drama_models.DramaError as exc:
            self.notify(f"应用题材失败：{exc}", "error", 3600)
            return None
        self._setup_choice = None
        with suppress(drama_models.DramaError):
            self._projects = self._drama.list_projects()
        self._reload_project_state()
        report = result.get("applied") or {}
        self.notify(f"已应用题材「{report.get('genre_name')}」：{report.get('note')}", "success", 3600)
        return result

    # --------------------------------------------------- custom genre editing
    def open_create_genre(self) -> None:
        dialog = GenreDialog(None, self._genre_list(), self._style_list(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.save_custom_genre(**dialog.values())

    def open_edit_genre(self, genre_id: str | None = None) -> None:
        """Edit the selected/current custom genre; built-in genres are saved-as-custom first."""

        if genre_id is None and self._genre_combo is not None:
            genre_id = str(self._genre_combo.currentData() or "")
        if not genre_id:
            genre_id = str((self._project or {}).get("genre") or "")
        genre = self._genre_by_id(genre_id)
        if genre is None:
            self.notify("请先选择一个可编辑的题材", "warn", 2400)
            return
        genres = self._genre_list()
        styles = self._style_list()
        if genre.get("builtin"):
            ok = self._confirm(
                "内置题材另存为自定义",
                f"「{genre.get('name')}」是内置题材，不能直接修改或删除。\n"
                "是否复制一份自定义题材（含角色/资产/场景/镜头骨架）后再编辑？",
                "另存为自定义并编辑",
            )
            if not ok:
                return
            dialog = GenreDialog(None, genres, styles, self, base=genre)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            self.save_custom_genre(**dialog.values())
            return
        dialog = GenreDialog(genre, genres, styles, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.save_custom_genre(genre_id=str(genre.get("id") or ""), **dialog.values())

    def open_edit_genre_by_id(self, genre_id: str) -> None:
        self.open_edit_genre(genre_id)

    def save_custom_genre(
        self,
        name: str = "",
        description: str = "",
        tags: Any = "",
        style_pack: str = "",
        premise: str = "",
        base_genre: str = "",
        genre_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Create or update a custom genre (persisted to the user data dir) and select it."""

        if genre_id:
            patch: dict[str, Any] = {
                "name": name,
                "description": description,
                "tags": tags,
                "premise": premise,
            }
            if style_pack:
                patch["style_pack"] = style_pack
            try:
                genre = self._drama.update_genre(genre_id, patch)
            except drama_models.DramaError as exc:
                self.notify(f"保存自定义题材失败：{exc}", "error", 3800)
                return None
            self._setup_choice = str(genre.get("id") or "")
            self._refresh_templates_sync()
            self._render()
            self.notify(f"已保存自定义题材：{genre.get('name')}", "success", 2800)
            return genre
        payload: dict[str, Any] = {
            "name": name,
            "description": description,
            "tags": tags,
            "premise": premise,
        }
        if style_pack:
            payload["style_pack"] = style_pack
        if base_genre:
            payload["base_genre"] = base_genre
        try:
            genre = self._drama.create_genre(payload)
        except drama_models.DramaError as exc:
            self.notify(f"新建自定义题材失败：{exc}", "error", 3800)
            return None
        self._setup_choice = str(genre.get("id") or "")
        self._refresh_templates_sync()
        self._render()
        self.notify(
            f"已新增自定义题材：{genre.get('name')}（已保存到用户数据目录，可在「项目设定」中选用并应用）",
            "success",
            3400,
        )
        return genre

    def save_genre_as_custom(self, genre_id: str | None = None) -> dict[str, Any] | None:
        """Duplicate any genre (built-in or custom) into an editable custom copy."""

        if genre_id is None and self._genre_combo is not None:
            genre_id = str(self._genre_combo.currentData() or "")
        if not genre_id:
            genre_id = str((self._project or {}).get("genre") or "")
        if not genre_id:
            self.notify("请先选择要另存的题材", "warn", 2400)
            return None
        try:
            genre = self._drama.save_genre_as_custom(genre_id)
        except drama_models.DramaError as exc:
            self.notify(f"另存为自定义题材失败：{exc}", "error", 3800)
            return None
        self._setup_choice = str(genre.get("id") or "")
        self._refresh_templates_sync()
        self._render()
        self.notify(f"已另存为自定义题材：{genre.get('name')}", "success", 2800)
        return genre

    def delete_selected_genre(self) -> bool:
        genre_id = ""
        if self._genre_combo is not None:
            genre_id = str(self._genre_combo.currentData() or "")
        if not genre_id:
            genre_id = str((self._project or {}).get("genre") or "")
        return self.delete_custom_genre(genre_id)

    def delete_custom_genre(self, genre_id: str, *, confirm: bool = True) -> bool:
        """Delete a custom genre (built-in genres are refused; asks for confirmation)."""

        genre = self._genre_by_id(genre_id)
        if genre is None:
            self.notify("要删除的题材不存在，可能已被移除", "warn", 2600)
            return False
        if genre.get("builtin"):
            self.notify("内置题材不可删除；可点「编辑 / 另存为自定义」复制一份自定义题材后再修改。", "warn", 3400)
            return False
        if confirm:
            ok = self._confirm(
                "删除自定义题材",
                f"确定删除自定义题材「{genre.get('name')}」吗？\n"
                "已使用该题材的项目不会丢失已有数据（角色/资产/分镜都会保留），可随时在「项目设定」里切换其他题材。",
                "删除题材",
                danger=True,
            )
            if not ok:
                return False
        try:
            self._drama.delete_genre(genre_id)
        except drama_models.DramaError as exc:
            self.notify(f"删除自定义题材失败：{exc}", "error", 3600)
            return False
        self._setup_choice = None
        self._refresh_templates_sync()
        with suppress(drama_models.DramaError):
            self._projects = self._drama.list_projects()
        self._render()
        self.notify(f"已删除自定义题材：{genre.get('name')}", "success", 2800)
        return True

    # ------------------------------------------------------------- detail: stages
    def _render_stages(self) -> None:
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("阶段进度", "h2"))
        top.addStretch(1)
        percent = int((self._progress or {}).get("percent") or 0)
        top.addWidget(badge(f"总进度 {percent}%", "lime" if percent >= 100 else "cyan"))
        card.box.addLayout(top)

        stages = (self._progress or {}).get("stages") or {}
        for stage in drama_models.STAGES:
            view = stages.get(stage) or {}
            label_text = str(view.get("label") or drama_models.STAGE_LABELS[stage])
            status = str(view.get("status") or "pending")
            text, tone = STAGE_STATUS_META.get(status, (status, "gray"))
            done = int(view.get("done") or 0)
            total = int(view.get("total") or 0)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label(label_text, "h3"), 1)
            row.addWidget(label(f"{done}/{total}", "mono"))
            row.addWidget(badge(text, tone))
            row.addWidget(ProgressBar(int(view.get("percent") or 0), "lime" if status == "done" else "cyan"), 1)
            card.box.addLayout(row)
        self.body.addWidget(card)

    # ------------------------------------------------------------- detail: board
    def _render_board(self) -> None:
        project = self._project or {}
        episodes = project.get("episodes") or []
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("剧集与分镜看板", "h2"))
        top.addStretch(1)
        if episodes:
            self._ensure_current_episode(project)
            current = self._current_episode_obj()
            combo = QComboBox()
            for ep in episodes:
                ep_index = ep.get("index")
                combo.addItem(episode_label(ep_index, ep.get("title")), str(ep.get("id") or ""))
            episode_ids = [str(ep.get("id") or "") for ep in episodes]
            if current is not None and str(current.get("id") or "") in episode_ids:
                combo.setCurrentIndex(episode_ids.index(str(current.get("id") or "")))
            combo.currentIndexChanged.connect(lambda _idx, c=combo: self._switch_episode(str(c.currentData() or "")))
            top.addWidget(combo)
            add_btn = make_button("＋ 新增一集", "secondary", size="xs")
            add_btn.setToolTip("新增一集，可按题材模板或上一集分镜自动生成场景与镜头，随后可直接继续制作")
            add_btn.clicked.connect(self.open_add_episode)
            edit_ep_btn = make_button("编辑本集", "ghost", size="xs")
            edit_ep_btn.setToolTip("修改当前选中剧集的标题与概要")
            edit_ep_btn.clicked.connect(self.open_edit_episode)
            del_ep_btn = make_button("删除本集", "ghost", size="xs")
            del_ep_btn.setToolTip("删除当前选中剧集（需确认；项目至少保留 1 集）")
            del_ep_btn.clicked.connect(self.delete_current_episode)
            top.addWidget(add_btn)
            top.addWidget(edit_ep_btn)
            top.addWidget(del_ep_btn)
        card.box.addLayout(top)

        if not episodes:
            card.box.addWidget(
                label(
                    "当前项目还没有剧集与分镜，点击「继续制作」按题材模板生成，或先「＋ 新增一集」。",
                    "muted",
                    wrap=True,
                )
            )
            self.body.addWidget(card)
            return

        current = self._current_episode_obj()
        episodes_to_show = [current] if current is not None else episodes
        for episode in episodes_to_show:
            header = episode_label(episode.get("index"), episode.get("title"))
            if len(episodes) > 1:
                header += f"（共 {len(episodes)} 集）"
            card.box.addWidget(label(header, "h3"))
            summary = str(episode.get("summary") or "")
            if summary:
                card.box.addWidget(label(summary, "small", wrap=True))
            scenes = episode.get("scenes") or []
            if not scenes:
                card.box.addWidget(
                    label(
                        "本集暂无场景与镜头：可点「继续制作」按题材模板生成分镜，或在「编辑本集」/「新增一集」时选择复用题材模板或上一集分镜。",
                        "muted",
                        wrap=True,
                    )
                )
                continue
            for scene in scenes:
                location = str(scene.get("location") or "")
                card.box.addWidget(
                    label(
                        f"场次 {scene.get('index')} · {scene.get('title')}" + (f" · {location}" if location else ""),
                        "small",
                    )
                )
                for shot in scene.get("shots") or []:
                    card.box.addWidget(self._shot_row(shot))
        self.body.addWidget(card)

    def _switch_episode(self, episode_id: str) -> None:
        if not episode_id:
            return
        self._current_episode = episode_id
        self._render()

    def _shot_row(self, shot: dict[str, Any]) -> Card:
        card = Card(flat=True, margins=(12, 10, 12, 10), spacing=5)
        head = QHBoxLayout()
        head.addWidget(label(f"镜头 {shot.get('index')} · {shot.get('title')}", "h3"), 1)
        status = str(shot.get("status") or "pending")
        status_label, status_tone = SHOT_STATUS_META.get(status, (status, "gray"))
        head.addWidget(badge(status_label, status_tone))
        if shot.get("inner_monologue"):
            head.addWidget(badge("心声", "purple"))
        card.box.addLayout(head)

        meta = (
            f"{shot.get('shot_size')} / {shot.get('camera_angle')} / 运镜：{shot.get('camera_move')}"
            f" · {shot.get('duration_sec')}s"
        )
        card.box.addWidget(label(meta, "small"))
        chars = shot.get("characters") or []
        if chars:
            card.box.addWidget(label(f"角色：{', '.join(str(c) for c in chars)}", "small"))
        lines = shot.get("dialogue") or []
        if lines:
            card.box.addWidget(label(f"对白 {len(lines)} 条", "small"))

        stages = shot.get("stages") or {}
        stage_row = QHBoxLayout()
        for stage in drama_models.SHOT_STAGES:
            state = stages.get(stage) or {}
            s_status = str(state.get("status") or "pending")
            stage_row.addWidget(
                badge(f"{SHOT_STAGE_LABELS[stage]}·{_short_stage(s_status)}", SHOT_STAGE_TONE.get(s_status, "gray"))
            )
        stage_row.addStretch(1)
        card.box.addLayout(stage_row)

        error_stage = next(
            (s for s in drama_models.SHOT_STAGES if (stages.get(s) or {}).get("error")),
            "",
        )
        if error_stage:
            state = stages.get(error_stage) or {}
            raw = str(state.get("error") or "")
            friendly = state.get("error_friendly") or _friendly(raw)
            reason = str(friendly.get("reason") or raw)
            action = str(friendly.get("action") or "")
            err_label = label(f"{reason}" + (f" · {action}" if action else ""), "error", wrap=True)
            if raw:
                err_label.setToolTip(f"原始错误：{raw}")
            card.box.addWidget(err_label)

        action_row = QHBoxLayout()
        rerun_btn = make_button("重跑本镜头", "ghost", size="xs")
        sid = str(shot.get("id") or "")
        rerun_btn.clicked.connect(lambda _=False, s=sid: self.run_shot(s))
        action_row.addWidget(rerun_btn)
        action_row.addStretch(1)
        card.box.addLayout(action_row)
        self._shot_buttons[sid] = rerun_btn
        self._action_buttons[f"shot:{sid}"] = rerun_btn
        return card

    # ------------------------------------------------------------- detail: characters/assets
    def _render_assets_panel(self) -> None:
        project = self._project or {}
        characters = project.get("characters") or []
        assets = project.get("assets") or []
        card = Card()
        card.box.addWidget(label("角色 / 资产", "h2"))
        if not characters and not assets:
            card.box.addWidget(label("暂无角色与资产，继续制作后自动整理。", "muted", wrap=True))
            self.body.addWidget(card)
            return
        for char in characters:
            card.box.addWidget(self._character_card(char))
        for asset in assets:
            card.box.addWidget(self._asset_card(asset))
        self.body.addWidget(card)

    def _character_card(self, char: dict[str, Any]) -> Card:
        card = Card(flat=True, margins=(12, 10, 12, 10), spacing=5)
        role = str(char.get("role") or "support")
        role_label = drama_models.CHARACTER_ROLE_LABELS.get(role, role)
        status = str(char.get("status") or "draft")
        status_label = drama_models.APPROVAL_LABELS.get(status, status)
        tone = _CHARACTER_STATUS_TONE.get(status, "gray")
        head = QHBoxLayout()
        head.addWidget(label(str(char.get("name") or "未命名角色"), "h3"), 1)
        head.addWidget(badge(role_label, "gray"))
        head.addWidget(badge(status_label, tone))
        card.box.addLayout(head)

        appearance = str(char.get("appearance") or "")
        if appearance:
            card.box.addWidget(label(appearance, "small", wrap=True))
        voice = char.get("voice") or {}
        timbre = str(voice.get("timbre") or "")
        if timbre:
            card.box.addWidget(label(f"音色：{timbre}", "small"))
        if status in {"needs_approval", "draft", "rejected"}:
            row = QHBoxLayout()
            approve_btn = make_button("拍板定稿", "secondary", size="xs")
            cid = str(char.get("id") or "")
            approve_btn.clicked.connect(lambda _=False, c=cid: self.approve_character(c))
            self._action_buttons[f"character:{cid}"] = approve_btn
            row.addWidget(approve_btn)
            row.addStretch(1)
            card.box.addLayout(row)
        return card

    def _asset_card(self, asset: dict[str, Any]) -> Card:
        card = Card(flat=True, margins=(12, 10, 12, 10), spacing=5)
        kind = str(asset.get("kind") or "scene")
        kind_label = drama_models.ASSET_KIND_LABELS.get(kind, kind)
        status = str(asset.get("status") or "draft")
        status_label = drama_models.APPROVAL_LABELS.get(status, status)
        head = QHBoxLayout()
        head.addWidget(label(str(asset.get("name") or "未命名资产"), "h3"), 1)
        head.addWidget(badge(kind_label, "gray"))
        head.addWidget(badge(status_label, "gray"))
        card.box.addLayout(head)
        desc = str(asset.get("description") or "")
        if desc:
            card.box.addWidget(label(desc, "small", wrap=True))
        return card

    # ------------------------------------------------------------- detail: tasks/logs
    def _render_tasks_logs(self) -> None:
        card = Card()
        top = QHBoxLayout()
        top.addWidget(label("最近任务与日志", "h2"))
        top.addStretch(1)
        refresh_btn = make_button("刷新", "ghost", size="xs", icon_name="refresh")
        refresh_btn.clicked.connect(lambda: self.reload(quiet=True))
        top.addWidget(refresh_btn)
        card.box.addLayout(top)

        if not self._tasks:
            card.box.addWidget(label("暂无任务记录。", "muted"))
        for task in self._tasks:
            card.box.addWidget(self._task_row(task))

        card.box.addWidget(label("项目日志", "h3"))
        if not self._logs:
            card.box.addWidget(label("暂无日志。", "muted"))
        for entry in self._logs:
            card.box.addWidget(self._log_row(entry))
        self.body.addWidget(card)

    def _task_row(self, task: dict[str, Any]) -> QWidget:
        row = QHBoxLayout()
        status = str(task.get("status") or "queued")
        status_text, tone = STATUS_META.get(status, (status, "gray"))
        kind = str(task.get("kind") or "continue")
        progress = task.get("progress") or {}
        message = str(progress.get("message") or "")
        timings = drama_models.task_progress_timings(task)
        elapsed_text = str(timings.get("elapsed_text") or "")
        eta_text = str(timings.get("eta_text") or "")
        row.addWidget(badge(TASK_KIND_LABELS.get(kind, kind), "gray"))
        row.addWidget(badge(status_text, tone))
        info_text = message
        if elapsed_text:
            info_text += f" · 已用时 {elapsed_text}"
        if eta_text:
            info_text += f" · {eta_text}"
        row.addWidget(label(info_text, "small", wrap=True), 1)
        row.addWidget(label(fmt_time(task.get("finished_at") or task.get("created_at")), "small"))
        if status in {"queued", "running"}:
            cancel_btn = make_button("取消", "ghost", size="xs")
            cancel_btn.clicked.connect(lambda _=False, t=task: self._cancel_task(t))
            row.addWidget(cancel_btn, 0)
        error = str(task.get("error") or "")
        if error:
            friendly = task.get("error_friendly") or _friendly(error)
            reason = str(friendly.get("reason") or error)
            action = str(friendly.get("action") or "")
            err_text = f"{reason}" + (f" · {action}" if action else "")
            err_label = label(err_text, "error", wrap=True)
            raw = str(friendly.get("detail") or error)
            if raw:
                err_label.setToolTip(f"原始错误：{raw}")
            row.addWidget(err_label, 1)
        host = QWidget()
        host.setLayout(row)
        return host

    def _log_row(self, entry: dict[str, Any]) -> QWidget:
        level = str(entry.get("level") or "info")
        tone = _LOG_LEVEL_TONE.get(level, "gray")
        stage = str(entry.get("stage") or "")
        stage_label = drama_models.STAGE_LABELS.get(stage, "")
        row = QHBoxLayout()
        row.addWidget(badge(level, tone))
        if stage_label:
            row.addWidget(badge(stage_label, "gray"))
        row.addWidget(label(str(entry.get("message") or ""), "small", wrap=True), 1)
        row.addWidget(label(fmt_time(entry.get("ts")), "small"))
        host = QWidget()
        host.setLayout(row)
        return host

    # ------------------------------------------------------------- detail: templates
    def _render_templates(self) -> None:
        card = Card()
        card.box.addWidget(label("题材与模板", "h2"))
        kinds = (self._templates or {}).get("kinds") or []
        if kinds:
            row = QHBoxLayout()
            for item in kinds:
                row.addWidget(badge(f"{item.get('label')} {item.get('count')}", "gray"))
            row.addStretch(1)
            card.box.addLayout(row)
        action_row = QHBoxLayout()
        import_btn = make_button("导入题材包", "secondary", size="sm", icon_name="external")
        import_btn.clicked.connect(self.import_templates)
        export_btn = make_button("导出题材包", "ghost", size="sm", icon_name="export")
        export_btn.clicked.connect(self.export_templates)
        new_genre_btn = make_button("＋ 自定义题材", "secondary", size="sm", icon_name="deploy")
        new_genre_btn.setToolTip("新建自定义题材并保存到用户数据目录（导出/导入题材包时会自动带上自定义题材）")
        new_genre_btn.clicked.connect(self.open_create_genre)
        action_row.addWidget(new_genre_btn)
        action_row.addWidget(import_btn)
        action_row.addWidget(export_btn)
        action_row.addStretch(1)
        card.box.addLayout(action_row)
        card.box.addSpacing(6)

        builtin_genres = [g for g in self._genre_list() if g.get("builtin")]
        custom_genres = [g for g in self._genre_list() if not g.get("builtin")]
        card.box.addWidget(
            label(
                f"内置题材 {len(builtin_genres)} 个（不可删除/覆盖，可另存为自定义）"
                f" · 自定义题材 {len(custom_genres)} 个",
                "small",
            )
        )
        card.box.addWidget(label(f"自定义题材（{len(custom_genres)}）", "h3"))
        if not custom_genres:
            card.box.addWidget(
                label(
                    "还没有自定义题材：点上方「＋ 自定义题材」即可新建；"
                    "可选「基于某内置题材复制骨架」或从零生成通用角色/资产/场景/镜头骨架。",
                    "muted",
                    wrap=True,
                )
            )
        for genre in custom_genres:
            row = QHBoxLayout()
            gid = str(genre.get("id") or "")
            story = genre.get("story") or {}
            scenes = story.get("scenes") or []
            shots = sum(len(scene.get("shots") or []) for scene in scenes)
            row.addWidget(
                label(
                    f"{genre.get('name')} · 自定义 · 风格包 {genre.get('style_pack') or '-'}"
                    f" · 角色 {len(story.get('characters') or [])} / 场景 {len(scenes)} / 镜头 {shots}",
                    "small",
                    wrap=True,
                ),
                1,
            )
            edit_btn = make_button("编辑", "ghost", size="xs")
            edit_btn.clicked.connect(lambda _=False, g=gid: self.open_edit_genre_by_id(g))
            del_btn = make_button("删除", "ghost", size="xs")
            del_btn.clicked.connect(lambda _=False, g=gid: self.delete_custom_genre(g))
            row.addWidget(edit_btn)
            row.addWidget(del_btn)
            host = QWidget()
            host.setLayout(row)
            card.box.addWidget(host)
        self.body.addWidget(card)

    # ------------------------------------------------------------- actions
    def _after_task(self, result: Any) -> None:
        task = result if isinstance(result, dict) else {}
        result_info = task.get("result") or {}
        preview = int(result_info.get("preview") or 0)
        message = str(result_info.get("message") or "制作完成")
        self.reload(quiet=True)
        self.notify(f"{message}（占位预览 {preview} 项）" if preview else message, "success", 3000)

    def _after_task_error(self, message: str) -> None:
        self.notify(f"操作失败：{message}", "error", 3600)

    def continue_project(self) -> None:
        pid = self._project_id
        if not pid:
            return
        self._run_action(
            "continue", lambda: self._drama.continue_project(pid), self._after_task, self._after_task_error
        )

    def rerun_failed(self) -> None:
        pid = self._project_id
        if not pid:
            return
        self._run_action("rerun", lambda: self._drama.rerun_failed(pid), self._after_task, self._after_task_error)

    def run_shot(self, shot_id: str) -> None:
        pid = self._project_id
        if not pid or not shot_id:
            return
        action = f"shot:{shot_id}"
        if self._action_buttons.get(action) is not None and not self._action_buttons[action].isEnabled():
            return
        self._run_action(action, lambda: self._drama.run_shot(pid, shot_id), self._after_task, self._after_task_error)

    def approve_character(self, character_id: str) -> None:
        pid = self._project_id
        if not pid or not character_id:
            return
        action = f"character:{character_id}"
        if self._action_buttons.get(action) is not None and not self._action_buttons[action].isEnabled():
            return

        def _ok(char: dict[str, Any]) -> None:
            self.reload(quiet=True)
            self.notify(f"已拍板定稿：{char.get('name') or character_id}", "success", 2200)

        def _err(message: str) -> None:
            self.notify(f"拍板失败：{message}", "error", 3200)

        self._run_action(
            action,
            lambda: self._drama.approve_character(pid, character_id, True),
            lambda char: _ok(char if isinstance(char, dict) else {}),
            _err,
        )

    def regenerate_prompts(self) -> None:
        pid = self._project_id
        if not pid:
            return
        self._run_action(
            "prompts", lambda: self._drama.regenerate_prompts(pid), self._after_task, self._after_task_error
        )

    def generate_storyboard(self) -> None:
        pid = self._project_id
        if not pid:
            return
        self._run_action(
            "storyboard",
            lambda: self._drama.generate_storyboard(pid),
            self._after_task,
            self._after_task_error,
        )

    def export_project(self) -> None:
        pid = self._project_id
        if not pid:
            self.notify("请先选择项目", "warn", 2000)
            return
        default_name = f"drama-project-{pid}.json"
        filename, _ = QFileDialog.getSaveFileName(self, "导出项目", default_name, "JSON 文件 (*.json)")
        if not filename:
            return

        def _work() -> dict[str, Any]:
            return self._drama.export_project(pid)

        def _ok(payload: dict[str, Any]) -> None:
            try:
                Path(filename).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                self.notify(f"已导出项目：{Path(filename).name}", "success", 2600)
            except OSError as exc:
                self.notify(f"导出失败：{exc}", "error", 3600)

        def _err(message: str) -> None:
            self.notify(f"导出失败：{message}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    def import_project(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "选择项目 JSON 文件", "", "JSON 文件 (*.json)")
        if not filename:
            return
        try:
            data = json.loads(Path(filename).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.notify(f"项目文件读取失败：{exc}", "error", 3600)
            return

        def _work() -> dict[str, Any]:
            return self._drama.import_project(data)

        def _ok(project: dict[str, Any]) -> None:
            self._project_id = str(project.get("id") or "")
            self._current_episode = None
            self.reload(quiet=True)
            self.notify(f"已导入项目：{project.get('title') or self._project_id}", "success", 2600)

        def _err(message: str) -> None:
            self.notify(f"导入失败：{message}", "error", 4200)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- checklist
    def show_checklist(self) -> None:
        pid = self._project_id
        if not pid:
            self.notify("请先选择项目", "warn", 2000)
            return

        def _work() -> dict[str, Any]:
            return self._drama.export_checklist(pid)

        def _ok(checklist: dict[str, Any]) -> None:
            self._open_checklist_dialog(checklist)

        def _err(message: str) -> None:
            self.notify(f"读取成片清单失败：{message}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    def _checklist_text(self, checklist: dict[str, Any]) -> str:
        complete = "是" if checklist.get("complete") else "否"
        preview_only = "是" if checklist.get("preview_only") else "否"
        lines: list[str] = [
            f"项目：{checklist.get('title') or ''}",
            f"镜头总数：{checklist.get('shots_total')} · 就绪：{checklist.get('shots_done')}",
            f"失败：{checklist.get('shots_failed')} · 总进度：{checklist.get('percent')}%",
            f"完整：{complete} · 占位预览：{preview_only}",
            f"当前阶段：{checklist.get('current_stage') or '—'}",
            "",
        ]
        for episode in checklist.get("episodes") or []:
            lines.append(episode_label(episode.get("index"), episode.get("title")))
            ep_line = (
                f"  镜头 {episode.get('shots_done')}/{episode.get('shots_total')}"
                f" · 时长 {episode.get('duration_sec')}s · 预览 {episode.get('shots_preview')}"
            )
            lines.append(ep_line)
            for shot in episode.get("shots") or []:
                missing = "、".join(drama_models.STAGE_LABELS.get(m, m) for m in shot.get("missing") or [])
                suffix = f" · 缺失：{missing}" if missing else ""
                if shot.get("dialogue_lines"):
                    suffix += f" · 对白 {shot.get('dialogue_lines')} 条"
                if shot.get("inner_monologue"):
                    suffix += " · 心声"
                shot_line = f"  镜头 {shot.get('index')} {shot.get('title')} · {shot.get('duration_sec')}s"
                lines.append(f"{shot_line} · 状态 {shot.get('status')}{suffix}")
            lines.append("")
        return "\n".join(lines)

    def _open_checklist_dialog(self, checklist: dict[str, Any]) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("成片清单预览")
        dialog.resize(720, 560)
        layout = QVBoxLayout(dialog)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(self._checklist_text(checklist))
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    # ------------------------------------------------------------- templates I/O
    def export_templates(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "导出题材包", "drama-templates.json", "JSON 文件 (*.json)")
        if not filename:
            return

        def _work() -> dict[str, Any]:
            return self._drama.export_template_pack()

        def _ok(pack: dict[str, Any]) -> None:
            try:
                Path(filename).write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
                self.notify("题材包已导出", "success", 2400)
            except OSError as exc:
                self.notify(f"导出失败：{exc}", "error", 3600)

        def _err(message: str) -> None:
            self.notify(f"导出失败：{message}", "error", 3600)

        run_task(_work, on_ok=_ok, on_err=_err)

    def import_templates(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "选择题材包 JSON", "", "JSON 文件 (*.json)")
        if not filename:
            return
        try:
            data = json.loads(Path(filename).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.notify(f"题材文件读取失败：{exc}", "error", 3600)
            return

        def _work() -> dict[str, Any]:
            return self._drama.import_template_pack(data)

        def _ok(result: dict[str, Any]) -> None:
            imported = result.get("imported") or {}
            skipped = result.get("skipped") or []
            total = sum(len(v) for v in imported.values())
            self.reload(quiet=True)
            self.notify(f"题材导入完成：{total} 项，跳过 {len(skipped)} 项", "success", 2600)

        def _err(message: str) -> None:
            self.notify(f"模板导入失败：{message}", "error", 4200)

        run_task(_work, on_ok=_ok, on_err=_err)

    # ------------------------------------------------------------- new project
    def _open_new_project(self) -> None:
        """次要入口「从模板新建」：一次性选题材/模板/梗概并直接生成分镜。"""

        templates = self._templates.get("templates") or {}
        genres = templates.get("genres") or []
        project_templates = templates.get("project_templates") or []
        dialog = NewProjectDialog(genres, project_templates, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        if values is None:
            return
        try:
            project = self.create_project_from_values(**values)
        except drama_models.DramaError as exc:
            self.notify(f"创建项目失败：{exc}", "error", 3600)
            return
        self.notify(
            f"已创建项目：{project.get('title')}（{len(project.get('episodes') or [])} 集）；"
            "标题、题材、梗概与剧集可随时修改",
            "success",
            3000,
        )

    def quick_create_blank_project(self) -> dict[str, Any] | None:
        """「新建项目」主入口：一键建空白项目（未命名漫剧 + 1 个空白剧集）并进入详情。"""

        try:
            project = self.create_project_from_values(title="", genre="", template_id=None, premise="", episodes=None)
        except drama_models.DramaError as exc:
            self.notify(f"创建项目失败：{exc}", "error", 3600)
            return None
        # Short toast (wraps in the toast bubble); the page itself already shows the full hint.
        self.notify(
            f"已创建空白项目「{project.get('title')}」· 请在下方选题材并生成分镜",
            "success",
            3000,
        )
        return project

    def create_project_from_values(
        self,
        title: str = "",
        genre: str = "",
        template_id: str | None = None,
        premise: str = "",
        episodes: int | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        """Programmatic entry used by the dialog and offscreen tests.

        Without genre / template / premise this creates a blank "先建后选" project
        (title「未命名漫剧」, 1 blank episode, no characters/scenes).  ``episodes`` is
        optional (omitted / blank / 0 / negative → 1 集); everything stays editable.
        """

        payload: dict[str, Any] = {
            "title": (title or "").strip(),
            "genre": genre or "",
            "premise": premise or "",
        }
        if template_id:
            payload["template_id"] = template_id
        if episodes is not None:
            payload["episodes"] = episodes
        if notes:
            payload["notes"] = notes
        project = self._drama.create_project(payload)
        self._project_id = str(project.get("id") or "")
        self._current_episode = None
        self._setup_choice = None
        with suppress(drama_models.DramaError):
            self._projects = self._drama.list_projects()
        self._refresh_templates_sync()
        self._reload_project_state()
        return project

    # --------------------------------------------------- project info editing
    def open_edit_project(self) -> None:
        if not self._project or not self._project_id:
            self.notify("请先选择项目", "warn", 2200)
            return
        genres = ((self._templates.get("templates") or {}).get("genres")) or []
        dialog = EditProjectDialog(self._project, genres, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.edit_project_info(**dialog.values())

    def edit_project_info(
        self,
        *,
        title: str | None = None,
        genre: str | None = None,
        premise: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any] | None:
        """Edit project title/genre/premise/notes via ``DramaService.update_project``."""

        pid = self._project_id
        if not pid:
            self.notify("请先选择项目", "warn", 2200)
            return None
        patch: dict[str, Any] = {}
        if title is not None:
            patch["title"] = title
        if genre is not None:
            patch["genre"] = genre
        if premise is not None:
            patch["premise"] = premise
        if notes is not None:
            patch["notes"] = notes
        if not patch:
            return self._project
        try:
            project = self._drama.update_project(pid, patch)
        except drama_models.DramaError as exc:
            self.notify(f"更新项目失败：{exc}", "error", 3600)
            return None
        self._reload_project_state()
        self.notify(f"已更新项目：{project.get('title') or pid}", "success", 2400)
        return project

    # ------------------------------------------------------- episode editing
    def open_add_episode(self) -> None:
        if not self._project_id:
            self.notify("请先选择项目", "warn", 2200)
            return
        episodes = (self._project or {}).get("episodes") or []
        dialog = EpisodeDialog(None, self, next_index=len(episodes) + 1)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        self.add_episode(
            title=str(values.get("title") or ""),
            summary=str(values.get("summary") or ""),
            scenes_source=str(values.get("scenes_source") or "genre"),
        )

    def open_edit_episode(self) -> None:
        episode = self._current_episode_obj()
        if episode is None or not self._project_id:
            self.notify("请先选择剧集", "warn", 2200)
            return
        dialog = EpisodeDialog(episode, self, next_index=int(episode.get("index") or 1))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        self.rename_episode(
            str(episode.get("id") or ""),
            str(values.get("title") or ""),
            str(values.get("summary") or ""),
        )

    def add_episode(
        self,
        title: str = "",
        summary: str = "",
        scenes_source: str = "genre",
        copy_from: str | None = None,
    ) -> dict[str, Any] | None:
        """Add an episode and select it; scenes come from the genre template / previous episode."""

        pid = self._project_id
        if not pid:
            self.notify("请先选择项目", "warn", 2200)
            return None
        payload: dict[str, Any] = {
            "title": title or "",
            "summary": summary or "",
            "scenes_source": scenes_source or "genre",
        }
        if copy_from:
            payload["copy_from"] = copy_from
        try:
            episode = self._drama.add_episode(pid, payload)
        except drama_models.DramaError as exc:
            self.notify(f"新增剧集失败：{exc}", "error", 3600)
            return None
        new_id = str(episode.get("id") or "")
        if new_id:
            self._current_episode = new_id
        self._reload_project_state()
        generation = episode.get("generation") or {}
        shots = int(generation.get("shots") or 0)
        scenes = int(generation.get("scenes") or 0)
        detail = f"{scenes} 场 / {shots} 镜头" if shots else "空剧集，可手动添加场次或点「重新生成分镜」"
        self.notify(f"已新增{episode_label(episode.get('index'), episode.get('title'))}（{detail}）", "success", 3000)
        return episode

    def rename_episode(self, episode_id: str, title: str, summary: str | None = None) -> dict[str, Any] | None:
        """Rename (and optionally re-summarise) an episode via ``update_episode``."""

        pid = self._project_id
        if not pid or not episode_id:
            return None
        patch: dict[str, Any] = {"title": title}
        if summary is not None:
            patch["summary"] = summary
        try:
            episode = self._drama.update_episode(pid, episode_id, patch)
        except drama_models.DramaError as exc:
            self.notify(f"更新剧集失败：{exc}", "error", 3600)
            return None
        self._reload_project_state()
        self.notify(f"已更新剧集：{episode.get('title')}", "success", 2400)
        return episode

    def edit_current_episode(self, title: str, summary: str | None = None) -> dict[str, Any] | None:
        episode = self._current_episode_obj()
        if episode is None:
            self.notify("请先选择剧集", "warn", 2200)
            return None
        return self.rename_episode(str(episode.get("id") or ""), title, summary)

    def delete_current_episode(self) -> bool:
        episode = self._current_episode_obj()
        if episode is None:
            self.notify("请先选择剧集", "warn", 2200)
            return False
        return self.delete_episode(str(episode.get("id") or ""))

    def delete_episode(self, episode_id: str, *, confirm: bool = True) -> bool:
        """Delete an episode (asks for confirmation; a project always keeps ≥ 1 episode)."""

        pid = self._project_id
        if not pid or not episode_id:
            return False
        episodes = (self._project or {}).get("episodes") or []
        target = next((ep for ep in episodes if str(ep.get("id") or "") == episode_id), None)
        if target is None:
            self.notify("要删除的剧集不存在，可能已被移除", "warn", 2600)
            return False
        if len(episodes) <= drama_models.MIN_EPISODES:
            self.notify("项目至少保留 1 集：请先「＋ 新增一集」，再删除这一集。", "warn", 3400)
            return False
        if confirm:
            scenes = len(target.get("scenes") or [])
            shots = sum(len(scene.get("shots") or []) for scene in target.get("scenes") or [])
            label_text = episode_label(target.get("index"), target.get("title"))
            ok = self._confirm(
                "删除剧集",
                f"确定删除「{label_text}」吗？\n"
                f"将同时移除该集的 {scenes} 个场次、{shots} 个镜头及其阶段产物记录（项目至少保留 1 集）。",
                "删除本集",
                danger=True,
            )
            if not ok:
                return False
        try:
            self._drama.remove_episode(pid, episode_id)
        except drama_models.DramaError as exc:
            self.notify(f"删除剧集失败：{exc}", "error", 3600)
            return False
        if self._current_episode == episode_id:
            self._current_episode = None
        self._reload_project_state()
        self.notify(f"已删除{episode_label(target.get('index'), target.get('title'))}", "success", 2600)
        return True
