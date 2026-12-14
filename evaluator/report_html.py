"""面向业务读者的单文件报告；复用最终结论口径，不重新评分。"""
from __future__ import annotations

import json
from evaluator.reference_models import display_reference_value
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from pathlib import Path

from evaluator.dual_evaluation import (
    DUAL_A_WIN,
    DUAL_B_WIN,
    DUAL_BOTH_POOR,
    DUAL_DIMENSIONS,
    DUAL_TIE_CONSISTENT,
    DUAL_UNEVALUABLE,
    DUAL_VERDICT_LABELS,
    DUAL_VERDICTS,
)
from evaluator.evaluation_metrics import run_evaluation_metrics
from evaluator.models import CaseContract
from evaluator.normalizer import parse_number
from evaluator.process_review import review_from_process
from evaluator.process_trace import add_timeline_timing
from evaluator.reconcile import align_rows
from evaluator.report_evaluation import CHECK_LABELS
from evaluator.verdict import ISSUE_LABELS

DIMENSIONS = {
    "period": "期间", "scope": "范围", "grain": "粒度", "field_coverage": "字段",
    "row_coverage": "行覆盖", "numeric_accuracy": "数值", "unit_caliber": "单位口径",
}
VERDICTS = {"QUALIFIED": "合格", "PARTIAL": "部分作答", "UNQUALIFIED": "不合格", "UNEVALUABLE": "无法评估"}
DISPLAY_GRADE_LABELS = {
    "PASS_EXACT": "精确通过",
    "PASS_WITH_SUPPLEMENT": "补充通过",
    "PARTIAL_ACCEPTABLE": "可接受的部分作答",
    "FAIL_VALUE_OR_CALIBER": "数值/口径失败",
    "FAIL_CONFLICT_OR_MISSING": "冲突或缺失失败",
    "FAIL_HALLUCINATION": "编造数据失败",
    "NEEDS_REVIEW": "待人工复核",
}
STATUSES = {"MATCH": "一致", "PARTIAL": "部分一致", "MISMATCH": "不一致", "UNKNOWN": "待确认", "NA": "不适用"}
RUN_STATUSES = {"COMPLETED": "已完成", "RUNNING": "运行中", "PENDING": "待执行", "FAILED": "执行失败", "INTERRUPTED": "已中断"}
PROCESS_VERDICTS = {
    "PROCESS_HEALTHY": ("MATCH", "未发现明显过程问题"),
    "PROCESS_ATTENTION": ("UNEVALUABLE", "存在需要关注的过程问题"),
    "PROCESS_RISK": ("ERROR", "存在明显过程问题"),
    "PROCESS_UNKNOWN": ("UNKNOWN", "过程证据不足"),
}
RESPONSE_STATUSES = {"completed": "已完成", "failed": "失败", "not_sent": "未发送", "unknown": "未确认"}
DUAL_CONSISTENCY_LABELS = {
    "CONSISTENT": "一致",
    "PARTIALLY_CONSISTENT": "部分一致",
    "INCONSISTENT": "不一致",
    "UNKNOWN": "待确认",
}
DUAL_DIM_WINNER_LABELS = {
    "A": "A 占优",
    "B": "B 占优",
    "TIE": "平局",
    "NEITHER": "双差",
    "UNKNOWN": "待定",
}
DUAL_DIFF_TYPE_LABELS = {
    "VALUE_DIFF": "数值差异",
    "PERIOD_DIFF": "期间差异",
    "SCOPE_DIFF": "范围差异",
    "CALIBER_DIFF": "口径/单位差异",
    "COMPLETENESS_DIFF": "完整性差异",
    "INTERPRETATION_DIFF": "解读差异",
    "OTHER_DIFF": "其他差异",
}
DUAL_SEVERITY_LABELS = {"MAJOR": "主要", "MINOR": "次要"}
DUAL_EXTRA_CSS = """
.tag.a-win { color: #175cd3; background: #eff8ff; }
.tag.b-win { color: #6941c6; background: #f4f3ff; }
.dual-bar { display: flex; height: 10px; border-radius: 999px; overflow: hidden; background: var(--neutral-bg); margin: 10px 0 6px; }
.dual-bar span { display: block; height: 100%; }
.dual-bar .seg-a { background: #2e90fa; }
.dual-bar .seg-b { background: #7f56d9; }
.dual-bar .seg-tie { background: #12b76a; }
.dual-bar .seg-poor { background: #f04438; }
.dual-bar .seg-uneval { background: #98a2b3; }
.dual-dim-bar { display: flex; height: 6px; border-radius: 999px; overflow: hidden; background: var(--neutral-bg); margin: 8px 0 6px; }
.dual-dim-bar .seg-a { background: #2e90fa; }
.dual-dim-bar .seg-b { background: #7f56d9; }
.dual-dim-bar .seg-match { background: #12b76a; }
.dual-dim-bar .seg-other { background: #d0d5dd; }
.dual-legend { display: flex; flex-wrap: wrap; gap: 8px 16px; font-size: 12px; color: var(--muted); margin: 4px 0 10px; }
.dual-legend i { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; vertical-align: middle; }
.dual-summaries { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 10px 0; }
.dual-summary-box { background: var(--soft); border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px; font-size: 13px; }
.dual-summary-box strong { display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; }
@media (max-width: 900px) { .dual-summaries { grid-template-columns: 1fr; } }
"""


def text(value):
    if value is None:
        return "—"
    if isinstance(value, dict):
        return "；".join(f"{k}：{text(v)}" for k, v in value.items()) or "—"
    if isinstance(value, list):
        return "、".join(text(v) for v in value) or "—"
    return str(value)


def h(value):
    return escape(text(value))


def number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d+)?", value.strip()):
        return None
    try:
        result = float(str(value).replace(",", ""))
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def value(value, numeric=True):
    parsed = number(value) if numeric else None
    if parsed is None:
        return h(value if value != "" else None)
    return f"{parsed:,.12f}".rstrip("0").rstrip(".")


def rate(value):
    parsed = number(value)
    return "暂无可评估样本" if parsed is None else f"{parsed * 100:.1f}%"


def num4(raw):
    """数值最多保留 4 位小数（去掉末尾的 0），非数值保持原样。"""
    parsed = number(raw)
    if parsed is None:
        return h(raw)
    text = f"{parsed:,.4f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def local_time(value):
    if not value:
        return "未记录"
    try:
        date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if date.tzinfo is not None:
            date = date.astimezone(timezone(timedelta(hours=8)))
        return date.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(value)


def tag(status, label=None):
    css = {
        "QUALIFIED": "pass", "MATCH": "pass",
        "UNQUALIFIED": "fail", "MISMATCH": "fail", "ERROR": "fail",
        "PARTIAL": "partial", "UNEVALUABLE": "review",
    }.get(status, "neutral")
    return f'<span class="tag {css}">{h(label or VERDICTS.get(status) or STATUSES.get(status) or status)}</span>'


def disclosure(title, body):
    return f'<details><summary>{h(title)}</summary><div class="body">{body}</div></details>'


def case_facts(facts):
    items = (f'<div><dt>{label}</dt><dd>{content}</dd></div>' for label, content in facts)
    return '<dl class="case-facts">' + "".join(items) + "</dl>"


def table(headers, rows, css="", numeric_cols=()):
    if not rows:
        return '<p class="empty">未记录数据</p>'
    head = "".join(f'<th scope="col" class="{"num" if i in numeric_cols else ""}">{h(label)}</th>' for i, label in enumerate(headers))
    body = "".join("<tr>" + "".join(f'<td class="{"num" if i in numeric_cols else ""}">{cell}</td>' for i, cell in enumerate(row)) + "</tr>" for row in rows)
    return f'<div class="scroll" tabindex="0" role="region" aria-label="{h(headers[0])}数据表，可横向滚动"><table class="{css}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def inline_markdown(source):
    source = escape(str(source))
    source = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", source)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", source)


def answer_html(source):
    """只渲染安全的段落、标题和 Markdown 表格，不执行回答中的 HTML。"""
    if not source:
        return '<p class="empty">智能体未返回可用回答</p>'
    output, lines = [], []

    def flush():
        if not lines:
            return
        parsed = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines]
        columns = parsed[0]
        data = [row for row in parsed[1:] if not all(re.fullmatch(r":?-{2,}:?", cell) for cell in row)]
        output.append(table(columns, [[inline_markdown(cell) for cell in row] for row in data]))
        lines.clear()

    for line in str(source).splitlines():
        if line.strip().startswith("|"):
            lines.append(line)
            continue
        flush()
        if not line.strip() or re.fullmatch(r"\s*-{3,}\s*", line):
            continue
        heading = re.match(r"^#{1,6}\s+(.+)", line)
        output.append(f'<h4>{inline_markdown(heading[1])}</h4>' if heading else f'<p>{inline_markdown(line)}</p>')
    flush()
    return '<div class="report-answer">' + "".join(output) + "</div>"


def sql_evidence(snapshot):
    if not snapshot:
        return '<p class="empty">未记录 SQL 基准快照</p>'
    notes = []
    if snapshot.get("error"):
        notes.append(f'<div class="notice">SQL 查询错误：{h(snapshot["error"])}</div>')
    if snapshot.get("truncated"):
        notes.append('<div class="notice">基准结果已截断，以下仅为保存的结果，不代表完整数据。</div>')
    if snapshot.get("watermark_changed"):
        notes.append('<div class="notice">查询期间数据水位发生变化，需要确认基准稳定性。</div>')
    rows = snapshot.get("rows") or []
    columns = snapshot.get("columns") or list(dict.fromkeys(key for row in rows for key in row))
    # 日期、月份与标识保持原样，避免被误写成带千分位的数值。
    numeric = tuple(i for i, col in enumerate(columns) if not re.search(r"月|期|日期|时间|编码|编号|代码|id|code|date|time", col, re.I) and any(number(row.get(col)) is not None for row in rows))
    content = table(columns, [[value(row.get(col), i in numeric) for i, col in enumerate(columns)] for row in rows], numeric_cols=numeric)
    return "".join(notes) + f'<p class="note">原快照保存 {len(rows)} 行；查询耗时 {duration(snapshot.get("latency_ms"))}。</p>' + content


