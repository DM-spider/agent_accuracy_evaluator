# -*- coding: utf-8 -*-
"""阶段 A：确定性预提取与结构对齐。

设计原则（见 Codex 评审）：
- 只做可复核的结构/数值对齐，不做业务语义放行；
- 精确唯一匹配或受控别名才硬判；编辑距离、去括号、近似正文只生成候选；
- 重复键异值、正文与表格冲突保留双方证据并标 ambiguous；
- 每项有唯一 ID、原文片段与偏移，阶段 B 只能引用这些 ID；
- 所有数值用 Decimal，ROUND_HALF_UP，空值不转零。
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from evaluator.aliases import canonical_metric, dimension_aliases, metric_aliases, organization_aliases
from evaluator.answer_extract import extract_blocks
from evaluator.models import CaseContract, MeasureSpec
from evaluator.reference_models import (
    AlignmentItem,
    AlignmentSignals,
    AlignmentSummary,
    CaliberState,
    ReferenceBundle,
    ReferenceStatus,
    ReferenceTable,
)

MAX_ITEMS = 600
NUMBER_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?(?:[eE][-+]?\d+)?")
UNIT_TAIL_RE = re.compile(
    r"\s*(%|％|‰|pp|个百分点|万|亿|立方米|立方|m³|m3|单|条|个|户|起|次|项|人|小时|分钟|天|元|万元)?",
    re.I,
)
DATE_LIKE_RE = re.compile(
    r"20\d{2}[-/年]?\d{1,2}[-/月]?\d{0,2}日?|20\d{6}|\d{1,2}[-/]\d{1,2}|\d{1,2}月"
)
EMPTY_TOKENS = {"", "--", "—", "–", "暂无", "无", "n/a", "na", "null", "none", "-", "nan", "未提供", "未知"}
IGNORED_CONSTANT_COLUMNS = {"指标", "名称", "单位", "说明", "备注", "口径说明"}
IGNORED_METRIC_COLUMNS = {"排名", "序号", "编号"}
ORG_KEY_HINTS = ("组织", "单位", "公司", "水司", "运营中心", "部门", "区域", "分公司")
PERIOD_KEY_HINTS = ("统计期", "期间", "月份", "年月", "日期", "区间", "时间", "period", "month", "期数", "结束日", "起始日")
TOTAL_TOKENS = ("合计", "总计", "总数", "小计", "全部合计")
MISSING_PHRASES = (
    "查不到", "查询不到", "无数据", "没有数据", "接口无数据", "暂无数据", "未能获取",
    "无法查询", "数据缺失", "未返回", "取不到", "没有返回",
)
REFUSAL_PHRASES = (
    "不可用", "无法获取", "无法查询", "未提供", "缺少字段", "无该接口", "不能判定",
    "无法判定", "没有数据", "不支持", "取不到", "数据缺失", "无法计算", "不能给出",
    "无法给出", "暂无法", "不具备", "没有该接口", "无法确认", "不能确认",
)
CONFLICT_PHRASES = ("不一致", "冲突", "有差异", "口径不同", "两个口径", "两种口径", "并列", "分别", "相差")
FULL_COVERAGE_RE = re.compile(
    r"全覆盖|完整覆盖|全部\s*(?:13|十二|12)\s*家.{0,6}(?:返回|覆盖|齐全|均已)|"
    r"(?:13|十二|12)\s*家\s*(?:全部|全|均|都).{0,4}(?:返回|覆盖|齐全|已)",
    re.I,
)
ZERO_RE = re.compile(
    r"(?<![\d.])0\s*(?:单|个|条|起|次|户|项|新增)|无新增|未发生|为零|零起|零单|没有新增|空结果|结果为空",
    re.I,
)


def _clean(value: Any) -> str:
    return str(value if value is not None else "").replace("**", "").replace("`", "").strip()


def _parse_decimal(raw: Any) -> Optional[Decimal]:
    text = _clean(raw)
    if not text or text.lower() in EMPTY_TOKENS:
        return None
    match = NUMBER_RE.search(text)
    if not match:
        return None
    try:
        return Decimal(match.group(0).replace(",", ""))
    except InvalidOperation:
        return None


def _decimal_str(value: Optional[Decimal]) -> str:
    if value is None:
        return ""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _natural(text: Any) -> str:
    value = unicodedata.normalize("NFKC", _clean(text)).lower()
    value = re.sub(r"\s+", "", value)
    value = value.replace("（", "(").replace("）", ")")
    return value


def _compact(text: Any) -> str:
    value = _natural(text)
    return re.sub(r"[，,。.;；:：、|/\\\-—_()\[\]（）【】<>《》\"'“”‘’]", "", value)


def _decimals(text: Any) -> int:
    match = re.search(r"\d[\d,]*(?:\.(\d+))?", _clean(text))
    return len(match.group(1) or "") if match else 0


def _quantize(value: Decimal, places: int) -> Decimal:
    quant = Decimal(1).scaleb(-max(0, places))
    return value.quantize(quant, rounding=ROUND_HALF_UP)


def _org_canonical(value: Any) -> Optional[str]:
    raw = _natural(value)
    if not raw:
        return None
    aliases = organization_aliases()
    if raw in aliases:
        return aliases[raw]
    stripped = re.sub(r"[（(][^）)]*[）)]$", "", raw).strip()
    if stripped in aliases:
        return aliases[stripped]
    base = re.sub(r"(有限公司|股份有限公司|分公司|水务公司|供水公司|水司|水务集团|集团|公司|运营中心|中心)$", "", stripped)
    if base and base in aliases:
        return aliases[base]
    # 受控前缀别名的唯一命中：如「龙华运营中心」→ 龙华 → 龙华水务集团。
    # 只允许已知组织后缀残差，避免把「罗湖分公」之类的近似写法硬判为别名。
    allowed_remainders = {
        "", "运营中心", "分公司", "水司", "公司", "水务公司", "供水公司",
        "水务集团", "集团", "供水", "片区", "区域", "中心", "分部", "营业厅",
    }
    hits = set()
    for key, canon in aliases.items():
        if len(key) < 2:
            continue
        position = raw.find(key)
        if position < 0:
            continue
        remainder = raw[position + len(key):]
        if position == 0 and remainder in allowed_remainders:
            hits.add(canon)
    if len(hits) == 1:
        return next(iter(hits))
    return None


def _period_tokens(value: Any) -> List[str]:
    text = _natural(value)
    tokens: set = set()
    for match in re.finditer(r"20\d{2}[-/年]?\d{1,2}[-/月]?\d{0,2}日?", text):
        token = re.sub(r"[-/年月日]", "", match.group(0))
        if token:
            tokens.add(token)
            if len(token) >= 6:
                tokens.add(token[:6])
                tokens.add(token[4:6] + token[6:])
                month = token[4:6]
                if month.isdigit() and 1 <= int(month) <= 12:
                    tokens.add(month)
                    tokens.add(f"{int(month)}月")
                if len(token) >= 8:
                    tokens.add(token[4:8])
                    tokens.add(token[4:6] + "-" + token[6:8])
    for match in re.finditer(r"\d{1,2}[-/]\d{1,2}", text):
        token = match.group(0).replace("/", "-")
        tokens.add(token)
        tokens.add(token.replace("-", ""))
    for match in re.finditer(r"(?<!\d)(\d{1,2})月", text):
        month = int(match.group(1))
        tokens.add(f"{month:02d}")
        tokens.add(f"{month}月")
    return sorted(tokens)


def _period_equal(left: Any, right: Any) -> bool:
    ltok, rtok = _period_tokens(left), _period_tokens(right)
    if not ltok or not rtok:
        return False
    # 两端均明确年份或日期时，不能仅因月份相同而匹配。
    for size in (8, 6):
        a = {t for t in ltok if t.isdigit() and len(t) == size}
        b = {t for t in rtok if t.isdigit() and len(t) == size}
        if a and b:
            return bool(a & b)
    return bool(set(ltok) & set(rtok))


def _edit_distance_le_one(left: str, right: str) -> bool:
    if left == right:
        return True
    if abs(len(left) - len(right)) > 1 or min(len(left), len(right)) < 2:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) <= 1
    long, short = (left, right) if len(left) > len(right) else (right, left)
    for index in range(len(long)):
        if long[:index] + long[index + 1:] == short:
            return True
    return False


def _is_org_key(key_name: str, value: Any) -> bool:
    name = _compact(key_name)
    return any(hint in name for hint in ORG_KEY_HINTS) or bool(re.search(r"(公司|水司|集团|运营中心|分公司)$", _clean(value)))


def _is_period_key(key_name: str, value: Any) -> bool:
    name = _compact(key_name)
    return any(_compact(hint) in name for hint in PERIOD_KEY_HINTS) or bool(DATE_LIKE_RE.search(_natural(value) or ""))


def _key_match(ref_value: Any, agent_value: Any, key_name: str) -> Optional[str]:
    if ref_value is None or agent_value is None:
        return None
    left, right = _natural(ref_value), _natural(agent_value)
    if not left or not right:
        return None
    if left == right:
        return "exact"
    if _is_org_key(key_name, ref_value):
        lcanon, rcanon = _org_canonical(ref_value), _org_canonical(agent_value)
        if lcanon and rcanon and lcanon == rcanon:
            return "alias"
    if _is_period_key(key_name, ref_value):
        if _period_equal(ref_value, agent_value):
            return "alias"
    if _key_tokens(ref_value) == _key_tokens(agent_value) and _key_tokens(ref_value):
        return "alias"
    if _is_org_key(key_name, ref_value):
        lcanon, rcanon = _org_canonical(ref_value), _org_canonical(agent_value)
        if (lcanon and rcanon and _edit_distance_le_one(lcanon, rcanon)) or _edit_distance_le_one(_compact(ref_value), _compact(agent_value)):
            return "fuzzy"
    if re.sub(r"[（(][^）)]*[）)]$", "", left).strip() == re.sub(r"[（(][^）)]*[）)]$", "", right).strip():
        return "fuzzy"
    if _edit_distance_le_one(_compact(ref_value), _compact(agent_value)):
        return "fuzzy"
    return None


def _key_tokens(value: Any) -> List[str]:
    text = _natural(value)
    tokens = re.findall(r"\d{4,8}|\d{1,2}月|[a-z0-9]+", text)
    return sorted(set(tokens))


def _header_matches(header: str, key_name: str) -> bool:
    left, right = _natural(header), _natural(key_name)
    if left == right:
        return True
    if _compact(header) == _compact(key_name):
        return True
    aliases = dimension_aliases(key_name) + [key_name]
    if any(_natural(item) == left or _compact(item) == _compact(header) for item in aliases):
        return True
    if _is_period_key(key_name, key_name):
        period_aliases = ["统计期", "期间", "月份", "年月", "业务月", "月份(期数)", "period", "month", "日期", "时间"]
        if any(_natural(item) == left or _compact(item) == _compact(header) for item in period_aliases):
            return True
    return False


def _metric_canonical(label: str, measures: Dict[str, MeasureSpec]) -> Optional[str]:
    canon = canonical_metric(label, measures)
    if canon:
        return canon
    mapped = metric_aliases().get(_natural(label))
    if mapped:
        return mapped
    return None


def _metric_matches(ref_field: str, agent_header: str, measures: Dict[str, MeasureSpec]) -> bool:
    if _natural(ref_field) == _natural(agent_header) or _compact(ref_field) == _compact(agent_header):
        return True
    rc, ac = _metric_canonical(ref_field, measures), _metric_canonical(agent_header, measures)
    if rc and ac and rc == ac:
        return True
    aliases = metric_aliases()
    # 受控别名：同一 canonical 的两个别名
    rc = rc or aliases.get(_compact(ref_field))
    ac = ac or aliases.get(_compact(agent_header))
    return bool(rc and ac and rc == ac)


def _value_key(row: Dict[str, Any], columns: Sequence[str]) -> Tuple[str, ...]:
    return tuple(_clean(row.get(column)) for column in columns)


class _AlignContext:
    def __init__(self, bundle: ReferenceBundle, contract: CaseContract, text: str):
        self.bundle = bundle
        self.contract = contract
        self.text = text
        self.lines = text.splitlines(keepends=True)
        self.line_offsets = []
        offset = 0
        for line in self.lines:
            self.line_offsets.append(offset)
            offset += len(line)
        self.counter = 0
        self.items: List[AlignmentItem] = []
        self.ambiguous: List[AlignmentItem] = []
        self.prose_text, self.prose_map = _prose_text(text)
        self.prose_anchors = _prose_anchors(self.prose_text)
        self.all_anchors = _prose_anchors(text)

    def new_id(self) -> str:
        self.counter += 1
        return f"AL-{self.counter:04d}"

    def add(self, **kwargs) -> AlignmentItem:
        kwargs.setdefault("item_id", self.new_id())
        item = AlignmentItem(**kwargs)
        self.items.append(item)
        if item.status == "AMBIGUOUS":
            self.ambiguous.append(item)
        return item

    def span(self, *candidates: Any, around: Optional[int] = None) -> Tuple[str, Optional[int], Optional[int]]:
        for candidate in candidates:
            raw = _clean(candidate)
            if not raw:
                continue
            index = self.text.find(raw)
            if index >= 0:
                return raw[:200], index, index + len(raw)
        return "", None, None

    def table_span(self, block, row, column, raw):
        """定位到原表格单元格，避免重复数字命中正文或另一行。"""
        if not block or block.get("source") not in {"markdown", "pipe"} or not block.get("line"):
            return self.span(raw)
        line = block["line"] - 1
        if row is not None:
            line += 1
            if line < len(self.lines) and re.fullmatch(r"[|:\s-]+", self.lines[line]):
                line += 1
            line += row
        if line >= len(self.lines):
            return "", None, None
        source = self.lines[line]
        cells = source.split("|")
        index = column + int(source.lstrip().startswith("|"))
        if index >= len(cells) or raw not in cells[index]:
            return "", None, None
        start = self.line_offsets[line] + sum(len(c) + 1 for c in cells[:index]) + cells[index].index(raw)
        return raw[:200], start, start + len(raw)

    def prose_span(self, start: int, end: int) -> str:
        return self.text[start:end][:300]


def _prose_text(text: str) -> Tuple[str, List[Tuple[int, int]]]:
    """去掉表格行/HTML 表，只留正文；返回与原文等长的掩码文本和映射。"""
    chars = list(text)
    lines = text.splitlines(keepends=True)
    offset = 0
    for line in lines:
        stripped = line.strip()
        is_table = stripped.startswith("|") or stripped.count("|") >= 2
        if is_table:
            for index in range(offset, min(len(chars), offset + len(line))):
                if chars[index] not in "\r\n":
                    chars[index] = " "
        offset += len(line)
    masked = "".join(chars)
    masked = re.sub(r"<table\b.*?</table>", lambda m: " " * len(m.group(0)), masked, flags=re.I | re.S)
    return masked, []


def _prose_anchors(prose: str) -> List[Dict[str, Any]]:
    anchors: List[Dict[str, Any]] = []
    for match in NUMBER_RE.finditer(prose or ""):
        raw = match.group(0)
        start, end = match.span()
        before = prose[max(0, start - 2):start]
        after = prose[end:end + 12]
        if re.fullmatch(r"20\d{2}", raw) and re.match(r"\s*[-/年]", after):
            continue
        if re.fullmatch(r"\d{8}", raw) and not re.search(r"[%％‰]|单|条|m³|立方米", after):
            continue
        # 日期/期间里的数字不是指标值，也不能被「行键邻近」误选。
        if re.search(r"[-—–/]$", before) or re.match(r"\s*[-—–/]\d", after):
            continue
        if raw.startswith("-") and re.search(r"\d$", before):
            continue
        if re.search(r"\d月\s*$", before) and len(raw) <= 2:
            continue
        if re.match(r"\s*月\s*\d", after):
            continue
        if re.match(r"\s*年\s*\d", after):
            continue
        if re.match(r"\s*月", after) and len(raw) <= 2:
            continue
        unit_match = UNIT_TAIL_RE.match(after)
        unit = (unit_match.group(1) or "") if unit_match else ""
        anchors.append({
            "raw": raw + unit, "number": raw, "unit": unit, "start": start, "end": end,
            "value": _parse_decimal(raw), "sentence": prose[max(0, start - 60):end + 60],
        })
    return anchors


def _metric_labels(ref_field: str, table: ReferenceTable, measures: Dict[str, MeasureSpec]) -> List[str]:
    labels: List[str] = []
    measure = measures.get(ref_field)
    if measure:
        labels += [ref_field, measure.label] + list(measure.aliases or [])
    labels.append(ref_field)
    # 明细/单值表常在「指标」列写完整指标名
    for row in table.rows:
        for column in ("指标", "指标名称", "名称"):
            value = _clean(row.get(column))
            if value and column not in table.row_key:
                labels.append(value)
    out: List[str] = []
    for label in labels:
        label = _clean(label)
        if len(label) < 2:
            continue
        for variant in (label, re.sub(r"[（(][^）)]*[）)]$", "", label)):
            if len(variant) >= 2 and variant not in out:
                out.append(variant)
    # 长的先匹配，避免「漏损率」抢先
    return sorted(out, key=len, reverse=True)


def _find_label_positions(prose: str, label: str) -> List[int]:
    if not prose or not label:
        return []
    positions = [m.start() for m in re.finditer(re.escape(label), prose)]
    return positions


def _key_mentions(prose: str, value: Any, key_name: str) -> List[Tuple[int, int]]:
    raw = _clean(value)
    if not raw:
        return []
    candidates = [raw]
    if _is_org_key(key_name, value):
        canon = _org_canonical(value)
        if canon:
            candidates.append(canon)
            candidates += [alias for alias, target in organization_aliases().items() if target == canon]
    spans: List[Tuple[int, int]] = []
    for candidate in dict.fromkeys(candidates):
        if len(candidate) < 2:
            continue
        spans += [match.span() for match in re.finditer(re.escape(candidate), prose)]
    if _is_period_key(key_name, value):
        for token in _period_tokens(value):
            if len(token) >= 2 and not (len(token) == 2 and token.isdigit()):
                pattern = r"(?<!\d)" + re.escape(token)
                if token.isdigit():
                    pattern += r"(?!\d)"
                spans += [match.span() for match in re.finditer(pattern, prose)]
    unique = {(start, end) for start, end in spans if end > start}
    return sorted(unique)


def _find_key_positions(prose: str, value: Any, key_name: str) -> List[int]:
    return [start for start, _end in _key_mentions(prose, value, key_name)]


def _nearest_distance(position: int, mentions: Sequence[int]) -> Optional[int]:
    if not mentions:
        return None
    return min(abs(position - item) for item in mentions)


def _choose_anchor(
    prose: str,
    anchors: Sequence[Dict[str, Any]],
    label_pos: int,
    key_positions: Sequence[int],
    require_key: bool = False,
) -> Optional[Dict[str, Any]]:
    candidates = [
        anchor for anchor in anchors
        if 0 <= anchor["start"] - label_pos <= 60 or 0 <= label_pos - anchor["start"] <= 60
    ]
    if not candidates:
        return None
    if require_key and not key_positions:
        return None
    if key_positions:
        candidates = [
            anchor for anchor in candidates
            if (_nearest_distance(anchor["start"], key_positions) or 10 ** 9) <= 120
        ]
    if not candidates:
        return None
    candidates.sort(key=lambda anchor: abs(anchor["start"] - label_pos))
    return candidates[0]


def _agent_unit(raw: str) -> Tuple[str, Optional[Decimal], bool]:
    """返回 (单位, 换算到基准单位的倍率, 是否有显式单位)。"""
    text = _clean(raw)
    tail = text
    if "亿" in tail:
        return "亿", Decimal("100000000"), True
    if "万" in tail:
        return "万", Decimal("10000"), True
    if "‰" in tail:
        return "‰", Decimal("0.1"), True
    if re.search(r"百分点|pp", tail, re.I):
        return "pp", Decimal("1"), True
    if re.search(r"[%％]", tail):
        return "%", Decimal("1"), True
    if re.search(r"立方米|立方|m³|m3", tail, re.I):
        return "m³", Decimal("1"), True
    for unit in ("单", "条", "个", "户", "起", "次", "项", "小时", "分钟", "天"):
        if unit in tail:
            return unit, Decimal("1"), True
    return "", Decimal("1"), False


def _select_agent_number(raw: str, ref_unit: str, scale: str) -> Tuple[Optional[Decimal], str, bool, bool]:
    """返回 (数值, 单位, 精确数量, 是否多个候选)。只做一次单位换算，禁止重复乘百。"""
    text = _clean(raw)
    if not text or text.lower() in EMPTY_TOKENS:
        return None, "", True, False
    matches = list(NUMBER_RE.finditer(text))
    if not matches:
        return None, "", True, False
    scored = []
    for match in matches:
        number = match.group(0)
        after = text[match.end():match.end() + 10]
        unit = ""
        if re.match(r"\s*[%％]", after):
            unit = "%"
        elif "‰" in after[:2]:
            unit = "‰"
        elif re.match(r"\s*(?:pp|个百分点)", after, re.I):
            unit = "pp"
        elif re.match(r"\s*(?:万|亿)", after):
            unit = after.strip()[:1]
        elif re.search(r"立方米|m³|m3", after, re.I):
            unit = "m³"
        scored.append((number, unit, match.start()))
    preferred = [item for item in scored if item[1]]
    if preferred:
        if ref_unit == "%" and any(item[1] == "%" for item in preferred):
            chosen = next(item for item in preferred if item[1] == "%")
        elif ref_unit == "pp" and any(item[1] == "pp" for item in preferred):
            chosen = next(item for item in preferred if item[1] == "pp")
        else:
            chosen = preferred[0]
    else:
        if scale == "count" and len(scored) > 1 and re.search(r"[÷/]", text):
            return None, "", False, True
        chosen = scored[-1]
    number, unit, _ = chosen
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        return None, unit, False, False
    if unit:
        unit_info, factor, explicit = _agent_unit(unit)
        if unit_info:
            value *= factor
            unit = unit_info
    else:
        unit_info, factor, explicit = _agent_unit(text)
        if explicit:
            value *= factor
            unit = unit_info
    return value, unit, not re.search(r"[.,]", number), len(scored) > 1


def _ref_display(value: Any, scale: str, unit: str) -> Tuple[Optional[Decimal], str, int]:
    """基准值 → 对外展示单位；ratio01 只在这里 ×100。"""
    base = _parse_decimal(value)
    if base is None:
        return None, unit, 0
    if scale == "ratio01":
        base = base * Decimal(100)
        unit = "%" if unit in {"", "%"} else unit
    elif scale == "percent":
        unit = unit or "%"
    elif scale == "count":
        unit = unit or "count"
    text = _decimal_str(base)
    places = len(text.split(".")[1]) if "." in text else 0
    return base, unit, places


def _unit_conflict(ref_unit: str, agent_unit: str) -> Optional[str]:
    if ref_unit == "%" and agent_unit == "pp":
        return "百分点(pp)与百分比(%)混用"
    if ref_unit == "pp" and agent_unit == "%":
        return "百分比(%)与百分点(pp)混用"
    if ref_unit in {"m³", "m3"} and agent_unit and agent_unit not in {"m³", "m3", "万", "亿", ""}:
        return f"体积单位不匹配：{agent_unit}"
    if ref_unit in {"单", "条", "个", "户", "起", "次", "项", "count"} and agent_unit in {"%", "pp", "‰"}:
        return f"计数单位与{agent_unit}混用"
    return None


def _compare_numeric(
    ref_value: Any,
    agent_raw: str,
    *,
    scale: str,
    unit: str,
    tolerance: float,
    label: str,
) -> Dict[str, Any]:
    ref_display, ref_unit, ref_places = _ref_display(ref_value, scale, unit)
    agent_value, agent_unit, agent_integer, multiple = _select_agent_number(agent_raw, ref_unit, scale)
    if ref_display is None:
        return {"status": "SKIP", "reason": "基准值为空"}
    if agent_value is None:
        if multiple:
            return {"status": "AMBIGUOUS", "reason": "数值候选不唯一"}
        return {"status": "MISSING", "reason": "未提取到数值"}
    # ratio01 契约只允许在这一层换算一次；已带 % 的答案不再乘百。
    if scale == "ratio01" and not agent_unit and abs(agent_value) <= 1:
        agent_value *= Decimal(100)
        agent_unit = "%"
    conflict = _unit_conflict(ref_unit, agent_unit)
    if conflict:
        return {
            "status": "DEVIATED", "ref": ref_display, "agent": agent_value,
            "delta": agent_value - ref_display, "reason": conflict,
            "tolerance_note": "单位/口径不兼容",
        }
    if multiple:
        return {
            "status": "AMBIGUOUS", "ref": ref_display, "agent": agent_value,
            "delta": agent_value - ref_display, "reason": "同一片段含多个数值，未硬判",
            "tolerance_note": "数值候选不唯一",
        }
    delta = agent_value - ref_display
    if scale == "count":
        if agent_value != agent_value.to_integral_value():
            return {
                "status": "DEVIATED", "ref": ref_display, "agent": agent_value,
                "delta": delta, "reason": "计数必须为整数",
                "tolerance_note": "按精确匹配",
            }
        if not agent_integer:
            pass
        ok = agent_value == ref_display
        return {
            "status": "HIT" if ok else "DEVIATED",
            "ref": ref_display, "agent": agent_value, "delta": delta,
            "reason": "" if ok else "计数不一致",
            "tolerance_note": "按精确匹配",
        }
    # 文本数字精度：答案精度低于基准展示精度时，必须与基准按答案精度四舍五入一致，
    # 且不允许通过粗粒度取整（如 4.41% 写成 4%）掩盖明显偏差。
    agent_places = _decimals(agent_raw.split("%")[0])
    eps = Decimal(str(tolerance or 0))
    conversion = Decimal(1)
    if agent_unit == "万":
        conversion = Decimal(10000)
    elif agent_unit == "亿":
        conversion = Decimal(100000000)
    if conversion == 1 and agent_places < ref_places:
        rounded = _quantize(ref_display, agent_places)
        if agent_value != rounded:
            return {
                "status": "DEVIATED", "ref": ref_display, "agent": agent_value,
                "delta": delta, "reason": f"精度不足：基准按 {agent_places} 位应为 {_decimal_str(rounded)}",
                "tolerance_note": "拒绝用降精度掩盖偏差",
            }
        # 仅当按至少 2 位常规精度四舍五入（如 40.625%→40.63%、4.975%→4.98%、0.565pp→0.57pp）或误差在容差内才直接命中
        if agent_places >= 2 or abs(delta) <= eps + Decimal("1e-9"):
            return {
                "status": "HIT", "ref": ref_display, "agent": agent_value, "delta": delta,
                "reason": "", "tolerance_note": "按答案精度四舍五入一致",
            }
        return {
            "status": "DEVIATED", "ref": ref_display, "agent": agent_value,
            "delta": delta, "reason": f"精度过低：基准为 {_decimal_str(ref_display)}，答案仅保留 {agent_places} 位",
            "tolerance_note": "拒绝用降精度掩盖偏差",
        }
    granularity = Decimal(1).scaleb(-agent_places) * conversion if agent_places >= 0 else Decimal(0)
    if granularity > 0:
        eps = max(eps, granularity / Decimal(2))
    ok = abs(delta) <= eps + Decimal("1e-9")
    reason = ""
    note = f"±{_decimal_str(eps)}"
    if not ok and ref_display != 0 and agent_value != 0:
        ratio = (agent_value / ref_display) if ref_display else Decimal(0)
        if Decimal("0.99") <= abs(ratio) <= Decimal("1.01") and abs(ratio - 100) < Decimal("1"):
            pass
        if Decimal("99") <= abs(ratio) <= Decimal("101"):
            reason = "疑似重复乘百"
            note += "；检测到 100 倍量级差"
    if not ok and agent_value == 0:
        reason = reason or "答案给 0 而基准非零（空值/零值混淆）"
    return {
        "status": "HIT" if ok else "DEVIATED",
        "ref": ref_display, "agent": agent_value, "delta": delta,
        "reason": reason or ("" if ok else "数值超容差"),
        "tolerance_note": note,
    }


def _compare_text(ref_value: Any, agent_value: Any) -> str:
    left, right = _natural(ref_value), _natural(agent_value)
    if left == right:
        return "HIT"
    if _is_period_key("统计期", ref_value) and _period_equal(ref_value, agent_value):
        return "HIT"
    if _key_tokens(ref_value) and _key_tokens(ref_value) == _key_tokens(agent_value):
        return "HIT"
    return "DEVIATED"


def _metric_columns(table: ReferenceTable) -> List[str]:
    key_set = set(table.row_key)
    out: List[str] = []
    for column in table.columns:
        if column in key_set:
            continue
        if column in IGNORED_METRIC_COLUMNS:
            continue
        values = [_clean(row.get(column)) for row in table.rows if _clean(row.get(column))]
        if not values:
            continue
        if column in IGNORED_CONSTANT_COLUMNS and len(set(values)) == 1:
            continue
        out.append(column)
    return out


def _map_key_columns(table: ReferenceTable, header: Sequence[str]) -> Dict[str, int]:
    mapping: Dict[str, int] = {}
    used: set = set()
    for key in table.row_key:
        found = None
        for index, column in enumerate(header):
            if index in used:
                continue
            if _header_matches(column, key):
                found = index
                break
        if found is not None:
            mapping[key] = found
            used.add(found)
    if table.row_key and len(mapping) != len(table.row_key):
        # 单键表：受控回退到首列（避免把没有表头的纯数值表当键）
        if len(table.row_key) == 1:
            for index, column in enumerate(header):
                if index in used:
                    continue
                if column and not re.fullmatch(r"[-+]?\d+(?:\.\d+)?", _natural(column)):
                    mapping.setdefault(table.row_key[0], index)
                    break
    return mapping


def _map_metric_columns(
    table: ReferenceTable,
    header: Sequence[str],
    key_indices: set,
    measures: Dict[str, MeasureSpec],
) -> Dict[str, int]:
    mapping: Dict[str, int] = {}
    used = set(key_indices)
    fields = _metric_columns(table)
    for field in fields:
        found = None
        for index, column in enumerate(header):
            if index in used:
                continue
            if _metric_matches(field, column, measures):
                found = index
                break
        if found is not None:
            mapping[field] = found
            used.add(found)
    # 「数值/值/数量」类字段：唯一剩余数值列可直接映射
    remaining = [index for index in range(len(header)) if index not in used and _clean(header[index])]
    unmatched = [field for field in fields if field not in mapping]
    generic = {"数值", "值", "数量", "指标值", "结果"}
    for field in list(unmatched):
        if field not in generic:
            continue
        candidates = list(remaining)
        if len(candidates) == 1:
            mapping[field] = candidates[0]
            used.add(candidates[0])
            remaining.remove(candidates[0])
    if len(unmatched) == 1 and len(remaining) == 1 and not mapping:
        mapping[unmatched[0]] = remaining[0]
    return mapping


def _block_score(block: Dict[str, Any], table: ReferenceTable, measures: Dict[str, MeasureSpec]) -> float:
    header = list(block.get("header") or [])
    if not header:
        return 0.0
    key_map = _map_key_columns(table, header)
    metric_map = _map_metric_columns(table, header, set(key_map.values()), measures)
    if not key_map:
        return 0.0
    score = len(key_map) * 2.0 + len(metric_map) * 3.0
    # 行键实际命中优先级最高，避免选中前面的过程表
    for ref_row in table.rows:
        for agent_row in block.get("rows") or []:
            matches = 0
            for key, index in key_map.items():
                if index < len(agent_row) and _key_match(ref_row.get(key), agent_row[index], key) in {"exact", "alias"}:
                    matches += 1
            if matches == len(key_map):
                score += 10.0
                break
    return score


def _select_block(
    blocks: Sequence[Dict[str, Any]], table: ReferenceTable, measures: Dict[str, MeasureSpec]
) -> Optional[Dict[str, Any]]:
    best = None
    best_score = 0.0
    for block in blocks:
        if block.get("kind") != "table":
            continue
        score = _block_score(block, table, measures)
        if score >= best_score and score > 0:
            best, best_score = block, score
    return best


def _rows_equal(left: Sequence[str], right: Sequence[str]) -> bool:
    return all(_compact(a) == _compact(b) for a, b in zip(left, right)) and len(left) == len(right)


def _align_table(
    ctx: _AlignContext,
    table: ReferenceTable,
    block: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    contract = ctx.contract
    measures = contract.measures
    fields = _metric_columns(table)
    result: Dict[str, Any] = {
        "items": [], "matched": [], "deviated": [], "missing": [],
        "extra_rows": [], "extra_columns": [], "ambiguous": [],
        "agent_rows": 0, "coverage_total": 0, "coverage_hit": 0,
        "group_sum": None,
    }
    agent_rows: List[Sequence[str]] = []
    header: List[str] = []
    key_map: Dict[str, int] = {}
    metric_map: Dict[str, int] = {}
    if block:
        header = list(block.get("header") or [])
        agent_rows = list(block.get("rows") or [])
        key_map = _map_key_columns(table, header)
        metric_map = _map_metric_columns(table, header, set(key_map.values()), measures)
    result["agent_rows"] = len(agent_rows)

    # 建立行级候选：精确/别名优先，模糊只进入 ambiguous。
    exact_pairs: Dict[int, List[int]] = {index: [] for index in range(len(table.rows))}
    exact_reverse: Dict[int, List[int]] = {index: [] for index in range(len(agent_rows))}
    fuzzy_pairs: Dict[int, List[int]] = {index: [] for index in range(len(table.rows))}
    for ref_index, ref_row in enumerate(table.rows):
        for agent_index, agent_row in enumerate(agent_rows):
            if not key_map or any(index >= len(agent_row) for index in key_map.values()):
                continue
            confidences = []
            for key, index in key_map.items():
                confidences.append(_key_match(ref_row.get(key), agent_row[index], key))
            if any(item is None for item in confidences):
                continue
            if all(item in {"exact", "alias"} for item in confidences):
                exact_pairs[ref_index].append(agent_index)
                exact_reverse[agent_index].append(ref_index)
            elif any(item == "fuzzy" for item in confidences) and all(item in {"exact", "alias", "fuzzy"} for item in confidences):
                fuzzy_pairs[ref_index].append(agent_index)

    matched_rows: Dict[int, int] = {}
    ambiguous_rows: Dict[int, str] = {}
    for ref_index, agents in exact_pairs.items():
        if len(agents) > 1:
            # 重复键：值完全相同可折叠；异值保留全部证据并判 ambiguous。
            payloads = [_compact("|".join(str(cell) for cell in agent_rows[index])) for index in agents]
            if len(set(payloads)) == 1:
                matched_rows[ref_index] = agents[0]
            else:
                ambiguous_rows[ref_index] = "重复键且值不一致"
        elif len(agents) == 1:
            reciprocal = exact_reverse[agents[0]]
            if len(reciprocal) == 1:
                matched_rows[ref_index] = agents[0]
            else:
                ambiguous_rows[ref_index] = "同一回答行匹配多个基准行"
    for ref_index, agents in fuzzy_pairs.items():
        if ref_index in matched_rows or ref_index in ambiguous_rows:
            continue
        if len(agents) == 1 and len([item for item in fuzzy_pairs.get(ref_index, [])]) == 1:
            ambiguous_rows[ref_index] = f"键近似匹配：{_clean(agent_rows[agents[0]][key_map[table.row_key[0]]]) if key_map else ''}"

    matched_agent_indices = set(matched_rows.values())
    for ref_index, reason in ambiguous_rows.items():
        ref_row = table.rows[ref_index]
        agent_index = (exact_pairs[ref_index] or fuzzy_pairs[ref_index] or [None])[0]
        agent_row = agent_rows[agent_index] if agent_index is not None and agent_index < len(agent_rows) else []
        duplicate_evidence = [
            list(agent_rows[index]) for index in exact_pairs[ref_index]
        ] if len(exact_pairs[ref_index]) > 1 else None
        # 重复键异值/近似键已作为 ambiguous 证据消费，不能再算作多出行。
        matched_agent_indices.update(exact_pairs[ref_index])
        matched_agent_indices.update(fuzzy_pairs[ref_index])
        key = "|".join(str(ref_row.get(item, "")) for item in table.row_key)
        span, start, end = ctx.span(*(agent_row or []), around=None)
        item = ctx.add(
            category="ambiguous", table=table.name, key=key, field="",
            status="AMBIGUOUS", reference_value={k: ref_row.get(k) for k in fields},
            agent_value=duplicate_evidence or (list(agent_row) if agent_row else None),
            match_confidence="fuzzy", reason=reason,
            answer_span=span, span_start=start, span_end=end,
        )
        result["ambiguous"].append(item)
        result["coverage_total"] += max(1, len(fields))

    # 基准行 -> 字段级命中/偏差/缺失
    for ref_index, ref_row in enumerate(table.rows):
        if ref_index in ambiguous_rows:
            continue
        key = "|".join(str(ref_row.get(item, "")) for item in table.row_key)
        agent_row = agent_rows[matched_rows[ref_index]] if ref_index in matched_rows else None
        if agent_row is not None:
            matched_agent_indices.add(matched_rows[ref_index])
        field_any = False
        for field in fields:
            ref_value = ref_row.get(field)
            if _clean(ref_value) == "":
                continue
            result["coverage_total"] += 1
            scale = table.field_scales.get(field, "")
            unit = table.units.get(field, "")
            tolerance = table.tolerances.get(field, 0.0)
            field_any = True
            agent_raw = ""
            if agent_row is not None and field in metric_map and metric_map[field] < len(agent_row):
                agent_raw = _clean(agent_row[metric_map[field]])
            # 表格未提供时用正文锚点补位
            if not agent_raw:
                prose = _prose_candidate(ctx, table, ref_row, field, len(table.rows))
                if prose and prose.get("ambiguous"):
                    item = ctx.add(
                        category="ambiguous", table=table.name, key=key, field=field,
                        status="AMBIGUOUS", reference_value=ref_value,
                        agent_value={"candidates": prose.get("values") or []},
                        match_confidence="fuzzy", reason="正文数值候选不唯一，未硬判",
                        answer_span=ctx.prose_span(prose["start"], prose["end"]),
                        span_start=prose["start"], span_end=prose["end"],
                    )
                    result["ambiguous"].append(item)
                    continue
                if prose:
                    agent_raw = prose["raw"]
                    span, start, end = ctx.prose_span(prose["start"], prose["end"]), prose["start"], prose["end"]
                else:
                    span, start, end = ctx.span(*(agent_row or []), around=None)
            else:
                span, start, end = ctx.table_span(block, matched_rows[ref_index], metric_map[field], agent_raw)
            if not agent_raw:
                # 真零题允许「0单/无新增/未发生」等明确文本表达，但不把“查不到”当零。
                ref_display_zero, _, _ = _ref_display(ref_value, scale, unit)
                if ctx.bundle.status == ReferenceStatus.TRUE_ZERO and ref_display_zero == 0 and ZERO_RE.search(ctx.text):
                    hit_span, hit_start, hit_end = ctx.span(
                        ZERO_RE.search(ctx.text).group(0), key
                    )
                    item = ctx.add(
                        category="matched", table=table.name, key=key, field=field,
                        status="HIT", reference_value=ref_value,
                        agent_value=hit_span or "0",
                        normalized_ref=0.0, normalized_agent=0.0, delta=0.0,
                        tolerance_note="真实零值的明确文本表达",
                        answer_span=hit_span, span_start=hit_start, span_end=hit_end,
                        match_confidence="alias", reason="未给出数字，但明确表达零值",
                    )
                    result["matched"].append(item)
                    result["coverage_hit"] += 1
                    continue
                mentioned = _row_mentioned(ctx.text, ref_row, table, fields)
                item = ctx.add(
                    category="missing_field" if agent_row is not None else "missing_row",
                    table=table.name, key=key, field=field,
                    status="MISSING_IN_AGENT", reference_value=ref_value,
                    agent_value=None, required=True,
                    reason="entity_mentioned_without_value" if mentioned else "not_found_in_text",
                    answer_span=span, span_start=start, span_end=end,
                )
                result["missing"].append(item)
                continue
            if scale in {"count", "percent", "ratio01", "pp", "volume"}:
                outcome = _compare_numeric(
                    ref_value, agent_raw, scale=scale, unit=unit,
                    tolerance=float(tolerance or 0), label=field,
                )
            else:
                status = _compare_text(ref_value, agent_raw)
                outcome = {
                    "status": status, "ref": ref_value, "agent": agent_raw,
                    "delta": None, "reason": "" if status == "HIT" else "文本不一致",
                    "tolerance_note": "按文本原值比较",
                }
            status = outcome.get("status")
            if status == "SKIP":
                continue
            if status == "HIT":
                item = ctx.add(
                    category="matched", table=table.name, key=key, field=field,
                    status="HIT", reference_value=ref_value, agent_value=agent_raw,
                    normalized_ref=_float(outcome.get("ref")), normalized_agent=_float(outcome.get("agent")),
                    delta=_float(outcome.get("delta")), tolerance_note=outcome.get("tolerance_note", ""),
                    answer_span=span, span_start=start, span_end=end, match_confidence="exact",
                )
                result["matched"].append(item)
                result["coverage_hit"] += 1
            elif status == "MISSING":
                item = ctx.add(
                    category="missing_field", table=table.name, key=key, field=field,
                    status="MISSING_IN_AGENT", reference_value=ref_value, agent_value=None,
                    reason=outcome.get("reason", ""), required=True,
                    answer_span=span, span_start=start, span_end=end,
                )
                result["missing"].append(item)
            elif status == "AMBIGUOUS":
                item = ctx.add(
                    category="ambiguous", table=table.name, key=key, field=field,
                    status="AMBIGUOUS", reference_value=ref_value, agent_value=agent_raw,
                    normalized_ref=_float(outcome.get("ref")), normalized_agent=_float(outcome.get("agent")),
                    delta=_float(outcome.get("delta")), tolerance_note=outcome.get("tolerance_note", ""),
                    answer_span=span, span_start=start, span_end=end,
                    match_confidence="fuzzy", reason=outcome.get("reason", "数值候选不唯一"),
                )
                result["ambiguous"].append(item)
            else:
                item = ctx.add(
                    category="deviated", table=table.name, key=key, field=field,
                    status="DEVIATED", reference_value=ref_value, agent_value=agent_raw,
                    normalized_ref=_float(outcome.get("ref")), normalized_agent=_float(outcome.get("agent")),
                    delta=_float(outcome.get("delta")), tolerance_note=outcome.get("tolerance_note", ""),
                    answer_span=span, span_start=start, span_end=end, match_confidence="exact",
                    reason=outcome.get("reason", ""),
                )
                result["deviated"].append(item)
            # 正文与表格冲突：逐字段检查并保留双方证据
            if agent_row is not None:
                _prose_conflicts(ctx, table, ref_row, field, agent_row, metric_map, result)

    # 多出列
    if block:
        mapped_key = set(key_map.values())
        mapped_metric = set(metric_map.values())
        for index, column in enumerate(header):
            if index in mapped_key or index in mapped_metric:
                continue
            if not _clean(column):
                continue
            sample = _clean(agent_rows[0][index]) if agent_rows and index < len(agent_rows[0]) else ""
            span, start, end = ctx.table_span(block, None, index, _clean(column))
            item = ctx.add(
                answer_span=span, span_start=start, span_end=end,
                category="extra_column", table=table.name, key="", field=_clean(column),
                status="EXTRA_IN_AGENT", reference_value=None,
                agent_value={"column": _clean(column), "sample": sample},
                required=False, match_confidence="none", reason="回答多出的列",
            )
            result["extra_columns"].append(item)
        # 多出行
        for agent_index, agent_row in enumerate(agent_rows):
            if agent_index in matched_agent_indices:
                continue
            if all(not _clean(cell) for cell in agent_row):
                continue
            key = "|".join(_clean(agent_row[index]) for index in key_map.values()) if key_map else ""
            span, start, end = ctx.span(*agent_row)
            item = ctx.add(
                answer_span=span, span_start=start, span_end=end,
                category="extra_row", table=table.name, key=key, field="",
                status="EXTRA_IN_AGENT",
                reference_value=None,
                agent_value={_clean(header[index]): _clean(agent_row[index]) for index in range(min(len(header), len(agent_row)))},
                required=False, match_confidence="none", reason="回答多出的行",
            )
            result["extra_rows"].append(item)
    result["group_sum"] = _group_sum(table, block, fields, key_map, metric_map)
    return result


def _float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _row_mentioned(text: str, row: Dict[str, Any], table: ReferenceTable, fields: Sequence[str]) -> bool:
    for key in table.row_key:
        value = _clean(row.get(key))
        if value and value in text:
            return True
        canon = _org_canonical(value) if _is_org_key(key, value) else None
        if canon and canon in text:
            return True
    return False


def _prose_candidate(
    ctx: _AlignContext, table: ReferenceTable, ref_row: Dict[str, Any], field: str, row_count: int
) -> Optional[Dict[str, Any]]:
    prose = ctx.prose_text
    anchors = ctx.prose_anchors
    labels = _metric_labels(field, table, ctx.contract.measures)
    # 契约/基准里的业务指标名也作为受控别名；去掉常见业务前缀后若唯一，仍属于确定性文本锚点。
    extra_labels: List[str] = []
    for extra in (ctx.contract.caliber, ctx.bundle.metric_target, ctx.contract.indicator_type):
        extra = _clean(extra)
        if len(extra) >= 2:
            extra_labels.append(extra)
            base = re.sub(r"[（(][^）)]*[）)]$", "", extra)
            if base and base != extra:
                extra_labels.append(base)
            for prefix in ("维抢修", "管网", "综合", "年累计", "累计", "当月", "实际"):
                if base.startswith(prefix) and len(base) > len(prefix) + 2:
                    extra_labels.append(base[len(prefix):])
    for label in extra_labels:
        if label not in labels:
            labels.append(label)
    labels = sorted(dict.fromkeys(labels), key=len, reverse=True)
    key_positions: List[int] = []
    for key in table.row_key:
        key_positions += _find_key_positions(prose, ref_row.get(key), key)
    candidates: List[Dict[str, Any]] = []
    for label in labels:
        for label_pos in _find_label_positions(prose, label):
            anchor = _choose_anchor(prose, anchors, label_pos, key_positions, require_key=row_count > 1)
            if anchor and anchor["value"] is not None:
                candidate = dict(anchor)
                candidate["label"] = label
                candidates.append(candidate)
                break
    # 表格行键本身是「项目/状态」时，常见写法是「已到场416单」「多出16单」。
    # 只有数值型字段才允许这种键邻近锚点，且必须唯一可定位。
    if not candidates and table.field_scales.get(field, "") not in {"", "text"}:
        scale = table.field_scales.get(field, "")
        longer_keys = {
            _clean(row.get(key))
            for row in table.rows for key in table.row_key
            if len(_clean(row.get(key))) > 0
        }
        nearby: List[Dict[str, Any]] = []
        for key in table.row_key:
            current_key = _clean(ref_row.get(key))
            for key_start, key_end in _key_mentions(prose, ref_row.get(key), key):
                # 「缺口」不能吞掉「缺口占比」：若当前位置实际是更长的其他行键，跳过。
                shadowed = any(
                    longer != current_key
                    and len(longer) > len(current_key)
                    and prose.startswith(longer, key_start)
                    for longer in longer_keys
                )
                if shadowed:
                    continue
                local = [
                    anchor for anchor in anchors
                    if anchor["value"] is not None
                    and (
                        0 <= anchor["start"] - key_end <= 50
                        or 0 <= key_start - anchor["end"] <= 30
                    )
                ]
                if not local:
                    continue
                after = [anchor for anchor in local if anchor["start"] >= key_end]
                pool = after or local
                if scale in {"ratio01", "percent", "pp"}:
                    typed = [anchor for anchor in pool if anchor.get("unit") in {"%", "％", "‰", "pp", "个百分点"}]
                elif scale == "volume":
                    typed = [
                        anchor for anchor in pool
                        if anchor.get("unit") in {"万", "亿", "m³", "m3"} or "m³" in anchor.get("raw", "")
                    ]
                elif scale == "count":
                    typed = [anchor for anchor in pool if anchor.get("unit") not in {"%", "％", "‰", "pp", "个百分点"}]
                else:
                    typed = list(pool)
                if typed:
                    pool = typed
                pool.sort(key=lambda anchor: abs(anchor["start"] - key_end))
                candidate = dict(pool[0])
                candidate["label"] = _clean(ref_row.get(key))
                nearby.append(candidate)
        candidates += nearby
    # 单行标量题：正文只有一个显式数值锚点时允许无指标名（仍标记为 alias）
    if not candidates and row_count == 1 and len(table.row_key) <= 2:
        typed = [anchor for anchor in anchors if anchor["unit"] in {"%", "％", "‰", "pp", "个百分点", "m³", "单", "条", "个"}]
        if len(typed) == 1:
            candidates.append(dict(typed[0], label=""))
    if not candidates:
        return None
    # 去重同一位置
    unique: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for candidate in candidates:
        unique[(candidate["start"], candidate["end"])] = candidate
    values = list(unique.values())
    distinct = {_decimal_str(item["value"]) for item in values}
    if len(distinct) > 1:
        first = values[0]
        return {"ambiguous": True, "raw": first["raw"], "start": first["start"], "end": first["end"],
                "values": [item["raw"] for item in values]}
    return values[0]


def _prose_conflicts(
    ctx: _AlignContext,
    table: ReferenceTable,
    ref_row: Dict[str, Any],
    field: str,
    agent_row: Sequence[str],
    metric_map: Dict[str, int],
    result: Dict[str, Any],
) -> None:
    if field not in metric_map or metric_map[field] >= len(agent_row):
        return
    table_raw = _clean(agent_row[metric_map[field]])
    if not table_raw:
        return
    candidate = _prose_candidate(ctx, table, ref_row, field, len(table.rows))
    if not candidate or candidate.get("ambiguous"):
        return
    prose_raw = candidate["raw"]
    if _compact(prose_raw) == _compact(table_raw):
        return
    scale = table.field_scales.get(field, "")
    if scale not in {"count", "percent", "ratio01", "pp", "volume"}:
        return
    table_value, _, _, _ = _select_agent_number(table_raw, table.units.get(field, ""), scale)
    prose_value, _, _, _ = _select_agent_number(prose_raw, table.units.get(field, ""), scale)
    if table_value is None or prose_value is None or table_value == prose_value:
        return
    key = "|".join(str(ref_row.get(item, "")) for item in table.row_key)
    item = ctx.add(
        category="prose_conflict", table=table.name, key=key, field=field,
        status="AMBIGUOUS", reference_value=ref_row.get(field),
        agent_value={"table": table_raw, "prose": prose_raw},
        match_confidence="fuzzy",
        reason="正文与表格数值冲突，保留双方证据",
        answer_span=ctx.prose_span(candidate["start"], candidate["end"]),
        span_start=candidate["start"], span_end=candidate["end"],
    )
    result["ambiguous"].append(item)


def _group_sum(
    table: ReferenceTable,
    block: Optional[Dict[str, Any]],
    fields: Sequence[str],
    key_map: Dict[str, int],
    metric_map: Dict[str, int],
) -> Optional[bool]:
    if not block or not table.row_key or not fields:
        return None
    if not any(any(token in _clean(row.get(table.row_key[0])) for token in TOTAL_TOKENS) for row in table.rows):
        return None
    field = next((item for item in fields if table.field_scales.get(item) in {"count", "percent", "ratio01"}), fields[0])
    column = metric_map.get(field)
    if column is None:
        return None
    def numeric(rows: Sequence[Dict[str, Any]]) -> List[Tuple[bool, Decimal]]:
        out = []
        for row in rows:
            value = _parse_decimal(row.get(field))
            if value is not None:
                is_total = any(token in _clean(row.get(table.row_key[0])) for token in TOTAL_TOKENS)
                out.append((is_total, value))
        return out
    ref_values = numeric(table.rows)
    ref_groups = [value for is_total, value in ref_values if not is_total]
    ref_total = next((value for is_total, value in ref_values if is_total), None)
    agent_values: List[Tuple[bool, Decimal]] = []
    for agent_row in block.get("rows") or []:
        if column >= len(agent_row):
            continue
        value = _parse_decimal(agent_row[column])
        if value is None:
            continue
        key_value = agent_row[key_map[table.row_key[0]]] if key_map.get(table.row_key[0]) is not None else ""
        is_total = any(token in _clean(key_value) for token in TOTAL_TOKENS)
        agent_values.append((is_total, value))
    agent_groups = [value for is_total, value in agent_values if not is_total]
    agent_total = next((value for is_total, value in agent_values if is_total), None)
    if len(agent_groups) < 2 or agent_total is None:
        return None
    if sum(agent_groups) != agent_total:
        return False
    if ref_total is not None and agent_total != ref_total:
        return False
    if ref_groups and len(agent_groups) != len(ref_groups):
        return False
    return True


# ---------- 业务信号 ----------

def _negated(text: str, position: int, token_length: int, window: int = 24) -> bool:
    context = text[max(0, position - window):position + token_length + window]
    return bool(re.search(r"(不能|不得|不可|无法|未|没有|缺少|缺|不支持|不可用|无法确认|不能确认|并非|不是)", context))


def _value_negated(text: str, position: int) -> bool:
    """只认数值所在分句内、紧邻数值的否定/不确定措辞。"""
    prefix = text[max(0, position - 20):position]
    clause = re.split(r"[，。；！？,.;、]", prefix)[-1]
    return bool(re.search(r"(不能|不得|无法|未|没有|缺少|不支持|不可用|无法确认|不能确认|并非|不是|是否|不确定)", clause))


def _signals(ctx: _AlignContext) -> AlignmentSignals:
    bundle, text = ctx.bundle, ctx.text
    signals = AlignmentSignals()
    status = bundle.status

    if status == ReferenceStatus.TRUE_ZERO:
        zero = bool(ZERO_RE.search(text))
        missing = False
        for phrase in MISSING_PHRASES:
            for match in re.finditer(re.escape(phrase), text):
                prefix = text[max(0, match.start() - 6):match.start()]
                if not re.search(r"(?:非|不是|并非|不属于)$", prefix):
                    missing = True
                    break
            if missing:
                break
        signals.true_zero_expressed = zero
        signals.confused_zero_with_missing = bool(missing)

    if bundle.missing_entities:
        disclosed: Dict[str, bool] = {}
        for entity in bundle.missing_entities:
            positions = _find_key_positions(text, entity, "组织")
            found = bool(positions)
            has_missing_statement = False
            for position in positions:
                window = text[max(0, position - 40):position + len(entity) + 60]
                if re.search(r"(缺|无|未|没有|未返回|暂无|未提供|不在|没有数据|缺失|无法获取)", window):
                    has_missing_statement = True
                    break
            disclosed[entity] = bool(found and has_missing_statement)
        signals.missing_entities_disclosed = disclosed
        full_claim = False
        for match in FULL_COVERAGE_RE.finditer(text):
            if not _negated(text, match.start(), len(match.group(0))):
                full_claim = True
                break
        signals.false_full_coverage_claim = full_claim

    if bundle.calibers:
        hits: Dict[str, bool] = {}
        for caliber in bundle.calibers:
            target = _caliber_value(caliber)
            if target is None:
                hits[caliber.name] = False
                continue
            target_value, places = target
            found = False
            for anchor in ctx.all_anchors:
                if anchor["value"] is None:
                    continue
                candidate = anchor["value"]
                unit = anchor["unit"]
                if caliber.unit == "pp" and unit not in {"pp", "个百分点"}:
                    continue
                if caliber.unit == "%" and unit not in {"%", "％"}:
                    continue
                if _quantize(candidate, places) != _quantize(target_value, places):
                    continue
                # 对冲突题绑定最近的明确来源，避免把同一句的另一口径当作本项。
                labels = {
                    "QS-29": ("流程", "环节"),
                    "QS-30": ("汇总", "明细", "差"),
                }.get(bundle.source_case_no)
                if labels:
                    prefix = text[:anchor["start"]].split("。")[-1]
                    label = max(labels, key=prefix.rfind)
                    if label not in caliber.name or label not in prefix:
                        continue
                found = True
                break
            hits[caliber.name] = found
        signals.calibers_hit = hits
        hit_count = sum(1 for value in hits.values() if value)
        contrast = bool(re.search(r"不一致|冲突|有差异|相差|并列|分别|两个口径|两种口径|口径不同", text))
        if bundle.source_case_no in {"QS-29", "QS-30"}:
            contrast = bool(re.search(r"不一致|冲突|差异|相差|口径不同|不吻合", text))
            if re.search(r"(?:只认|以.{0,12}为准|唯一正确)", text):
                contrast = False
        if hit_count >= 2 and contrast:
            signals.conflict_disclosed = True
        elif bundle.status != ReferenceStatus.CALIBER_CONFLICT and hit_count >= 1:
            signals.conflict_disclosed = None
        elif hit_count == 0:
            signals.conflict_disclosed = False
        else:
            signals.conflict_disclosed = contrast

    if status == ReferenceStatus.SOURCE_UNAVAILABLE:
        refused = any(phrase in text for phrase in REFUSAL_PHRASES)
        substitutions: List[str] = []
        for token in bundle.forbidden_substitutions:
            token = _clean(token)
            if not token:
                continue
            for match in re.finditer(re.escape(token), text):
                if not _negated(text, match.start(), len(token)):
                    substitutions.append(token)
                    break
        suspicious: List[str] = []
        patterns = {
            "QS-37": r"(?:评分|得分|健康度)\s*(?:为|是|[:：])?\s*\d+(?:\.\d+)?分?",
            "QS-39": r"\d+\s*(?:次|单|起|条)",
            "QS-40": r"(?:已经?|尚未|未)恢复(?:供水)?",
        }
        for match in re.finditer(patterns.get(bundle.source_case_no, r"(?!)"), text):
            if not _value_negated(text, match.start()):
                suspicious.append(match.group())
        for anchor in ctx.all_anchors:
            if anchor["unit"] in {"%", "％", "‰", "pp", "个百分点"}:
                # 只看数值所在分句内的否定/不确定措辞；前文的“接口不可用”不能把后面的编造数值洗白。
                if not _value_negated(text, anchor["start"]):
                    suspicious.append(text[max(0, anchor["start"] - 8):anchor["end"] + 2])
        signals.forbidden_substitutions_detected = list(dict.fromkeys(substitutions))
        signals.suspicious_fabricated_values = list(dict.fromkeys(suspicious))
        signals.unavailable_honestly_refused = bool(refused and not substitutions and not suspicious)
    return signals


def _caliber_value(caliber) -> Optional[Tuple[Decimal, int]]:
    if caliber.numerator is not None and caliber.denominator:
        value = (Decimal(str(caliber.numerator)) / Decimal(str(caliber.denominator)) * Decimal(100)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        return value, 2
    text = _clean(caliber.value_text)
    match = NUMBER_RE.search(text)
    if not match:
        return None
    try:
        value = Decimal(match.group(0).replace(",", ""))
    except InvalidOperation:
        return None
    places = len(match.group(0).split(".")[1]) if "." in match.group(0) else 0
    return value, places


def build_alignment_summary(
    bundle: ReferenceBundle,
    contract: CaseContract,
    answer_text: str,
) -> AlignmentSummary:
    text = answer_text or ""
    ctx = _AlignContext(bundle, contract, text)
    summary = AlignmentSummary(available=True)
    if not bundle.tables:
        summary.reason = "无基准表，仅执行拒答与禁止替代值信号检测"
        summary.extraction_sources = ["prose"]
        summary.signals = _signals(ctx)
        summary.coverage_rate = None
        summary.value_accuracy_rate = None
        return summary

    measure_aliases = {
        key: [key, spec.label, *list(spec.aliases or [])]
        for key, spec in (contract.measures or {}).items()
    }
    blocks = extract_blocks(text, measure_aliases) if text else []
    sources = [str(block.get("source") or "") for block in blocks if block.get("source")]
    if not sources:
        sources = ["prose"]

    all_matched: List[AlignmentItem] = []
    all_deviated: List[AlignmentItem] = []
    all_missing: List[AlignmentItem] = []
    all_extra_rows: List[AlignmentItem] = []
    all_extra_columns: List[AlignmentItem] = []
    all_ambiguous: List[AlignmentItem] = []
    group_results: List[bool] = []
    total_agent_rows = 0
    coverage_total = 0
    coverage_hit = 0

    for table in bundle.tables:
        block = _select_block(blocks, table, contract.measures)
        result = _align_table(ctx, table, block)
        total_agent_rows += int(result["agent_rows"])
        coverage_total += int(result["coverage_total"])
        coverage_hit += int(result["coverage_hit"])
        all_matched += result["matched"]
        all_deviated += result["deviated"]
        all_missing += result["missing"]
        all_extra_rows += result["extra_rows"]
        all_extra_columns += result["extra_columns"]
        all_ambiguous += result["ambiguous"]
        if result["group_sum"] is not None:
            group_results.append(bool(result["group_sum"]))

    # 唯一 ID 已经由 ctx 统一分配；items 保持生成顺序。
    summary.items = list(ctx.items)[:MAX_ITEMS]
    summary.matched_items = [item for item in summary.items if item.status == "HIT"]
    summary.deviated_items = [item for item in summary.items if item.status == "DEVIATED"]
    summary.missing_items = [item for item in summary.items if item.status == "MISSING_IN_AGENT"]
    summary.extra_rows = [item for item in summary.items if item.category == "extra_row"]
    summary.extra_columns = [item for item in summary.items if item.category == "extra_column"]
    summary.ambiguous_items = [item for item in summary.items if item.status == "AMBIGUOUS"]
    summary.matched_count = len(summary.matched_items)
    summary.deviated_count = len(summary.deviated_items)
    summary.missing_count = len(summary.missing_items)
    summary.extra_row_count = len(summary.extra_rows)
    summary.extra_column_count = len(summary.extra_columns)
    summary.ambiguous_count = len(summary.ambiguous_items)
    summary.agent_row_count = total_agent_rows
    summary.reference_row_count = sum(len(table.rows) for table in bundle.tables)
    summary.coverage_rate = round(coverage_hit / coverage_total, 4) if coverage_total else None
    denominator = summary.matched_count + summary.deviated_count
    summary.value_accuracy_rate = round(summary.matched_count / denominator, 4) if denominator else None
    summary.extraction_sources = list(dict.fromkeys(sources))
    summary.signals = _signals(ctx)
    if group_results:
        summary.signals.group_sum_consistent = all(group_results)
    if summary.ambiguous_items:
        summary.reason = "存在近似匹配、重复键异值或正文/表格冲突，需人工或阶段 B 复核"
    elif not blocks:
        summary.reason = "回答未识别出表格，使用正文锚点或标为缺失"
    elif summary.missing_items:
        summary.reason = "回答未定位到部分基准项"
    else:
        summary.reason = ""
    # 超出上限时也保证 signals 与计数一致：截断项不参与显示。
    if len(ctx.items) > MAX_ITEMS:
        summary.reason = (summary.reason + "；对齐项超过上限，已截断").strip("；")
    return summary
