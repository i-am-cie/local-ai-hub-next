"""Shared "recommended for your hardware" card used across desktop pages."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from .widgets import Card, badge, label


def _score_tone(score: int) -> str:
    if score >= 80:
        return "green"
    if score >= 55:
        return "cyan"
    if score >= 35:
        return "amber"
    return "gray"


class PersonalizedAdviceCard(Card):
    """Render the hardware-driven recommendation payload.

    Simple mode shows a plain-language summary + one primary recommendation.
    Complex mode shows the detected hardware, primary config, all six scenario
    cards (status / model / quant / context / offload / SSD streaming /
    concurrency / notes), limitations and alternatives.
    """

    def __init__(
        self,
        advice: dict[str, Any] | None,
        *,
        simple: bool = False,
        compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, margins=(18, 16, 18, 16), spacing=10)
        data = advice if isinstance(advice, dict) else {}
        if not data:
            self.box.addWidget(label("暂未生成个性化硬件建议", "muted"))
            return

        tier = data.get("tier") or {}
        detected_line = str(data.get("detected_line") or "")
        score = int(data.get("score") or tier.get("score") or 0)

        head = QVBoxLayout()
        head.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("为你的硬件推荐", "eyebrow"))
        top.addStretch(1)
        if tier.get("label"):
            top.addWidget(badge(str(tier["label"]), _score_tone(score)))
        if score:
            top.addWidget(badge(f"适配分 {score}/100", "gray"))
        head.addLayout(top)

        detected = label(detected_line or "检测到：硬件信息待刷新", "h2", wrap=True)
        detected.setStyleSheet("font-size: 15px; font-weight: 600;")
        head.addWidget(detected)
        self.box.addLayout(head)

        primary = data.get("primary") or {}
        if simple:
            summary = label(str(data.get("simple_summary") or ""), "muted", wrap=True)
            summary.setStyleSheet("font-size: 14px;")
            self.box.addWidget(summary)
            primary_box = Card(flat=True, object_name="cardFlat", margins=(12, 10, 12, 10), spacing=4)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(badge(str(primary.get("status_label") or "首选"), str(primary.get("tone") or "green")))
            title = label(str(primary.get("title") or "—"), "h2", wrap=True)
            title.setStyleSheet("font-size: 16px; font-weight: 600;")
            row.addWidget(title, 1)
            primary_box.box.addLayout(row)
            if primary.get("summary"):
                primary_box.box.addWidget(label(str(primary["summary"]), "small", wrap=True))
            self.box.addWidget(primary_box)
            limits = [str(x) for x in (data.get("limits") or []) if str(x).strip()]
            if limits:
                self.box.addWidget(label("需要注意：" + "；".join(limits[:2]), "small", wrap=True))
            return

        if data.get("simple_summary"):
            self.box.addWidget(label(str(data["simple_summary"]), "muted", wrap=True))

        primary_box = Card(flat=True, object_name="cardFlat", margins=(12, 10, 12, 10), spacing=4)
        pro = QHBoxLayout()
        pro.setSpacing(8)
        pro.addWidget(badge(str(primary.get("status_label") or "首选"), "green"))
        title = label(str(primary.get("title") or "—"), "h2", wrap=True)
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        pro.addWidget(title, 1)
        primary_box.box.addLayout(pro)
        if primary.get("summary"):
            primary_box.box.addWidget(label(str(primary["summary"]), "small", wrap=True))
        if primary.get("reason"):
            primary_box.box.addWidget(label("依据：" + str(primary["reason"]), "small", wrap=True))
        self.box.addWidget(primary_box)

        scenarios = [s for s in (data.get("scenarios") or []) if isinstance(s, dict)]
        if scenarios:
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(10)
            columns = 2
            for idx, scene in enumerate(scenarios):
                card = self._scenario_card(scene)
                grid.addWidget(card, idx // columns, idx % columns)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            self.box.addLayout(grid)

        limits = [str(x) for x in (data.get("limits") or []) if str(x).strip()]
        if limits:
            self.box.addWidget(label("限制与原因", "eyebrow"))
            for item in limits:
                line = label("• " + item, "small", wrap=True)
                self.box.addWidget(line)

        if not compact:
            alternatives = [a for a in (data.get("alternatives") or []) if isinstance(a, dict)]
            if alternatives:
                self.box.addWidget(label("替代方案", "eyebrow"))
                for alt in alternatives:
                    text = f"{alt.get('title', '替代')}：{alt.get('detail', '')}"
                    self.box.addWidget(label("• " + text, "small", wrap=True))

    @staticmethod
    def _scenario_card(scene: dict[str, Any]) -> QWidget:
        card = Card(flat=True, object_name="cardFlat", margins=(12, 10, 12, 10), spacing=4)
        top = QHBoxLayout()
        top.setSpacing(6)
        name = label(str(scene.get("name") or scene.get("id") or ""), "eyebrow")
        top.addWidget(name)
        top.addStretch(1)
        top.addWidget(badge(str(scene.get("status_label") or ""), str(scene.get("tone") or "gray")))
        card.box.addLayout(top)
        model_line = f"{scene.get('model') or '—'} · {scene.get('quant') or '—'}"
        ml = label(model_line, "small", wrap=True)
        ml.setStyleSheet("font-weight: 600;")
        card.box.addWidget(ml)
        generation_summary = str(scene.get("generation_summary") or "").strip()
        if generation_summary:
            card.box.addWidget(label(f"生成特点：{generation_summary}", "small", wrap=True))
        bits: list[str] = []
        if scene.get("context"):
            bits.append(f"上下文 {scene['context']}")
        if scene.get("offload"):
            bits.append(f"Offload：{scene['offload']}")
        if scene.get("ssd_stream_label"):
            bits.append(f"SSD 流式：{scene['ssd_stream_label']}")
        if scene.get("concurrency"):
            bits.append(f"并发：{scene['concurrency']}")
        if bits:
            card.box.addWidget(label(" · ".join(bits), "small", wrap=True))
        if scene.get("note"):
            card.box.addWidget(label(str(scene["note"]), "small", wrap=True))
        if scene.get("alternative"):
            card.box.addWidget(label("替代：" + str(scene["alternative"]), "small", wrap=True))
        return card
