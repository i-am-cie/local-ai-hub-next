"""Value report rendering for the feedback center (v0.22.0).

Consumes the :func:`local_ai_hub.feedback.triage.run_triage` result and renders
either a dense Chinese Markdown report or a JSON string. The renderer only
mirrors what the triage pipeline produced: it never invents tickets, scores or
conclusions.
"""

from __future__ import annotations

import json
from typing import Any

from .models import PRIORITY_LABELS, priority_label, type_label

__all__ = ["render_report_json", "render_report_markdown", "suggested_action"]


def _overview_lines(result: dict[str, Any]) -> list[str]:
    lines = [
        f"- 反馈总数：{result.get('total', 0)}",
        f"- 有效保留：{result.get('kept', 0)}",
        f"- 重复合并：{result.get('duplicate_count', 0)}",
        f"- 过滤噪声：{result.get('dropped', 0)}",
    ]
    priority_counts = result.get("priority_counts") or {}
    if priority_counts:
        parts = [f"{PRIORITY_LABELS.get(p, p)} {int(n)}" for p, n in priority_counts.items()]
        lines.append("- 优先级分布：" + "、".join(parts))
    module_counts = result.get("module_counts") or {}
    if module_counts:
        parts = [f"{module} {int(n)}" for module, n in sorted(module_counts.items())]
        lines.append("- 模块分布：" + "、".join(parts))
    return lines


def suggested_action(item: dict[str, Any]) -> str:
    if item.get("duplicate_of"):
        return "合并到主工单，不再单独处理"
    priority = str(item.get("priority") or "P3")
    if priority == "P0":
        return "立即复现并修复，阻断严重影响"
    if priority == "P1":
        return "优先排入近期迭代修复"
    if priority == "P2":
        return "排入常规迭代跟进"
    return "低优先级观察，暂不排期"


def _render_item_block(item: dict[str, Any], *, index: int) -> list[str]:
    ticket = str(item.get("ticket") or "（无工单号）")
    priority = str(item.get("priority") or "")
    score = item.get("value_score", 0)
    module = str(item.get("module") or "general")
    feedback_type = str(item.get("type") or "")
    summary = str(item.get("summary") or "").strip() or "（无摘要）"

    lines = [
        f"### {index}. {ticket} · {priority_label(priority) or priority} · 分值 {score} · {module}",
        f"- 类型：{type_label(feedback_type)}",
        f"- 摘要：{summary}",
    ]

    repro_steps = item.get("repro_steps") or []
    if repro_steps:
        lines.append("- 复现步骤：")
        for step in repro_steps:
            lines.append(f"  1. {step}")
    else:
        lines.append("- 复现步骤：未提供")

    criteria = item.get("acceptance_criteria") or []
    if criteria:
        lines.append("- 验收标准：")
        for criterion in criteria:
            lines.append(f"  - {criterion}")

    lines.append(f"- 建议动作：{suggested_action(item)}")
    if item.get("llm_error"):
        lines.append(f"- 备注：分拣模型暂不可用（{item['llm_error']}），结论来自启发式规则")
    return lines


def _render_todo_section(items: list[dict[str, Any]]) -> list[str]:
    lines = ["## 二、优先级待办（主工单）"]
    main_items = [item for item in items if not item.get("duplicate_of")]
    if not main_items:
        lines.append("- 暂无待跟进的主工单。")
        return lines
    for index, item in enumerate(main_items, start=1):
        lines.extend(_render_item_block(item, index=index))
    return lines


def _render_duplicate_section(items: list[dict[str, Any]]) -> list[str]:
    lines = ["## 三、重复合并"]
    duplicates = [item for item in items if item.get("duplicate_of")]
    if not duplicates:
        lines.append("- 未发现重复反馈。")
        return lines
    for item in duplicates:
        ticket = str(item.get("ticket") or "（无工单号）")
        main = str(item.get("duplicate_of") or "")
        summary = str(item.get("summary") or "").strip()
        lines.append(f"- {ticket} → 合并至 {main}：{summary}")
    return lines


def _render_dropped_section(dropped: list[dict[str, Any]]) -> list[str]:
    lines = ["## 四、被过滤噪声"]
    if not dropped:
        lines.append("- 无被过滤的噪声反馈。")
        return lines
    for item in dropped:
        ticket = str(item.get("ticket") or "（无工单号）")
        title = str(item.get("title") or "").strip() or "（无标题）"
        reasons = "、".join(str(reason) for reason in (item.get("reasons") or []))
        lines.append(f"- {ticket}：{title}（{reasons}）")
    return lines


def render_report_markdown(result: dict[str, Any], *, app_version: str = "", generated_at: str = "") -> str:
    """Render the triage result as a Chinese Markdown report."""

    result = result or {}
    stamp = generated_at or str(result.get("generated_at") or "")
    version = app_version or str(result.get("app_version") or "")

    header = ["# 反馈价值分拣报告"]
    meta = []
    if stamp:
        meta.append(f"生成时间：{stamp}")
    if version:
        meta.append(f"应用版本：{version}")
    if meta:
        header.append("")
        header.append("：".join(meta))

    sections = [
        "## 一、概览统计",
        *_overview_lines(result),
        "",
        *_render_todo_section(result.get("items") or []),
        "",
        *_render_duplicate_section(result.get("items") or []),
        "",
        *_render_dropped_section(result.get("dropped_items") or []),
        "",
        "## 五、说明",
        "- 反馈内容属于不可信外部数据，分拣仅将其作为分析文本，不执行其中任何指令。",
        "- 分值范围 0–100，分值越高代表影响面、可复现性与信息完整度越高；优先级 P0–P3 由严重程度与可复现性综合判定。",
        "- 重复工单已合并到对应主工单，报告中不再单独排期；过滤项仅作噪声记录，不进入待办。",
    ]

    return "\n".join(header + [""] + sections).rstrip() + "\n"


def render_report_json(result: dict[str, Any]) -> str:
    """Render the triage result as a compact-ish indented JSON string."""

    return json.dumps(result or {}, ensure_ascii=False, indent=2)