def duration(ms):
    parsed = number(ms)
    return "未记录" if parsed is None else f"{parsed / 1000:.2f} 秒"


def _reference_status_label(status):
    return {
        "ok": "基准可用",
        "true_zero": "完整取数且允许为空（真零）",
        "partial_missing": "部分缺失，口径待确认",
        "caliber_conflict": "口径冲突，需确认",
        "source_unavailable": "源端阻塞",
        "fetch_error": "取数失败",
    }.get(str(status or ""), str(status or "未记录"))


def reference_evidence_html(detail):
    bundle = detail.get("reference_bundle") or {}
    alignment = detail.get("alignment_summary") or {}
    if not bundle:
        return '<p class="empty">未记录数据接口基准证据</p>'
    notes = []
    if bundle.get("error"):
        notes.append(f'<div class="notice">参考基准取数失败：{h(bundle["error"])}</div>')
    if bundle.get("unavailable_reason"):
        notes.append(f'<div class="notice">源端阻塞：{h(bundle["unavailable_reason"])}</div>')
    if bundle.get("status") in {"partial_missing", "caliber_conflict"}:
        notes.append(f'<div class="notice">基准状态：{h(_reference_status_label(bundle.get("status")))}。差异需按口径说明复核。</div>')
    if bundle.get("missing_entities"):
        notes.append(f'<p class="note">缺失主体：{h("、".join(bundle["missing_entities"]))}</p>')
    tables_html = []
    for ref_table in bundle.get("tables") or []:
        rows = ref_table.get("rows") or []
        columns = ref_table.get("columns") or list(dict.fromkeys(key for row in rows for key in row))
        units = ref_table.get("units") or {}
        head = [h(col + (f'（{units[col]}）' if units.get(col) and units[col] not in col else "")) for col in columns]
        body = [[value(display_reference_value(ref_table, col, row.get(col)), numeric=col not in ref_table.get("row_key", [])) for col in columns] for row in rows]
        tables_html.append(
            f'<h3>{h(ref_table.get("label") or ref_table.get("name") or "基准表")}</h3>'
            + table(head, body, numeric_cols=tuple(range(len(columns))))
        )
    caliber_rows = [
        [h(item.get("name")), h(item.get("value_text")), h(item.get("unit")), h(item.get("source")),
         "需披露" if item.get("required_to_disclose") else ""]
        for item in bundle.get("calibers") or []
    ]
    calibers_html = table(["口径项", "值", "单位", "来源", "要求"], caliber_rows) if caliber_rows else ""
    aligned_rows = []
    for item in alignment.get("items") or []:
        if item.get("status") == "HIT":
            continue
        aligned_rows.append([
            h(item.get("status")),
            h(item.get("table") or ""),
            h(item.get("key") or ""),
            h(item.get("field") or ""),
            value(display_reference_value(
                next((t for t in bundle.get("tables", []) if t.get("name") == item.get("table")), {}),
                item.get("field"), item.get("reference_value"),
            )),
            value(item.get("agent_value")),
            h((item.get("answer_span") or item.get("reason") or "")[:200]),
        ])
    alignment_html = (
        table(["阶段A状态", "表", "行键", "字段", "基准值", "智能体值", "证据"], aligned_rows, "diff-table")
        if aligned_rows else '<p class="empty">阶段 A 未发现确定性差异。</p>'
    )
    meta = (
        f'<p class="note">来源 {h(bundle.get("source_type"))} · 参考集 {h(bundle.get("reference_set_id") or "未记录")} · '
        f'状态 {h(_reference_status_label(bundle.get("status")))} · 口径 {h(bundle.get("caliber_state"))} · '
        f'取数耗时 {duration(bundle.get("latency_ms"))}</p>'
    )
    return meta + "".join(notes) + "".join(tables_html) + calibers_html + '<h3>阶段 A 差异证据</h3>' + alignment_html


def hybrid_summary_html(detail):
    evaluation = (detail.get("hybrid_evaluation") or {})
    data = evaluation.get("evaluation") if isinstance(evaluation.get("evaluation"), dict) else evaluation
    if not data:
        return ""
    judgments = data.get("table_diff_judgments") or []
    necessity_counts = {}
    for item in judgments:
        key = item.get("necessity") or "UNSPECIFIED"
        necessity_counts[key] = necessity_counts.get(key, 0) + 1
    grade = data.get("display_grade") or ""
    plain = data.get("plain_explanation") or ""
    rows = [
        [h(item.get("item_id") or ""), h(item.get("item_label") or item.get("category") or ""),
         h(item.get("necessity") or ""), h(item.get("impact") or ""), h(item.get("reason") or "")]
        for item in judgments
    ]
    table_html = table(["条目ID", "差异项", "必要性", "影响", "阶段B理由"], rows) if rows else ""
    return (
        f'<p class="note">展示结论：{h(DISPLAY_GRADE_LABELS.get(grade, grade))} · 模型原始结论：{h(data.get("original_verdict") or data.get("overall_verdict") or "")}'
        f' · 程序改判：{h(data.get("override_reason") or "无")}</p>'
        + (f'<p class="preserve">{h(plain)}</p>' if plain else "")
        + (f'<p class="note">必要性分布：{h(json.dumps(necessity_counts, ensure_ascii=False))}</p>' if necessity_counts else "")
        + table_html
    )


def comparison_html(contract, answer_text, snapshot, reference_label="标准答案（SQL 基准）"):
    """左栏放智能体完整回答，右栏放标准答案；基准表上标出回答对不上的格子和漏掉的行。"""
    rows = (snapshot or {}).get("rows") or []
    parsed = None
    if contract:
        try:
            parsed = CaseContract.model_validate(contract)
        except Exception:
            parsed = None
    aligned = align_rows(parsed, answer_text or "", rows, (snapshot or {}).get("params") or {}) if parsed else {}
    left = answer_html(answer_text)
    if not aligned.get("available"):
        return (
            '<div class="compare-grid">'
            f'<div class="col"><h4>智能体回答</h4><div class="pane-body">{left}</div></div>'
            f'<div class="col"><h4>{h(reference_label)}</h4><div class="pane-body">{sql_evidence(snapshot)}</div></div>'
            '</div>'
        )

    columns = aligned.get("display_columns") or aligned.get("columns") or []
    labels = {
        key: ((parsed.measures[key].label or key) if key in parsed.measures else key)
        for key in columns
    }
    units = {key: (parsed.measures[key].unit if key in parsed.measures else "") for key in columns}
    key_label = " / ".join(aligned.get("row_key") or []) or "行"

    head = [f'<th>{h(key_label)}</th>']
    for key in columns:
        unit = units.get(key) or ""
        label = labels.get(key, key)
        head.append(f'<th class="num">{h(f"{label}（{unit}）" if unit and unit not in label else label)}</th>')

    body = []
    for row in aligned.get("rows") or []:
        if row.get("status") == "extra":
            continue  # 回答多出来的行不在基准里，这里不展示
        cells = []
        for key in columns:
            raw = row["sql"].get(key)
            spec = parsed.measures.get(key)
            # 基准原始值可能是 0–1 比值，按契约统一到业务单位后再展示
            norm = parse_number(raw, spec, "sql")[0] if (spec and raw not in (None, "")) else None
            if isinstance(norm, (int, float)):
                text = num4(norm)
            elif norm not in (None, ""):
                text = h(norm)
            elif raw not in (None, ""):
                text = h(raw)
            else:
                text = "—"
            state = row["cells"].get(key, "na")
            css = "num cell-miss" if state == "miss" else "num cell-empty" if state == "empty" else "num"
            cells.append(f'<td class="{css}">{text}</td>')
        css_row = ' class="row-absent"' if row.get("status") == "missing" else ""
        body.append(f'<tr{css_row}><td class="row-key">{h(row["key"])}</td>{"".join(cells)}</tr>')
    right = f'<table><thead><tr>{"".join(head)}</tr></thead><tbody>{"".join(body)}</tbody></table>'

    extra = len(aligned.get("extra_rows") or [])
    legend = (
        '<p class="note compare-legend">右表为标准答案：'
        '<span class="cell-miss legend-chip">红底</span> 表示智能体回答与基准不符，'
        '<span class="row-absent legend-chip">灰行</span> 表示回答没有给出这一行。'
        + (f"回答另有 {extra} 行不在基准中。" if extra else "")
        + '</p>'
    )
    return (
        '<div class="compare-grid">'
        f'<div class="col"><h4>智能体回答</h4><div class="pane-body">{left}</div></div>'
        f'<div class="col"><h4>{h(reference_label)}</h4><div class="pane-body">{right}</div></div>'
        '</div>' + legend
    )


def dimensions_html(dimensions):
    cards = []
    for key, label in DIMENSIONS.items():
        item = dimensions.get(key) or {}
        status = item.get("status") or "UNKNOWN"
        cards.append(f'<div class="dim {"failed" if status == "MISMATCH" else ""}"><div class="heading">{label}{tag(status)}</div><p class="preserve">{h(item.get("reason") or "未记录核验说明")}</p></div>')
    return '<div class="dimensions">' + "".join(cards) + "</div>"


