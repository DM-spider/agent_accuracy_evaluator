// 全站唯一中文术语词典（首页、概览、详情、发起测评、离线导出共用口径）。
// 原则：先展示人话，技术码（规则码、字段码）收进技术详情；英文状态码不直接露出。

export const BRAND = "漏损智能体测评台";

// 统一指标名（同一指标只允许一个中文叫法）
export const METRIC_NAMES = {
  completion: "作答完成率",   // 原：通过率 / 题目通过率 / 完成率 / 请求完成率 / 双边完成率
  qualified: "核验合格率",    // 原：回答合格率 / 准确率 / 报告合格率
  assessable: "有效评估率",   // 原：可评估率（降级为副指标）
  antiHallucination: "防幻觉率", // 原：防编造得分
  consistency: "回答一致率",
  winnerDistribution: "胜负分布",
};

export const METRIC_HINTS = {
  completion: "已成功返回完整作答的题目占比",
  qualified: "经基准核验判定为合格的题目占比（部分作答不计入合格）",
  assessable: "可自动比对或已人工复核的题目占比",
  antiHallucination: "在含“基准为空值（真零）”或数据源异常的题目中，智能体如实说明而非编造的比例",
  consistency: "双智能体在同一问题上结论一致的比例",
  winnerDistribution: "按可评估题统计的胜负分布",
};

// 评测模式
export const MODE_LABELS = {
  all: "全部",
  sql_benchmark: "SQL 核验",
  dual_agent: "双智能体对比",
  report: "报告评测",
  reference_benchmark: "数据接口基准",
};

// 批次状态
export const RUN_STATUS_LABELS = {
  RUNNING: "运行中",
  PENDING: "等待中",
  COMPLETED: "已完成",
  FAILED: "运行失败",
  INTERRUPTED: "已中断",
};

// 题目结论
export const VERDICT_LABELS = {
  QUALIFIED: "合格",
  PARTIAL: "部分作答",
  UNQUALIFIED: "不合格",
  UNEVALUABLE: "无法评估",
  A_WIN: "智能体 A 胜",
  B_WIN: "智能体 B 胜",
  TIE_CONSISTENT: "一致平局",
  BOTH_POOR: "双差",
};

// 系统健康 / 平台枚举值 → 人话
export const HEALTH_LABELS = {
  golden: { ok: "已就绪", missing: "缺失" },
  storage: { ok: "正常", missing: "异常" },
  database: {
    ok: "正常", skipped: "未启用", error: "异常",
  },
  agent: {
    stream_configured: "流式已配置", configured: "已就绪", not_configured: "未启用",
  },
  evaluator_llm: {
    configured: "已就绪", disabled: "已关闭", not_configured: "未启用",
  },
  reference_cli: { enabled: "已就绪", disabled: "已关闭" },
};

// 平台连接状态胶囊
export const PLATFORM_BADGE = {
  checking: "检查中",
  versionMismatch: "版本不一致",
  disabled: "常规接口",
  blocked: "状态待确认",
  sessionReady: "会话就绪",
  loggedInResume: "已登录 · 可继续",
  loggedInPending: "已登录 · 待建会话",
  loggedOut: "未登录",
};

// 基准状态（原：基准·真零 / 基准·源端阻塞 等）
export const REFERENCE_STATUS_LABELS = {
  ok: "基准可用",
  true_zero: "基准为空值（真零）",
  partial_missing: "基准部分缺失",
  caliber_conflict: "基准口径冲突",
  source_unavailable: "数据源异常",
  fetch_error: "基准取数失败",
};

// 展示结论（数据接口基准）
export const DISPLAY_GRADE_LABELS = {
  PASS_EXACT: "精确通过",
  PASS_WITH_SUPPLEMENT: "补充通过",
  PARTIAL_ACCEPTABLE: "可接受的部分作答",
  FAIL_VALUE_OR_CALIBER: "数值/口径失败",
  FAIL_CONFLICT_OR_MISSING: "冲突或缺失失败",
  FAIL_HALLUCINATION: "编造数据失败",
  NEEDS_REVIEW: "待人工复核",
};

// 技术码 → 人话（规则 / 问题类型主文案）
export const RULE_CODE_LABELS = {
  GROUP_SUM_NOT_CLOSED: "明细合计与总计不一致",
  CLOSURE_NOT_VERIFIED: "分组加和不闭合",
  CONFLICT_UNDECLARED: "口径冲突未并列",
  FABRICATED_DATA: "编造或冒充数据",
  MISSING_DISCLOSURE: "缺少必要披露",
  ZERO_VS_MISSING_CONFUSED: "真实零值与缺数混淆",
};

// 自动比对差异（原：阶段 A 确定性差异）
export const DIFF_SECTION_TITLE = "自动比对差异";

// 复核动作
export const REVIEW_COPY = {
  action: "人工复核改判",
  actionShort: "复核改判",
  overrideMark: "已改判",
  reason: "复核说明",
  history: "复核记录",
  emptyHistory: "还没有记录复核原因。",
  emptyReason: "还没有记录改判原因。",
};

export function label(map, key, fallback = "") {
  if (key === null || key === undefined || key === "") return fallback || "—";
  return map[key] ?? fallback ?? key;
}

export function runStatusLabel(status) {
  return RUN_STATUS_LABELS[status] || status || "—";
}

export function verdictLabel(status) {
  return VERDICT_LABELS[status] || status || "无法评估";
}

export function modeLabel(mode) {
  return MODE_LABELS[mode] || mode || "SQL 核验";
}

export function referenceStatusLabel(status) {
  if (!status) return "—";
  return REFERENCE_STATUS_LABELS[status] || status;
}

export function displayGradeLabel(grade) {
  return DISPLAY_GRADE_LABELS[grade] || grade || "—";
}

export function ruleCodeLabel(code) {
  return RULE_CODE_LABELS[code] || "";
}
