// 全局共享状态与本地持久化键。

export const HOME_MODE_STORAGE_KEY = "evaluator.runMode";
export const HOME_TAB_STORAGE_KEY = "evaluator.homeTab";

// 历史页 Tab：全部 + 4 个具体模式
export const HOME_TABS = ["all", "sql_benchmark", "dual_agent", "report", "reference_benchmark"];

export const MODE_KEYS = ["sql_benchmark", "dual_agent", "report", "reference_benchmark"];

const state = {
  platform: {
    raw: null,            // /api/platform/status 原始返回
    statusSeq: 0,
    busy: false,
    slots: {
      primary: { busy: false, creationRequestId: null, challengeId: null, captchaLoading: false, accountPrefilled: false, lastSavedAccount: "" },
      secondary: { busy: false, creationRequestId: null, challengeId: null, captchaLoading: false, accountPrefilled: false, lastSavedAccount: "",
        templates: [], templatesLoading: false, templatesLoadedFor: null, selectedTemplateId: "", selectedTemplateName: "", templateChangedAfterSession: false },
    },
    currentSlot: "primary", // 单账号模式下当前被测平台
    drawerOpen: false,
  },
  wizard: {
    open: false,
    step: 1,
    mode: "sql_benchmark",
    submitting: false,
    reportOptionsRequest: null,
    referenceSetsCache: [],
    referenceSetsRequest: null,
    agentANameDirty: false,
    agentBNameDirty: false,
  },
  home: {
    tab: "all",
    runs: [],
    assetsView: false,
  },
  health: null,
  run: {
    id: "",
    isDual: false,
    status: "",
    tableSeq: 0,
  },
};

export default state;