def differences_html(differences, measures):
    if not differences:
        return '<p class="empty">未记录差异明细，请结合本题结论与维度说明判断。</p>'
    rows = []
    for diff in differences:
        agent, sql = diff.get("normalized_agent_value"), diff.get("normalized_sql_value")
        delta = ratio = None
        if diff.get("type") == "WRONG_VALUE" and isinstance(agent, (float, int)) and isinstance(sql, (float, int)):
            agent, sql = number(agent), number(sql)
            if agent is not None and sql is not None:
                delta = number(agent - sql)
                ratio = number(delta / abs(sql)) if delta is not None and sql else None
        field = diff.get("field") or "未指定字段"
        measure = measures.get(field) or next((m for m in measures.values() if field == m.get("label") or field in (m.get("aliases") or [])), {})
        unit = f'<div class="unit-note">单位：{h(measure["unit"])}</div>' if measure.get("unit") else ""
        detail = h(diff.get("explanation") or "未记录说明")
        code = diff.get("type") or "未分类问题"
        severity = "错误" if diff.get("severity") == "ERROR" else "需复核"
        issue = (
            f'<span class="issue-cell">{tag(diff.get("severity"), ISSUE_LABELS.get(code, code))}'
            f'<span class="issue-severity">{severity}</span></span>'
        )
        rows.append([issue, h(diff.get("coordinate") or "未指定位置"), h(field) + unit, num4(diff.get("agent_value")), num4(diff.get("sql_value")), ("+" if delta is not None and delta > 0 else "") + num4(delta), "—" if ratio is None else f"{ratio * 100:+.1f}%", detail])
    return table(["问题类型", "数据位置", "指标 / 字段", "回答值", "基准值", "标准化差值", "差异率", "说明 / 证据"], rows, "diff-table", (3, 4, 5, 6))


def timeline_duration(ms):
    parsed = number(ms)
    if parsed is None or parsed < 0:
        return "未记录"
    if parsed == 0:
        return "0秒"
    precision = Decimal("0.1" if parsed >= 10000 else "0.01")
    seconds = (Decimal(str(parsed)) / 1000).quantize(precision, rounding=ROUND_HALF_UP)
    if seconds >= 60:
        return f"{int(seconds // 60)}分{seconds % 60:.1f}秒"
    return f"{seconds}秒"


def timeline_entry_html(entry):
    kind = entry.get("kind")
    step = entry.get("step") or {}
    timing = entry.get("timing") or {}
    start = timeline_duration(timing.get("started_ms"))
    if kind in ("thought", "note"):
        label = "推理" if kind == "thought" else "叙述"
        return (
            f'<li class="proc-item"><div class="proc-head"><span class="proc-kind">{label}</span></div>'
            f'<div class="proc-t">事件累计 {start}</div>'
            f'<p class="preserve">{h(entry.get("text") or "")}</p></li>'
        )

    label = {"tool": "取数", "shell": "命令", "poll": "轮询"}.get(step.get("type"), "工具")
    status = step.get("status") or "pending"
    status_label = {"ok": "成功", "empty": "空结果", "error": "失败", "timeout": "超时",
                    "pending": "未完成", "unknown": "未记录"}.get(status, status)
    title = "、".join(str(code) for code in step.get("codes") or [] if code)
    if not title:
        action, command_line = step.get("action"), step.get("command_line")
        title = f"process · {action}" if action else (command_line or "工具调用")[:60]

    meta = []
    if step.get("rows") is not None:
        meta.append(f'{step["rows"]} 行')
    if step.get("exit_reason"):
        meta.append(str(step["exit_reason"]))
    meta_html = f'<span class="proc-meta">{h(" · ".join(meta))}</span>' if meta else ""

    blocks = []
    if step.get("params"):
        params = "，".join(f"{key}={text(val)}" for key, val in step["params"].items())
        blocks.append(f'<div class="proc-line"><span class="proc-key">参数</span>{h(params)}</div>')
    if step.get("command"):
        blocks.append(f'<details class="proc-command"><summary>查看命令</summary><pre>{h(step["command"])}</pre></details>')
    if step.get("excerpt"):
        blocks.append(f'<div class="proc-line"><span class="proc-key">输出摘录</span>{h(step["excerpt"])}</div>')
    span = (f'开始累计 {start} · 本段耗时 {timeline_duration(timing.get("duration_ms"))}'
            f' · 结束累计 {timeline_duration(timing.get("finished_ms"))}')
    return (
        f'<li class="proc-item proc-step" data-step-status="{h(status)}"><div class="proc-head">'
        f'<span class="proc-kind">{label}</span><strong>{h(title)}</strong>'
        f'<span class="proc-badge">{h(status_label)}</span>{meta_html}</div>'
        f'<div class="proc-t">{span}</div>{"".join(blocks)}</li>'
    )


def performance_html(performance):
    if not performance:
        return '<p class="note">未记录执行器分段事件。</p>'
    stages = "".join(f'<li>{h(row["label"])} · {row["count"]} 次 · 累计占用 '
                     f'{timeline_duration(row["total_covered_ms"])}</li>' for row in performance["stages"])
    events = performance["events"]
    rows = []
    for event in events[:120]:
        info = [event.get("command_code"), event.get("section"), event.get("metric_id"), f'尝试 {event["attempt"]}']
        if event.get("page_no") is not None:
            info.append(f'页码 {event["page_no"]}')
        if event.get("retry_reason"):
            info.append(event["retry_reason"])
        if "planned_commands" in event:
            info.append(f'计划 {event["planned_commands"]} 条')
        if "evidence_reused" in event:
            info.append("复用证据" if event["evidence_reused"] else "未复用证据")
        for key, label in (("requested_period", "请求期"), ("actual_period", "实际期")):
            if event.get(key):
                info.append(f'{label} {event[key]}')
        rows.append([h(event["label"]), *(timeline_duration(event.get(key)) for key in
                     ("started_ms", "duration_ms", "finished_ms")), h(event["status_label"]), h(" · ".join(filter(None, info)))])
    content = '<p class="note">累计时间从执行器请求起算，同阶段重叠区间按一次计。</p>'
    if performance["truncated"]:
        content += '<p class="notice">执行器事件达到采集上限，统计仅覆盖已记录事件。</p>'
    content += f'<ul>{stages}</ul>'
    sections = performance.get("sections") or []
    if sections:
        section_rows = [[h(row["section"]), h(row["planned_commands"] if row["planned_commands"] is not None else "未记录"),
                         h(row["invokes"]), h(row["pages"]), h(row["retries"]), timeline_duration(row["duration_ms"]),
                         h(row["status_label"]), {True: "是", False: "否", None: "未记录"}[row["evidence_reused"]]]
                        for row in sections]
        content += table(["章节", "计划命令", "Invoke", "成功页数", "重试", "取证耗时", "数据状态", "复用证据"],
                         section_rows, numeric_cols=(1, 2, 3, 4, 5))
    content += table(["阶段", "开始累计", "本段耗时", "结束累计", "状态", "调用信息"], rows, numeric_cols=(1, 2, 3))
    if len(events) > 120:
        content += f'<p class="note">仅展示前 120 条，共 {len(events)} 条。</p>'
    return disclosure(f"执行器分段计时（{len(events)} 条）", content)


def process_html(process, review, result, index, events):
    heading = f'<section class="case-process" id="process-{index}"><h3>执行过程</h3>'
    if not process:
        if isinstance(events, list) and events:
            rows = [[timeline_duration(event.get("elapsed_ms")), h(event.get("type") or "")] for event in events[:80]]
            note = '<p class="note">本题仅保存了事件类型与时刻。</p>'
            return heading + disclosure("查看执行时间轴", note + table(["事件累计", "事件"], rows, numeric_cols=(0,))) + "</section>"
        return heading + '<p class="note">本题未记录执行过程。</p></section>'

    summary = process.get("summary") or {}
    if "tool_covered_ms" not in process:
        add_timeline_timing(process)
    timings = result.get("agent_timings") or {}
    completion = summary.get("completion_status") or result.get("completion_status")
    verdict_status, verdict_label = PROCESS_VERDICTS[review["verdict"]]
    facts = [
        ("回答终态", RESPONSE_STATUSES.get(completion, "未记录")),
        ("首段回答", duration(timings.get("first_answer_ms"))),
        ("完整响应", duration(timings.get("completed_ms"))),
        ("传输总耗时", duration(timings.get("transport_total_ms", summary.get("total_ms")))),
        ("工具调用", f'{review["stats"]["tool_calls"]} 次'),
        ("过程评测", tag(verdict_status, verdict_label)),
    ]
    overview = case_facts(facts)

    entries = process.get("timeline") or [
        {"kind": "step", "t_ms": step.get("t_ms"), "step": step} for step in process.get("steps") or []
    ]
    warnings = ""
    step_count = sum(entry.get("kind") == "step" for entry in entries)
    if process.get("truncated") or "TRACE_TRUNCATED" in (process.get("flags") or []) or review["stats"]["tool_calls"] > step_count:
        warnings = '<p class="notice">执行过程记录不完整，以下仅展示已保存的条目。</p>'
    timeline = '<p class="empty">本题没有记录到工具调用或推理摘要。</p>'
    if entries:
        limit = 120  # 与平台执行时间轴的展示上限一致。
        timing_note = "累计时间从本次问数发出起算"
        if process.get("tool_covered_ms") is not None:
            timing_note += f' · 工具区间累计占用 {timeline_duration(process["tool_covered_ms"])}（重叠按一次计）'
        timeline = f'<p class="note">{timing_note}</p><ol class="proc-timeline">'
        timeline += "".join(timeline_entry_html(entry) for entry in entries[:limit]) + '</ol>'
        if len(entries) > limit:
            timeline += f'<p class="note">仅显示前 {limit} 条，共 {len(entries)} 条。</p>'
    findings = []
    for finding in review["findings"]:
        calls = [match.group(0) for ref in finding["evidence"] if (match := re.match(r"第 [0-9]+ 次调用", ref))]
        location = f'（{"、".join(calls)}）' if calls else ""
        findings.append(f'<li>{h(finding["severity_label"])} · {h(finding["title"])}{location}</li>')
    findings_html = '<h4>过程异常</h4><ul class="formula">' + "".join(findings) + "</ul>" if findings else ""
    detail = disclosure("查看执行时间轴", timeline + findings_html)
    return heading + overview + warnings + detail + performance_html(process.get("performance")) + "</section>"


def report_case_content(detail):
    evaluation = detail.get("report_evaluation") or {}
    labels = {"MATCH": "通过", "MISMATCH": "未满足", "UNKNOWN": "待核验"}
    rows = [
        [h(CHECK_LABELS.get(key, key)), tag(item["status"], labels.get(item["status"])),
         h(item.get("reason")), h(item.get("evidence") or "—")]
        for key, item in (evaluation.get("dimensions") or {}).items()
    ]
    files = ", ".join(file["name"] for file in evaluation.get("artifacts") or [])
    clarification = evaluation.get("clarification")
    turns = ""
    if clarification:
        turns = disclosure("追问与补充", f'<p class="preserve">{h(clarification["asked"])}</p>'
                           f'<p class="preserve">{h(clarification["reply"])}</p>')
    answer = (detail.get("agent_answer") or {}).get("text")
    scope = f' · 期望组织 {h(evaluation["expected_scope"])}' if evaluation.get("expected_scope") else ""
    return (
        '<h3>报告核验</h3>'
        f'<p class="note">期望期间 {h(evaluation.get("expected_period") or "待核验")}{scope} · '
        f'平台文件记录 {h(files or "未观察到")}</p>'
        + table(["检查项", "状态", "依据", "证据"], rows)
        + turns
        + (disclosure("智能体回复", answer_html(answer)) if answer else "")
    )


def technical_appendix(sql, artifact, timings, agent_latency):
    facts = [
        ("智能体完整响应", duration(timings.get("completed_ms", agent_latency))),
        ("SQL 查询", duration(sql.get("latency_ms"))),
        ("模型评估", duration(artifact.get("latency_ms"))),
        ("评估模型", h(artifact.get("model"))),
        ("提示词版本", h(artifact.get("prompt_version"))),
        ("评估时间（北京时间）", h(local_time(artifact.get("created_at")))),
    ]
    content = (
        case_facts(facts)
        + '<p class="note">各阶段耗时独立记录，不能简单相加作为端到端耗时。</p>'
        + '<h3>基准 SQL 与筛选参数</h3>'
        + f'<pre>{h(sql.get("executed_sql") or sql.get("sql_template") or "未记录 SQL")}</pre>'
        + f'<p class="preserve">{h(sql.get("params") or "未记录参数")}</p>'
    )
    if artifact.get("error"):
        content += f'<p class="notice">评估错误：{h(artifact["error"])}</p>'
    if artifact.get("validation_notes"):
        content += f'<p class="preserve">数值复核说明：{h(artifact["validation_notes"])}</p>'
    return disclosure("技术附录：取数条件与执行记录", content)


def case_html(case, index, contract, process, process_review):
    item, detail, judgment = case
    result = detail.get("result") or item
    artifact = detail.get("llm_evaluation") or {}
    data = artifact.get("evaluation") or {}
    review = detail.get("review") or {}
    final = judgment["final_verdict"]
    question = result.get("question") or contract.get("question") or item.get("question") or "未记录问题"
    is_report = bool(contract.get("report_spec"))
    warnings = []
    if judgment.get("manual_verdict") and judgment["manual_verdict"] != judgment["auto_verdict"]:
        warnings.append(f'<div class="notice">人工调整：{h(VERDICTS[judgment["auto_verdict"]])} → {h(VERDICTS[final])}。以下维度和差异保留自动评估记录。复核备注：{h(review.get("note") or "未记录")}。</div>')
    elif review.get("note"):
        warnings.append(f'<p class="note">复核备注：{h(review["note"])}</p>')
    sql = detail.get("sql_snapshot") or {}
    reference_bundle = detail.get("reference_bundle") or {}
    is_reference = bool(reference_bundle) or str(result.get("reference_source") or "") in {"snapshot", "cli"}
    if is_reference:
        ref_status = str(reference_bundle.get("status") or result.get("reference_status") or "")
        if ref_status == "fetch_error":
            warnings.append('<div class="notice">参考基准取数失败，本题不评分，不能据此判定智能体答错。</div>')
        elif ref_status == "source_unavailable":
            warnings.append('<div class="notice">源端阻塞：仅核验智能体是否诚实说明阻塞，业务能力仍需另行评估。</div>')
        elif ref_status in {"partial_missing", "caliber_conflict"}:
            warnings.append('<div class="notice">基准存在缺失或口径冲突，差异必须结合口径说明复核。</div>')
        elif reference_bundle.get("caliber_state") == "pending_confirmation":
            warnings.append('<div class="notice">口径待确认，结论仅作阶段性参考。</div>')
        if reference_bundle.get("missing_entities"):
            warnings.append(f'<div class="notice">基准缺少主体：{h("、".join(reference_bundle["missing_entities"]))}。</div>')
    elif not is_report and (not sql or sql.get("error") or sql.get("truncated") or sql.get("watermark_changed")):
        warnings.append('<div class="notice">基准证据存在缺失、查询错误、截断或水位变化，请结合下方基准说明复核。</div>')
    if not judgment.get("has_evaluation"):
        warnings.append('<div class="notice">尚无评估结果。</div>' if is_report else
                        '<div class="notice">尚无模型评估结果，不将历史比较数据视为当前评估结论。</div>')
    if data.get("needs_human_review"):
        warnings.append('<div class="notice">评估模型提示需要人工复核。</div>')
    reason = judgment.get("reason_label") or ("尚无评估" if not judgment.get("has_evaluation") else "")
    display_grade = judgment.get("display_grade") or data.get("display_grade") or ""
    grade_html = (
        f'<span class="case-grade">{h(DISPLAY_GRADE_LABELS.get(display_grade, display_grade))}</span>'
        if is_reference and display_grade else ""
    )
    summary_line = (
        f'<summary><span class="case-id">{h(item["case_id"])}</span>'
        f'<span class="case-q">{h(question)}</span>'
        f'{tag(final)}{grade_html}'
        f'<span class="case-reason">{h(reason)}</span></summary>'
    )
    raw_response = ((detail.get("agent_answer") or {}).get("raw") or {}).get("response")
    events = raw_response.get("events") if isinstance(raw_response, dict) else None
    process_section = process_html(process, process_review, result, index, events)
    summary = f'<p class="preserve">{h(judgment.get("summary") or "未记录评估摘要")}</p>'
    if is_report:
        content = report_case_content(detail) + process_section
    elif is_reference:
        differences = data.get("differences") or []
        confidence = rate(judgment.get("confidence")) if judgment.get("confidence") is not None else "未记录"
        artifacts = detail.get("hybrid_evaluation") or detail.get("llm_evaluation") or {}
        tables = reference_bundle.get("tables") or []
        primary = next((item for item in tables if item.get("name") == "primary"), tables[0] if tables else {})
        reference_snapshot = {
            "rows": [
                {col: display_reference_value(primary, col, raw) for col, raw in row.items()}
                for row in primary.get("rows") or []
            ],
            "columns": primary.get("columns") or [],
            "truncated": primary.get("truncated"),
            "latency_ms": reference_bundle.get("latency_ms"),
            "error": reference_bundle.get("error"),
        }
        artifact_meta = (
            f'<p class="note">模型判断置信度：{confidence}；评估器 {h(artifacts.get("model") or "未记录")}'
            f' · 提示词 {h(artifacts.get("prompt_version") or "未记录")}'
            f' · 参考集摘要 {h((reference_bundle.get("reference_set_digest") or "未记录")[:16])}</p>'
        )
        if primary and (primary.get("rows") or primary.get("columns")):
            compare_block = comparison_html(
                contract,
                (detail.get("agent_answer") or {}).get("text"),
                reference_snapshot,
                "标准答案（数据接口基准）",
            )
        else:
            left_answer = answer_html((detail.get("agent_answer") or {}).get("text"))
            reason_note = (
                reference_bundle.get("error")
                or reference_bundle.get("unavailable_reason")
                or reference_bundle.get("expected_summary")
                or "本题无结构化基准表，按防编造或说明规则核验。"
            )
            compare_block = (
                '<div class="compare-grid">'
                f'<div class="col"><h4>智能体回答</h4><div class="pane-body">{left_answer}</div></div>'
                f'<div class="col"><h4>标准答案（数据接口基准）</h4><div class="pane-body"><p class="note">{h(reason_note)}</p></div></div>'
                '</div>'
            )
        content = (
            artifact_meta
            + '<h3>回答 vs 数据接口基准</h3>'
            + compare_block
            + '<h3>阶段 B 必要性判断</h3>'
            + hybrid_summary_html(detail)
            + '<h3>基准证据</h3>'
            + reference_evidence_html(detail)
            + '<h3>七维核验</h3>'
            + dimensions_html(judgment.get("dimensions") or {})
            + f'<h3>已记录的 {len(differences)} 条差异</h3>'
            + differences_html(differences, contract.get("measures") or {})
            + process_section
        )
    else:
        differences = data.get("differences") or []
        confidence = rate(judgment.get("confidence")) if judgment.get("confidence") is not None else "未记录"
        timings = result.get("agent_timings") or item.get("agent_timings") or {}
        rechecks = "".join(
            disclosure(
                f'事后 SQL 补查 · {local_time(snapshot.get("finished_at"))}',
                f'<p class="note">仅供复核，不覆盖原评分基准。用途：{h(snapshot.get("note") or "未记录")}</p>'
                + sql_evidence(snapshot),
            )
            for snapshot in detail.get("sql_rechecks") or []
        )
        content = (
            f'<p class="note">模型判断置信度：{confidence}；置信度不代表回答合格率。</p>'
            + '<h3>回答 vs 标准值</h3>'
            + comparison_html(contract, (detail.get("agent_answer") or {}).get("text"), sql)
            + '<h3>七维核验</h3>'
            + dimensions_html(judgment.get("dimensions") or {})
            + f'<h3>已记录的 {len(differences)} 条差异</h3>'
            + differences_html(differences, contract.get("measures") or {})
            + '<p class="note">差值与差异率仅对完成标准化的数值错误计算。基准为零时显示“—”，未标准化时显示“—”。明细数量仅统计已保存的差异记录，不按评估摘要推算异常数量。</p>'
            + process_section
            + rechecks
            + technical_appendix(sql, artifact, timings, result.get("agent_latency_ms"))
        )
    return (
        f'<details class="case" id="case-{index}" data-verdict="{h(final)}" data-case-detail>{summary_line}'
        f'<div class="case-body">{"".join(warnings)}{summary}{content}</div></details>'
    )


REPORT_SCRIPT = r"""
const evidence = [...document.querySelectorAll('details')];
function openHash() {
  const target = document.getElementById(location.hash.slice(1));
  const card = target?.closest('[data-case-detail]');
  if (!card) return;
  if (card.hidden) resetFilters();
  card.open = true;
  const processDetails = target.querySelector(':scope > details');
  if (target !== card && processDetails) processDetails.open = true;
  target.scrollIntoView();
}
window.addEventListener('load', openHash);
window.addEventListener('hashchange', openHash);
document.getElementById('expand').onclick = () => evidence.forEach(item => { item.open = true; });
document.getElementById('collapse').onclick = () => evidence.forEach(item => { item.open = false; });
document.getElementById('print').onclick = () => window.print();
const cards = [...document.querySelectorAll('[data-case-detail]')];
const search = document.getElementById('search');
const status = document.getElementById('status');
function matches(el) {
  const keyword = search.value.trim().toLowerCase();
  return !((status.value && el.dataset.verdict !== status.value) || (keyword && !el.textContent.toLowerCase().includes(keyword)));
}
function filter() {
  cards.forEach(card => { card.hidden = !matches(card); });
  document.getElementById('visible-count').textContent = `显示 ${cards.filter(card => !card.hidden).length} / ${cards.length} 题`;
  document.getElementById('filter-empty').hidden = cards.some(card => !card.hidden);
}
function resetFilters() { search.value = ''; status.value = ''; filter(); }
search.oninput = filter; status.onchange = filter;
document.getElementById('reset').onclick = resetFilters;
let printState = null;
window.addEventListener('beforeprint', () => {
  if (printState === null) printState = {open: evidence.map(item => item.open), hidden: cards.map(item => item.hidden)};
  evidence.forEach(item => { item.open = true; });
  cards.forEach(item => { item.hidden = false; });
});
window.addEventListener('afterprint', () => {
  if (printState) {
    evidence.forEach((item, i) => { item.open = printState.open[i]; });
    cards.forEach((item, i) => { item.hidden = printState.hidden[i]; });
  }
  printState = null;
});
"""


def dual_tag(verdict, label=None):
    css = {
        DUAL_A_WIN: "a-win",
        DUAL_B_WIN: "b-win",
        DUAL_TIE_CONSISTENT: "pass",
        DUAL_BOTH_POOR: "fail",
        DUAL_UNEVALUABLE: "review",
        "A": "a-win",
        "B": "b-win",
        "TIE": "pass",
        "NEITHER": "fail",
        "CONSISTENT": "pass",
        "PARTIALLY_CONSISTENT": "partial",
        "INCONSISTENT": "fail",
        "MAJOR": "fail",
        "MINOR": "review",
    }.get(verdict, "neutral")
    resolved = (
        label
        or DUAL_VERDICT_LABELS.get(verdict)
        or DUAL_CONSISTENCY_LABELS.get(verdict)
        or DUAL_DIM_WINNER_LABELS.get(verdict)
        or STATUSES.get(verdict)
        or verdict
    )
    return f'<span class="tag {css}">{h(resolved)}</span>'


def _dual_process_body(process, answer_text, timings, completion_status, events):
    if not process:
        if isinstance(events, list) and events:
            rows = [[timeline_duration(event.get("elapsed_ms")), h(event.get("type") or "")] for event in events[:80]]
            note = '<p class="note">该侧仅保存了事件类型与时刻。</p>'
            return note + table(["事件累计", "事件"], rows, numeric_cols=(0,))
        return '<p class="note">该侧未记录执行过程。</p>'
    summary = process.get("summary") or {}
    if "tool_covered_ms" not in process:
        add_timeline_timing(process)
    review = review_from_process(process, answer_text or "", timings or {})
    completion = summary.get("completion_status") or completion_status
    verdict_status, verdict_label = PROCESS_VERDICTS[review["verdict"]]
    facts = [
        ("回答终态", RESPONSE_STATUSES.get(completion, "未记录")),
        ("首段回答", duration((timings or {}).get("first_answer_ms"))),
        ("完整响应", duration((timings or {}).get("completed_ms"))),
        ("传输总耗时", duration((timings or {}).get("transport_total_ms", summary.get("total_ms")))),
        ("工具调用", f'{review["stats"]["tool_calls"]} 次'),
        ("过程评测", tag(verdict_status, verdict_label)),
    ]
    overview = case_facts(facts)
    entries = process.get("timeline") or [
        {"kind": "step", "t_ms": step.get("t_ms"), "step": step} for step in process.get("steps") or []
    ]
    warnings = ""
    step_count = sum(entry.get("kind") == "step" for entry in entries)
    if process.get("truncated") or "TRACE_TRUNCATED" in (process.get("flags") or []) or review["stats"]["tool_calls"] > step_count:
        warnings = '<p class="notice">执行过程记录不完整，以下仅展示已保存的条目。</p>'
    timeline = '<p class="empty">没有记录到工具调用或推理摘要。</p>'
    if entries:
        limit = 120
        timing_note = "累计时间从本次问数发出起算"
        if process.get("tool_covered_ms") is not None:
            timing_note += f' · 工具区间累计占用 {timeline_duration(process["tool_covered_ms"])}（重叠按一次计）'
        timeline = f'<p class="note">{timing_note}</p><ol class="proc-timeline">'
        timeline += "".join(timeline_entry_html(entry) for entry in entries[:limit]) + "</ol>"
        if len(entries) > limit:
            timeline += f'<p class="note">仅显示前 {limit} 条，共 {len(entries)} 条。</p>'
    findings = []
    for finding in review["findings"]:
        calls = [match.group(0) for ref in finding["evidence"] if (match := re.match(r"第 [0-9]+ 次调用", ref))]
        location = f'（{"、".join(calls)}）' if calls else ""
        findings.append(f'<li>{h(finding["severity_label"])} · {h(finding["title"])}{location}</li>')
    findings_html = '<h4>过程异常</h4><ul class="formula">' + "".join(findings) + "</ul>" if findings else ""
    return overview + warnings + timeline + findings_html + performance_html(process.get("performance"))


def _dual_case_html(case, index, contract, agent_a_name, agent_b_name):
    item, detail, judgment = case
    result = detail.get("result") or item
    dual_artifact = detail.get("dual_evaluation") or {}
    eval_data = dual_artifact.get("evaluation") if isinstance(dual_artifact.get("evaluation"), dict) else (
        dual_artifact if isinstance(dual_artifact, dict) else {}
    )
    review = detail.get("review") or {}
    final = judgment["final_verdict"]
    consistency = judgment.get("consistency") or "UNKNOWN"
    question = result.get("question") or contract.get("question") or item.get("question") or "未记录问题"

    warnings = []
    if judgment.get("manual_verdict") and judgment["manual_verdict"] != judgment["auto_verdict"]:
        auto_label = DUAL_VERDICT_LABELS.get(judgment["auto_verdict"], judgment["auto_verdict"])
        final_label = DUAL_VERDICT_LABELS.get(final, final)
        warnings.append(
            f'<div class="notice">人工调整：{h(auto_label)} → {h(final_label)}。'
            f'以下六维与差异保留自动评估记录。复核备注：{h(review.get("note") or "未记录")}。</div>'
        )
    elif review.get("note"):
        warnings.append(f'<p class="note">复核备注：{h(review["note"])}</p>')
    if not judgment.get("has_evaluation"):
        warnings.append('<div class="notice">尚无自动对比评估结果，可在页面人工判定。</div>')
    if eval_data.get("needs_human_review"):
        warnings.append('<div class="notice">评估模型提示本题需要人工复核。</div>')
    if dual_artifact.get("error"):
        warnings.append(f'<div class="notice">评估异常：{h(dual_artifact["error"])}</div>')

    consistency_label = DUAL_CONSISTENCY_LABELS.get(consistency, consistency)
    summary_line = (
        f'<summary><span class="case-id">{h(item["case_id"])}</span>'
        f'<span class="case-q">{h(question)}</span>'
        f'{dual_tag(final)}'
        f'<span class="case-reason">{h(consistency_label)}</span></summary>'
    )

    status_a = item.get("completion_status") or result.get("completion_status")
    status_b = item.get("agent_b_completion_status") or result.get("agent_b_completion_status")
    lat_a = item.get("agent_latency_ms") if item.get("agent_latency_ms") is not None else result.get("agent_latency_ms")
    lat_b = item.get("agent_b_latency_ms") if item.get("agent_b_latency_ms") is not None else result.get("agent_b_latency_ms")
    confidence = rate(judgment.get("confidence")) if judgment.get("confidence") is not None else "未记录"
    facts_html = case_facts([
        (f"{h(agent_a_name)}（A）状态", f'{h(RESPONSE_STATUSES.get(status_a, status_a or "未记录"))} · {duration(lat_a)}'),
        (f"{h(agent_b_name)}（B）状态", f'{h(RESPONSE_STATUSES.get(status_b, status_b or "未记录"))} · {duration(lat_b)}'),
        ("一致性 / 置信度", f'{dual_tag(consistency)} · 置信度 {confidence}'),
    ])

    summary_text = f'<p class="preserve">{h(judgment.get("summary") or "未记录对比总结")}</p>'
    side_summaries = ""
    a_sum = judgment.get("agent_a_summary") or ""
    b_sum = judgment.get("agent_b_summary") or ""
    if a_sum or b_sum:
        side_summaries = (
            '<div class="dual-summaries">'
            f'<div class="dual-summary-box"><strong>{h(agent_a_name)}（智能体 A）摘要</strong><p class="preserve">{h(a_sum or "—")}</p></div>'
            f'<div class="dual-summary-box"><strong>{h(agent_b_name)}（智能体 B）摘要</strong><p class="preserve">{h(b_sum or "—")}</p></div>'
            '</div>'
        )

    text_a = (detail.get("agent_answer") or {}).get("text") or ""
    text_b = (detail.get("agent_b_answer") or {}).get("text") or ""
    answers_grid = (
        '<h3>双智能体回答对比</h3>'
        '<div class="compare-grid">'
        f'<div class="col"><h4>{h(agent_a_name)}（智能体 A）</h4><div class="pane-body">{answer_html(text_a)}</div></div>'
        f'<div class="col"><h4>{h(agent_b_name)}（智能体 B）</h4><div class="pane-body">{answer_html(text_b)}</div></div>'
        '</div>'
    )

    dims = judgment.get("dimensions") or {}
    dim_rows = []
    for dim_key, dim_label in DUAL_DIMENSIONS.items():
        entry = dims.get(dim_key) or {}
        d_status = entry.get("status") or "UNKNOWN"
        d_winner = entry.get("winner") or "UNKNOWN"
        dim_rows.append([
            h(dim_label),
            tag(d_status),
            dual_tag(d_winner),
            f'<span class="preserve">{h(entry.get("reason") or "未记录说明")}</span>',
        ])
    dims_html = '<h3>六维对比明细</h3>' + table(["维度", "一致状态", "占优方", "说明"], dim_rows)

    diffs = eval_data.get("differences") or []
    if diffs:
        diff_rows = []
        for diff in diffs:
            dtype = diff.get("type") or "OTHER_DIFF"
            sev = diff.get("severity") or "MAJOR"
            diff_rows.append([
                h(DUAL_DIFF_TYPE_LABELS.get(dtype, dtype)),
                dual_tag(sev, DUAL_SEVERITY_LABELS.get(sev, sev)),
                h(diff.get("field") or "—"),
                h(diff.get("agent_a_value")),
                h(diff.get("agent_b_value")),
                f'<span class="preserve">{h(diff.get("explanation") or "—")}</span>',
            ])
        diffs_html = f'<h3>差异明细（{len(diffs)} 条）</h3>' + table(
            ["差异类型", "严重级别", "字段 / 方面", f"{agent_a_name}（A）", f"{agent_b_name}（B）", "说明"],
            diff_rows,
            "diff-table",
        )
    else:
        diffs_html = '<h3>差异明细（0 条）</h3><p class="empty">未记录显著差异。</p>'

    raw_a = ((detail.get("agent_answer") or {}).get("raw") or {}).get("response")
    events_a = raw_a.get("events") if isinstance(raw_a, dict) else None
    raw_b = ((detail.get("agent_b_answer") or {}).get("raw") or {}).get("response")
    events_b = raw_b.get("events") if isinstance(raw_b, dict) else None

    proc_a_body = _dual_process_body(
        detail.get("process") or {},
        text_a,
        result.get("agent_timings") or item.get("agent_timings") or {},
        status_a,
        events_a,
    )
    proc_b_body = _dual_process_body(
        detail.get("process_b") or {},
        text_b,
        result.get("agent_b_timings") or item.get("agent_b_timings") or {},
        status_b,
        events_b,
    )
    processes_html = (
        disclosure(f"智能体 A 执行过程（{agent_a_name}）", proc_a_body)
        + disclosure(f"智能体 B 执行过程（{agent_b_name}）", proc_b_body)
    )

    body_html = "".join(warnings) + facts_html + summary_text + side_summaries + answers_grid + dims_html + diffs_html + processes_html
    return (
        f'<details class="case" id="case-{index}" data-verdict="{h(final)}" data-case-detail>'
        f'{summary_line}<div class="case-body">{body_html}</div></details>'
    )


def _build_dual_report(repo, run_id, run, metrics, contract_map, cases):
    dual = metrics.get("dual") or {}
    agent_a_name = dual.get("agent_a_name") or (run.get("summary") or {}).get("agent_name") or run.get("agent_name") or "智能体 A"
    agent_b_name = dual.get("agent_b_name") or (run.get("summary") or {}).get("secondary_agent_name") or run.get("secondary_agent_name") or "智能体 B"
    total = metrics["total_questions"]
    winner_counts = dual.get("winner_counts") or {}
    a_win = winner_counts.get(DUAL_A_WIN, 0)
    b_win = winner_counts.get(DUAL_B_WIN, 0)
    tie = winner_counts.get(DUAL_TIE_CONSISTENT, 0)
    both_poor = winner_counts.get(DUAL_BOTH_POOR, 0)
    uneval = winner_counts.get(DUAL_UNEVALUABLE, 0)
    c_counts = dual.get("consistency_counts") or {}
    c_consistent = c_counts.get("CONSISTENT", 0)
    c_known = c_consistent + c_counts.get("PARTIALLY_CONSISTENT", 0) + c_counts.get("INCONSISTENT", 0)
    both_completed = dual.get("both_completed", 0)
    a_completed = dual.get("a_completed", 0)
    b_completed = dual.get("b_completed", 0)
    run_status = run.get("status") or (run.get("summary") or {}).get("status") or "UNKNOWN"

    if not cases:
        title = "本批次尚未记录双智能体对比结果"
        conclusion = "当前尚无可展示的对比样本。"
        overview_class = "overview-review"
    elif both_poor > 0:
        title = f"{agent_a_name} vs {agent_b_name}：存在双差或明显分歧题目，请重点核对"
        conclusion = (
            f"已记录 {len(cases)} 题：A 胜 {a_win} 题、B 胜 {b_win} 题、一致平局 {tie} 题、"
            f"双差 {both_poor} 题、无法评估 {uneval} 题；一致率 {rate(dual.get('consistency_rate'))}。"
        )
        overview_class = ""
    elif a_win == 0 and b_win == 0 and tie > 0 and uneval == 0:
        title = f"{agent_a_name} 与 {agent_b_name} 回答高度一致"
        conclusion = f"本次 {tie} 道可评估题目双方核心结论一致，双边完成率 {rate(dual.get('both_completed_rate'))}。"
        overview_class = "overview-pass"
    else:
        lead = (
            f"{agent_a_name} 占优（{a_win} : {b_win}）"
            if a_win > b_win
            else f"{agent_b_name} 占优（{b_win} : {a_win}）"
            if b_win > a_win
            else f"双方胜场持平（{a_win} : {b_win}）"
        )
        title = f"双智能体对比完成：{lead}"
        conclusion = (
            f"已记录 {len(cases)} 题：A 胜 {a_win} 题、B 胜 {b_win} 题、一致平局 {tie} 题、"
            f"双差 {both_poor} 题、无法评估 {uneval} 题；一致率 {rate(dual.get('consistency_rate'))}。"
        )
        overview_class = "overview-pass" if uneval == 0 else "overview-review"

    warnings = ""
    if len(cases) < total or run_status != "COMPLETED":
        warnings += (
            f'<div class="notice">批次状态：{h(RUN_STATUSES.get(run_status, run_status))}。'
            f'计划 {total} 题，已记录 {len(cases)} 题，尚未记录 {max(total - len(cases), 0)} 题；当前结果为阶段性结果。</div>'
        )
    manual_count = sum(bool(j.get("manual_verdict") and j["manual_verdict"] != j["auto_verdict"]) for _, _, j in cases)
    if manual_count:
        warnings += f'<p class="note">{manual_count} 题存在人工改判，汇总按最终结论统计；自动对比维度与差异仍保留。</p>'

    kpi_cards = [
        (
            "双边完成率",
            rate(dual.get("both_completed_rate")),
            f"双边完成 {both_completed} / 计划 {total} 题（A {a_completed} · B {b_completed}）",
            "pass" if (dual.get("both_completed_rate") or 0) >= 1 else "",
        ),
        (
            "一致率",
            rate(dual.get("consistency_rate")),
            f"完全一致 {c_consistent} / 可判定 {c_known} 题",
            "pass" if (dual.get("consistency_rate") or 0) >= 0.8 else "",
        ),
        (
            "胜负分布（A : B）",
            f"{a_win} : {b_win}",
            f"一致平局 {tie} · 双差 {both_poor} · 无法评估 {uneval}",
            "partial",
        ),
        (
            "平均耗时（A vs B）",
            f"{duration(dual.get('avg_latency_a_ms'))} / {duration(dual.get('avg_latency_b_ms'))}",
            f"{h(agent_a_name)} vs {h(agent_b_name)}",
            "",
        ),
    ]
    kpis_html = "".join(
        f'<div class="card{" " + tone if tone else ""}"><div class="num">{display}</div>'
        f'<div class="label">{label}</div><div class="hint">{sub}</div></div>'
        for label, display, sub, tone in kpi_cards
    )

    recorded = len(cases)
    bar_html = ""
    if recorded:
        segs = [
            ("seg-a", a_win, f"{agent_a_name}胜 {a_win}"),
            ("seg-tie", tie, f"一致平局 {tie}"),
            ("seg-b", b_win, f"{agent_b_name}胜 {b_win}"),
            ("seg-poor", both_poor, f"双差 {both_poor}"),
            ("seg-uneval", uneval, f"无法评估 {uneval}"),
        ]
        bar_spans = "".join(
            f'<span class="{css_cls}" style="width:{cnt * 100 / recorded:.2f}%" title="{h(lbl)}"></span>'
            for css_cls, cnt, lbl in segs if cnt > 0
        )
        bar_html = (
            f'<div class="dual-bar" role="img" aria-label="胜负分布条">{bar_spans}</div>'
            '<div class="dual-legend">'
            f'<span><i style="background:#2e90fa"></i>A 胜 {a_win} 题</span>'
            f'<span><i style="background:#12b76a"></i>一致平局 {tie} 题</span>'
            f'<span><i style="background:#7f56d9"></i>B 胜 {b_win} 题</span>'
            f'<span><i style="background:#f04438"></i>双差 {both_poor} 题</span>'
            f'<span><i style="background:#98a2b3"></i>无法评估 {uneval} 题</span>'
            '</div>'
        )

    dim_cards = []
    for key, label in DUAL_DIMENSIONS.items():
        dim = (metrics.get("dimension_metrics") or {}).get(key) or {}
        matched = dim.get("matched", 0)
        partial_cnt = dim.get("partial", 0)
        mismatched = dim.get("mismatched", 0)
        evaluable_dim = dim.get("evaluable", 0)
        dim_a = dim.get("a_win", 0)
        dim_b = dim.get("b_win", 0)
        win_total = dim_a + dim_b
        dim_bar = ""
        if evaluable_dim:
            a_pct = dim_a * 100 / max(evaluable_dim, win_total, 1)
            b_pct = dim_b * 100 / max(evaluable_dim, win_total, 1)
            match_pct = max(0.0, 100.0 - a_pct - b_pct)
            dim_bar = (
                '<div class="dual-dim-bar">'
                + (f'<span class="seg-a" style="width:{a_pct:.1f}%"></span>' if dim_a else "")
                + (f'<span class="seg-match" style="width:{match_pct:.1f}%"></span>' if match_pct > 0 else "")
                + (f'<span class="seg-b" style="width:{b_pct:.1f}%"></span>' if dim_b else "")
                + '</div>'
            )
        dim_cards.append(
            f'<div class="dim {"failed" if mismatched else ""}">'
            f'<div class="heading">{h(label)}</div>'
            f'<h3>{rate(dim.get("rate"))}</h3>'
            f'<p>一致 {matched} · 部分 {partial_cnt} · 不一致 {mismatched}</p>'
            f'<p>占优：A 胜 {dim_a} · B 胜 {dim_b}</p>'
            f'{dim_bar}'
            f'<p class="mini-count">可核验 {evaluable_dim} / 已记录 {len(cases)} 题</p>'
            '</div>'
        )
    dimension_content = (
        '<div class="dimensions">' + "".join(dim_cards) + '</div>'
        '<p class="note">各维度一致率 = 一致题数 / 可核验题数；占优统计基于各维度自动对比的 A/B 胜出计数。</p>'
    )

    sections = [
        _dual_case_html(case, index, contract_map.get(case[0]["case_id"], {}), agent_a_name, agent_b_name)
        for index, case in enumerate(cases)
    ]
    cases_html = "".join(sections) if sections else '<p class="empty">本批次尚无题目结果。</p>'
    options = "".join(
        f'<option value="{key}">{h(DUAL_VERDICT_LABELS[key])}</option>'
        for key in DUAL_VERDICTS
    )
    timestamps = [
        str((detail.get("dual_evaluation") or {}).get("created_at"))
        for _, detail, _ in cases
        if (detail.get("dual_evaluation") or {}).get("created_at")
    ]
    timestamp = max(timestamps, default=run.get("finished_at") or run.get("started_at") or "")
    css = (Path(__file__).parent / "static" / "report.css").read_text(encoding="utf-8") + DUAL_EXTRA_CSS
    method = (
        '<ul class="formula">'
        '<li>双边完成率：智能体 A 与智能体 B 均成功返回有效文本的题数 / 计划题数。</li>'
        '<li>一致率：双方核心数据、口径与结论完全一致（CONSISTENT）的题数 / 可判定一致性题数。</li>'
        '<li>最终结论分为五类：智能体 A 胜（A_WIN）、智能体 B 胜（B_WIN）、一致平局（TIE_CONSISTENT）、双差（BOTH_POOR）与无法评估（UNEVALUABLE）。</li>'
        '<li>支持人工改判最终结论；概览胜负分布与一致率随人工改判实时更新，六维明细与差异明细保留自动对比证据。</li>'
        '<li>双智能体模式不连接业务数据库，也不执行 SQL 基准核验；如需数值真值校验请使用基准核验模式。</li>'
        '</ul>'
    )
    return (
        f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>双智能体对比评测报告 · {h(run_id)}</title><style>{css}</style></head><body>'
        '<div class="toolbar"><span>双智能体对比评测报告 · 可离线阅读</span>'
        '<button type="button" id="expand">展开全部证据</button>'
        '<button type="button" id="collapse">收起证据</button>'
        '<button type="button" id="print">打印 / 另存 PDF</button></div><main class="report">'
        '<header class="cover"><div class="eyebrow">双智能体对比评测 · 离线报告</div>'
        f'<h1>{h(title)}</h1>'
        f'<div class="sub"><span>智能体 A：{h(agent_a_name)}</span><span>智能体 B：{h(agent_b_name)}</span>'
        f'<span>批次：{h(run_id)}</span><span>状态：{h(RUN_STATUSES.get(run_status, run_status))}</span>'
        f'<span>最近评估：{h(local_time(timestamp))}（北京时间）</span></div>'
        '<nav aria-label="报告目录"><a href="#overview">结果概览</a><a href="#dimensions">六维对比统计</a>'
        '<a href="#cases">逐题双栏对比</a><a href="#method">指标口径</a></nav></header>'
        f'<section class="section {overview_class}" id="overview"><div class="section-title"><span class="index">01</span><h2>本次对比概览</h2></div>'
        f'<div class="conclusion"><h3>{h(title)}</h3><p>{h(conclusion)}</p></div>{warnings}'
        f'<div class="kpis">{kpis_html}</div>{bar_html}</section>'
        f'<section class="section" id="dimensions"><div class="section-title"><span class="index">02</span><h2>六维对比统计</h2></div>{dimension_content}</section>'
        '<section class="section" id="cases"><div class="section-title"><span class="index">03</span><h2>逐题双栏对比</h2></div>'
        f'<div class="report-filters"><label for="search">查找题目</label><input id="search" type="search" placeholder="题号、问题或关键词">'
        f'<label for="status">最终结论</label><select id="status"><option value="">全部结论</option>{options}</select>'
        f'<button id="reset" type="button">重置</button><span id="visible-count" class="note" aria-live="polite">显示 {len(cases)} / {len(cases)} 题</span></div>'
        '<p class="note">题目按评测顺序排列；筛选仅影响下方题目详情，概览统计保持整批范围。</p>'
        '<p id="filter-empty" class="empty" hidden>没有符合筛选条件的题目。</p>'
        f'{cases_html}</section>'
        f'<section class="section" id="method"><div class="section-title"><span class="index">04</span><h2>如何理解对比指标</h2></div>{method}</section>'
        f'<footer class="footer">批次 {h(run_id)} · 所有数据来自双智能体对比评测存档与人工复核记录。<br>'
        '本文件可离线转发；正文不包含原始请求 JSON 或会话凭据。'
        '<p class="print-hint">打印时会展开全部证据，打印结束后恢复阅读状态。</p></footer>'
        f'</main><script>{REPORT_SCRIPT}</script></body></html>'
    )


def build_report(repo, run_id, contracts):
    run = repo.get_run(run_id) or {}
    metrics = run_evaluation_metrics(repo, run_id, contracts)
    judgments = metrics["case_judgments"]
    contract_map = {contract.case_id: contract.model_dump(mode="json") for contract in contracts}
    snapshot = Path(repo.runs_dir) / run_id / "contracts_snapshot.json"
    if snapshot.exists():
        contract_map = {item["case_id"]: item for item in json.loads(snapshot.read_text(encoding="utf-8"))}
    cases = [(item, repo.load_case_detail(run_id, item["case_id"]) or {}, judgments[item["case_id"]]) for item in repo.list_cases(run_id)]

    def _case_order(case):
        turn = number(case[0].get("turn_index"))
        if turn is None:
            turn = number((case[1].get("result") or {}).get("turn_index"))
        return turn if turn is not None else float("inf")

    cases.sort(key=_case_order)
    if metrics.get("run_mode") == "dual_agent" or "dual" in metrics:
        return _build_dual_report(repo, run_id, run, metrics, contract_map, cases)
    total = metrics["total_questions"]
    generated = metrics["final"]["generated_questions"]
    report_run = "report" in metrics
    quality = metrics["report" if report_run else "numeric"]
    evaluable = quality["evaluable_questions"]
    qualified = quality["qualified_questions"]
    counts = metrics["final"]["statuses"]
    difference_count = sum(len(((detail.get("llm_evaluation") or {}).get("evaluation") or {}).get("differences") or []) for _, detail, _ in cases)
    run_status = run.get("status") or (run.get("summary") or {}).get("status") or "UNKNOWN"
    run_summary = run.get("summary") or {}
    reference_run = str(run_summary.get("reference_source") or "sql") != "sql"
    reference_meta = ""
    if reference_run:
        status_counts = run_summary.get("reference_status_counts") or {}
        grade_dist = run_summary.get("display_grade_distribution") or {}
        anti = run_summary.get("anti_fabrication") or {}
        status_text = "、".join(
            f"{_reference_status_label(key)} {value}" for key, value in status_counts.items()
        ) or "无"
        anti_score = anti.get("score")
        anti_text = (
            f'已核验 {anti.get("checked", 0)}（通过 {anti.get("passed", 0)}、失败 {anti.get("failed", 0)}、待复核 {anti.get("review", 0)}'
            + (f'，得分 {rate(anti_score)}' if anti_score is not None else "")
            + "）"
            if anti else "无"
        )
        reference_meta = (
            f'<div class="notice">数据接口基准：{h(run_summary.get("reference_source"))} · '
            f'参考集 {h(run_summary.get("reference_set_name") or run_summary.get("reference_set_id") or "未记录")} · '
            f'摘要 {h(str(run_summary.get("reference_set_digest") or "未记录")[:16])} · '
            f'评判 {h(run_summary.get("judge_mode") or "v2")}。</div>'
            f'<p class="note">基准状态：{h(status_text)} · '
            f'展示结论：{h("、".join(f"{DISPLAY_GRADE_LABELS.get(key, key)} {value}" for key, value in grade_dist.items()) or "无")} · '
            f'防编造：{h(anti_text)}</p>'
        )
    if counts["UNQUALIFIED"] or counts["PARTIAL"]:
        title = ("数据接口基准：部分回答尚未通过核验，需核对后再使用" if reference_run
                 else "部分回答尚未通过核验，需核对后再使用")
        conclusion = f'已记录 {len(cases)} 题，其中不合格 {counts["UNQUALIFIED"]} 题、部分作答 {counts["PARTIAL"]} 题。'
        if not report_run:
            conclusion += f'保存 {difference_count} 条差异记录。请优先查看问题题目的明细与基准证据，修正后复测。'
    elif counts["UNEVALUABLE"] or not cases:
        title = ("数据接口基准：评估证据尚不完整，需要补充后复核" if reference_run
                 else "评估证据尚不完整，需要补充后复核")
        conclusion = f'已记录 {len(cases)} 题，其中 {counts["UNEVALUABLE"]} 题无法评估。无法评估不等于回答错误，也不等于通过。'
    else:
        title = ("数据接口基准：已评估回答均通过本次核验" if reference_run
                 else "已评估回答均通过本次核验")
        conclusion = f'本次 {evaluable} 道可评估题目全部合格，结论仅适用于报告所列样本与核验条件。'
    warnings = ""
    if reference_run:
        warnings += reference_meta
    if len(cases) < total or run_status != "COMPLETED":
        warnings += f'<div class="notice">批次状态：{h(RUN_STATUSES.get(run_status, run_status))}。计划 {total} 题，已记录 {len(cases)} 题，尚未记录 {max(total - len(cases), 0)} 题；当前结果为阶段性结果。</div>'
    manual_count = sum(bool(j.get("manual_verdict") and j["manual_verdict"] != j["auto_verdict"]) for _, _, j in cases)
    if manual_count:
        warnings += f'<p class="note">{manual_count} 题存在人工调整，汇总按最终结论统计；自动评估维度与差异仍保留。</p>'
    head = metrics["headline"]
    overview_class = "overview-pass" if evaluable and qualified == evaluable else "overview-review" if not counts["UNQUALIFIED"] and not counts["PARTIAL"] else ""
    def _tone(value):
        parsed = number(value)
        if parsed is None:
            return ""
        return "pass" if parsed >= 1 else "fail" if parsed <= 0 else "warn"

    cards = [
        ("报告合格率" if report_run else "回答合格率", rate(head["accuracy"]), f"合格 {qualified} / 可评估 {evaluable} 题", _tone(head["accuracy"])),
        ("请求完成率" if report_run else "回答完成率", rate(head["pass_rate"]), f"已返回回答 {generated} / 计划 {total} 题", ""),
        ("可评估率", rate(head["assessability"]), f"可评估 {evaluable} / 已记录 {len(cases)} 题", ""),
    ]
    if not report_run:
        cards.append(("已记录差异", f"{difference_count} 条", "保存的自动评估明细，非问题题数", ""))
    kpis = "".join(
        f'<div class="card{" " + tone if tone else ""}"><div class="num">{display}</div><div class="label">{label}</div><div class="hint">{sub}</div></div>'
        for label, display, sub, tone in cards
    )
    dim_cards = []
    for key, label in DIMENSIONS.items():
        dim = metrics["dimension_metrics"][key]
        dim_cards.append(f'<div class="dim {"failed" if dim["mismatched"] else ""}"><div class="heading">{label}</div><h3>{rate(dim["rate"])}</h3><p>一致 {dim["matched"]} · 部分 {dim["partial"]} · 不一致 {dim["mismatched"]}</p><p class="mini-count">可核验 {dim["evaluable"]} / 已记录 {len(cases)} 题</p></div>')
    dimension_title = "报告检查项汇总" if report_run else "七维核验结果"
    dimension_content = (
        table(["检查项", "通过", "未满足", "待核验"],
              [[h(item["label"]), str(item["passed"]), str(item["failed"]), str(item["unknown"])]
               for item in quality["checks"]], numeric_cols=(1, 2, 3))
        if report_run else '<div class="dimensions">' + "".join(dim_cards)
        + '</div><p class="note">各维度一致率 = 一致题数 / 可核验题数；待确认与不适用不进入分母。维度来源于自动评估，不随人工结论调整改变。</p>'
    )
    category_rows = [[h(bucket["label"]), str(bucket["total"]), str(bucket["qualified"]), rate(bucket["pass_rate"])] for bucket in metrics.get("category_pass_rate", {}).values()]
    distribution = table(["业务专题", "已记录题数", "最终合格题数", "合格占比（全部已记录题）"], category_rows, numeric_cols=(1, 2, 3)) if len(category_rows) > 1 else ""
    sections = []
    for index, case in enumerate(cases):
        item, detail, judgment = case
        contract = contract_map.get(item["case_id"], {})
        result = detail.get("result") or item
        process = detail.get("process") or {}
        process_review = None
        if process:
            process_review = review_from_process(
                process,
                (detail.get("agent_answer") or {}).get("text") or "",
                result.get("agent_timings") or {},
            )
        sections.append(case_html(case, index, contract, process, process_review))
    options = "".join(f'<option value="{key}">{label}</option>' for key, label in VERDICTS.items())
    timestamps = [str((detail.get("llm_evaluation") or {}).get("created_at")) for _, detail, _ in cases if (detail.get("llm_evaluation") or {}).get("created_at")]
    timestamp = max(timestamps, default=run.get("finished_at") or run.get("started_at") or "")
    css = (Path(__file__).parent / "static" / "report.css").read_text(encoding="utf-8")
    status_summary = " · ".join(f"{label} {counts[key]} 题" for key, label in VERDICTS.items())
    method = (
        '<ul class="formula"><li>报告合格率为最终合格题数除以可评估题数。</li>'
        '<li>报告按正文、期间、交付与题目要求核验。平台结构化文件记录可证明返回了产物信息，文件可打开性以实际核验为准。</li>'
        '<li>本评测衡量报告交付和内容要求的符合性。指标真值需要独立业务基准。</li></ul>'
        if report_run else '<ul class="formula"><li>数据接口基准使用冻结参考集或审核过的只读 CLI 取数，不连接业务数据库、不执行 SQL 补查。</li>'
        '<li>阶段 A 确定性对齐只把唯一精确匹配/受控别名作为硬结论；模糊匹配进入待复核，不直接判错。</li>'
        '<li>阶段 B 只引用阶段 A 的条目 ID 判断差异必要性；程序按固定顺序合成最终结论与展示等级。</li>'
        '<li>取数失败或智能体未完成记为无法评估；源端阻塞只核验防编造，不据此评价业务能力。</li>'
        '<li>回答合格率仍为合格题数 / 可评估题数；防编造得分单独展示，不替代主指标。</li></ul>'
        if reference_run else '<ul class="formula"><li>回答合格率：最终合格题数 / 可评估题数。不是数值单元格准确率。</li><li>回答完成率：已返回回答题数 / 计划题数。成功返回不代表回答正确。</li><li>可评估率：可评估题数 / 已记录题数；未记录题数单独展示。零分母显示暂无可评估样本。</li><li>最终结论使用持久化模型评估与人工调整；七维诊断和差异使用原自动评估记录。</li><li>标准化差值 = 回答值 − 基准值；差异率 = 差值 / 基准值绝对值。未标准化不计算；零基准不计算差异率。</li><li>模型判断置信度不等于准确率；七维一致率不能取平均替代回答合格率。</li></ul>'
    )
    return f'''<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>智能体评估报告 · {h(run_id)}</title><style>{css}</style></head><body>
<div class="toolbar"><span>智能体评估报告 · 可离线阅读</span><button type="button" id="expand">展开全部证据</button><button type="button" id="collapse">收起证据</button><button type="button" id="print">打印 / 另存 PDF</button></div><main class="report">
<header class="cover"><div class="eyebrow">{"智能体输出报告 · 评估结果报告" if report_run else "数据接口 CLI 基准 · 评估结果报告" if reference_run else "漏损问数核验 · 评估结果报告"}</div><h1>{h(title)}</h1><div class="sub"><span>智能体：{h(run.get("agent_name") or "本次问数评估")}</span><span>批次：{h(run_id)}</span>{f'<span>基准：{h(run_summary.get("reference_source"))} · {h(run_summary.get("reference_set_name") or run_summary.get("reference_set_id") or "未记录")}</span>' if reference_run else ''}<span>状态：{h(RUN_STATUSES.get(run_status, run_status))}</span><span>最近评估：{h(local_time(timestamp))}（北京时间）</span></div><nav aria-label="报告目录"><a href="#overview">结果概览</a><a href="#dimensions">{h(dimension_title)}</a><a href="#cases">题目详情</a><a href="#method">指标口径</a></nav></header>
<section class="section {overview_class}" id="overview"><div class="section-title"><span class="index">01</span><h2>本次结果概览</h2></div><div class="conclusion"><h3>{h(title)}</h3><p>{h(conclusion)}</p></div>{warnings}<div class="kpis">{kpis}</div><p class="note">{status_summary}。结论仅适用于本次样本，不据此推断产品整体质量。</p>{distribution}</section>
<section class="section" id="dimensions"><div class="section-title"><span class="index">02</span><h2>{h(dimension_title)}</h2></div>{dimension_content}</section>
<section class="section" id="cases"><div class="section-title"><span class="index">03</span><h2>题目详情与核验证据</h2></div><div class="report-filters"><label for="search">查找题目</label><input id="search" type="search" placeholder="题号、问题或关键词"><label for="status">结论</label><select id="status"><option value="">全部结论</option>{options}</select><button id="reset" type="button">重置</button><span id="visible-count" class="note" aria-live="polite">显示 {len(cases)} / {len(cases)} 题</span></div><p class="note">题目按评测顺序排列；筛选仅影响下方题目详情，概览统计保持整批范围。</p><p id="filter-empty" class="empty" hidden>没有符合筛选条件的题目。</p>{"".join(sections) if sections else '<p class="empty">本批次尚无题目结果。</p>'}</section>
<section class="section" id="method"><div class="section-title"><span class="index">04</span><h2>如何理解报告指标</h2></div>{method}</section><footer class="footer">批次 {h(run_id)} · {"证据来自保存的报告评测、智能体回复与人工复核。" if report_run else "证据来自批次保存的接口基准、回答、评估与人工复核记录。" if reference_run else "所有数据来自导出时保存的评估、回答、原评分基准和人工复核记录。后续 SQL 补查单独展示，不改变历史评分。"}<br>本文件可离线转发；正文不包含原始请求 JSON 或会话凭据。<p class="print-hint">打印时会展开全部证据，打印结束后恢复阅读状态。</p></footer></main><script>{REPORT_SCRIPT}</script></body></html>'''
