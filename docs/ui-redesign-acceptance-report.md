# 漏损智能体测评台 · 前端 UI / 信息架构 / 交互 / 文案 / 代码结构改造验收报告

> **改造分支**：`jerry/ui-redesign`（仅本分支本地提交，未合并 `main`、未推送远程）
> **基线**：`8161e02`（main 2026-12-15，全量 477 项 pytest 通过；与 UI 诊断报告 `8161e02` 基线一致）
> **改造路线**：路线 A —— 零构建原生 ES Modules 渐进拆分，保持 FastAPI 静态直出
> **测试结果**：pytest **477 passed**；`ui_login.cjs` / `ui_result_comparison.cjs` / `ui_export_report.cjs` / `ui_sql_recheck.cjs` 全部通过，浏览器控制台 0 报错

---

## 一、三阶段改动清单

### 阶段 1 · 术语统一与样式 / 响应式急诊

| 项 | 改动 | 文件 |
|---|---|---|
| 唯一中文术语词典 | 新增 `js/copy.js`，集中定义品牌、指标名、模式、批次状态、题目结论、健康枚举、基准状态、展示结论、规则码、自动比对差异、复核话术 | `evaluator/static/js/copy.js` |
| 品牌/副标题 | 全站统一为「漏损智能体测评台」，去掉 `Numeric Audit Bench` / `Overview` / `Case dossier` | `index.html` / `run.html` / `case.html` |
| 英文状态码 | `ok / skipped / configured / disabled` 等全部转为人话（正常 / 未启用 / 已就绪 / 已关闭），仅在抽屉「系统状态」用卡片展示 | `js/pages/index.js`、`js/components/connector.js` |
| 技术码先展示人话 | `GROUP_SUM_NOT_CLOSED` 等规则码先给中文解释，原始技术码收进括号「技术码：…」 | `js/copy.js`、`js/components/diff.js` |
| 表格防裁切 | 所有数据表包 `.table-scroll { overflow-x:auto }`；表头 / 状态胶囊 / 徽章统一 `white-space:nowrap`，彻底消灭竖排折行 | `styles.css`、各页面模块 |
| 重复 `<link rel="icon">` | 3 个 HTML 各只保留 1 个 `<link rel="icon" href="data:,">` | 3 个 HTML |
| 设计 Token | `styles.css` 中 155 处硬编码色值全部收敛到 `:root` 语义变量（`--bg-page`/`--bg-card`/`--text-primary`/`--status-pass`/`--status-warn`/`--status-fail` 等），`:root` 之外 0 个 hex/rgba | `styles.css` |
| 断点收敛 | 10 处杂乱 `@media` 收敛为 3 档：`<=1024px` / `<=768px` / `<=480px` | `styles.css` |
| 轻量 Toast | 新增 `js/toast.js`（info/success/error/warning，统一操作反馈，错误 5s 自动消失） | `js/toast.js` |

### 阶段 2 · 信息架构重构

| 项 | 改动 | 文件 |
|---|---|---|
| 顶栏导航分工 | 左侧「测评批次 / 题库与参考集」两个一级入口；右侧常驻平台连接状态胶囊（智能体 A/B · 状态）+ 系统健康绿点（正常仅绿点，异常才弹顶部横幅）+ 主按钮「发起测评」 | `index.html`、`js/pages/index.js`、`js/components/connector.js` |
| 平台连接抽屉 | 登录（验证码、保留账号密码、模板选择、会话续接/新建/解除暂停）与系统健康检查从首页主体剥离，点击顶栏胶囊滑出右侧抽屉 | `js/components/connector.js`、`js/platform.js` |
| 消灭两套模式切换 | 删除首页 `#home-mode-switch` 与弹窗 `#run-mode-switch` 两套重复切换；首页改为 Tab 筛选，发起测评改为步骤 1 卡片 | `index.html`、`js/components/wizard.js` |
| 首页回归「历史测评批次」 | 按模式 Tab：`全部 / SQL 核验 / 双智能体对比 / 报告评测 / 数据接口基准`；「全部」Tab 显示通用列 + 一句话核心结论；具体模式 Tab 显示该模式专属列，消灭斜杠拼接表头（`通过率 / 双边完成` 等） | `js/pages/index.js` |
| 「发起测评」分步流程 | 宽抽屉（640px）100% 高、内部滚动、固定底部操作栏，不再溢出：步骤 1 选模式+平台就绪检查（未登录内联「去登录」打开连接抽屉）；步骤 2 题目范围/参考集（报告模式不再重复出现报告范围项，移除不可编辑的「基准时间」输入框，仅在确认摘要写「启动时自动记录」）；步骤 3 命名+确认摘要后启动 | `js/components/wizard.js`、`index.html`、`styles.css` |
| 题库与参考集独立视图 | CSV 导入与参考集列表独立成「题库与参考集」视图；发起测评步骤 2 可快捷选择已有参考集 | `js/pages/index.js`、`index.html` |

### 阶段 3 · 概览页与详情页三层减负 + 前端模块化

**批次概览页（`run.html` + `js/pages/run.js`）**
- 第一层：3 张核心 KPI 卡（核验合格率 / 作答完成率 / 有效评估率；数据接口基准为 核验合格率 / 作答完成率 / 防幻觉率；双智能体为 回答一致率 / 作答完成率 / 胜负分布），每张卡配简短口径说明，口径说明可折叠。
- 第二层：1 条分段进度条（合格 / 部分作答 / 不合格 / 无法评估；双智能体为 A 胜 / B 胜 / 一致平局 / 双差 / 无法评估）替代 15 个彩色计数标签墙；细分原因、基准状态、七维一致率/六维对比等收进默认折叠的「细分诊断」。
- 第三层：题目结果表支持「仅看未通过 / 仅看待复核」快捷筛选；问题与结论说明 2 行截断 + 悬浮看全文（`title`）。

**题目详情页（`case.html` + `js/pages/case.js`）**
- 顶部：题号 + 题目全文 + 当前结论徽章 + 紧凑「人工复核改判」下拉操作组 + 上/下一题。
- 主体：左右对照「智能体回答」vs「参考基准 / 智能体 B」+「核验结论与差异」Tab。
- 技术详情：原始请求与响应、SQL 语句与只读补查、执行日志与执行器计时统一收进独立「技术详情」Tab 及可折叠分区，业务评审默认不被排障信息淹没。

**前端模块化（路线 A，零构建原生 ES Modules）**
```
evaluator/static/app.js                     入口（按 data-page 加载页面模块）
evaluator/static/js/copy.js                 全站唯一中文术语词典
evaluator/static/js/api.js                  接口封装 + 格式化工具
evaluator/static/js/state.js                全局共享状态
evaluator/static/js/toast.js                轻量 Toast
evaluator/static/js/platform.js             平台连接状态机（槽位/登录/验证码/模板/会话）
evaluator/static/js/components/connector.js 连接抽屉 + 顶栏状态胶囊
evaluator/static/js/components/wizard.js    三步发起测评流程
evaluator/static/js/components/diff.js      LLM 七维 / 双智能体六维差异渲染与绑定
evaluator/static/js/components/process.js   智能体执行过程（概览/时间轴/评测/计时）
evaluator/static/js/components/sql.js       SQL 快照/模板/程序复核
evaluator/static/js/components/annotation.js 人工复核说明面板
evaluator/static/js/pages/index.js          首页（批次 Tab / 题库参考集 / 顶栏 / 健康）
evaluator/static/js/pages/run.js            批次概览（三层减负）
evaluator/static/js/pages/case.js           题目详情
```

**离线导出文案同步**：`evaluator/report_html.py` 中「回答合格率/报告合格率→核验合格率」「回答完成率/请求完成率→作答完成率」「可评估率→有效评估率」「防编造→防幻觉率」「阶段 A→自动比对」「阶段 B→差异必要性判断」「真零→基准为空值（真零）」「源端阻塞→数据源异常」「人工调整→人工复核改判」等同步，导出测试全绿。

---

## 二、术语更新对照

| 旧表述 | 新表述 | 出现位置 |
|---|---|---|
| 漏损问数核验台 / Numeric Audit Bench / Overview / Case dossier | 漏损智能体测评台 | 3 个 HTML |
| 通过率 / 完成率 / 双边完成 | 作答完成率 | 首页表头、概览 KPI、导出 |
| 回答合格率 / 准确率 / 报告合格率 | 核验合格率 | 首页表头、概览 KPI、导出 |
| 可评估率 | 有效评估率（降级为副指标） | 概览 KPI、首页表头 |
| 防编造得分 | 防幻觉率（附口径说明） | 数据接口基准 KPI、导出 |
| 人工平反 / 平反 | 人工复核 / 人工复核改判 / 复核说明 / 复核记录 | 详情页、标注面板、导出 |
| ok / skipped / configured / disabled | 正常 / 未启用 / 已就绪 / 已关闭 | 抽屉「系统状态」 |
| 阶段 A 确定性差异 | 自动比对差异 | 数据接口基准详情、导出 |
| 规则 GROUP_SUM_NOT_CLOSED 等 | 先展示人话（如「明细合计与总计不一致」），技术码收进「技术码：…」 | 混合评判摘要 |
| 基准·真零 | 基准为空值（真零） | 基准状态、导出 |
| 基准·源端阻塞 / 源端阻塞 | 数据源异常 | 基准状态、导出 |
| 普通 HTTP | 常规接口（URL 路径只在抽屉「平台卡片」/「系统状态」中显示） | 连接胶囊/抽屉 |

---

## 三、测试与浏览器实测结果

### pytest（全量）
```
477 passed, 3 warnings in 4.15s
```
（黄金题集通过只读软链 `data/golden -> 主仓 data/golden` 提供，完成后已删除软链；测试断言随导出文案同步更新：
`tests/test_report_html.py` 的「回答合格率→核验合格率」「人工调整→人工复核改判」、`tests/test_dual_api_export.py` 的「人工调整→人工复核改判」。）

### UI 自动化脚本（本机缓存 Node + Playwright + Chrome，`NODE_PATH=…/verify-deps/node_modules`）

| 脚本 | 结果 |
|---|---|
| `tests/ui_login.cjs`（隔离 fixture `python -m tests.ui_login_fixture`，127.0.0.1:18764） | 7 项全 PASS：secondary / primary / dual_agent / report 四模式各 1 批次且 `session_ref` 正确；pending/running 空态与 HTML 转义；平台禁用时回退 SQL 核验且不发验证码；B 会话响应丢失后仅显式重试续接、无自动重试。浏览器控制台与网络 0 报错。 |
| `tests/ui_result_comparison.cjs` | PASS：结果摘要、完整原因、数值差异、证据转义、维度筛选、排序、空态与 1440/768/390 无横向溢出。 |
| `tests/ui_export_report.cjs`（传入隔离生成的 report.html） | PASS：真实导出、离线依赖、证据表、筛选/重置、桌面/平板/手机、整份打印与状态还原。 |
| `tests/ui_sql_recheck.cjs`（隔离 fixture，8765，`LIVE_SMOKE_RUN=ui-sql-recheck`） | PASS：真实 13 行、无智能体请求、刷新后保留绑定 SQL、桌面/手机。 |

> 说明：`ui_login.cjs`、`ui_result_comparison.cjs`、`ui_sql_recheck.cjs` 三个脚本已按新的 DOM/ES Module 结构与本轮改造后的代码同步更新（登录在连接抽屉中、发起测评为三步流程、首页 Tab 选择器 `[data-home-tab]`、详情技术详情 Tab `[data-tab=tech]`、diff 模块以 ES Module 方式导入）。

### 截图（隔离目录，桌面 1440px + 移动 390px）

截图目录：`/tmp/uiredesign/shots/`

| 页面 | 桌面 | 移动 |
|---|---|---|
| 首页（历史测评批次 Tab） | `01-home-1440.png` | `01-home-390.png` |
| 平台连接抽屉 | `02-connector-drawer-1440.png` | `02-connector-drawer-390.png` |
| 分步发起测评 · 步骤 1/2/3 | `03-wizard-step1-1440.png` / `04-wizard-step2-1440.png` / `05-wizard-step3-1440.png` | `03-wizard-step1-390.png` / `04-wizard-step2-390.png` / `05-wizard-step3-390.png` |
| 题库与参考集 | `06-assets-1440.png` | `06-assets-390.png` |
| 批次概览 | `07-run-overview-1440.png` | `07-run-overview-390.png` |
| 题目详情（核验结论） | `08-case-detail-1440.png` | `08-case-detail-390.png` |
| 题目详情（技术详情 Tab） | `09-case-tech-1440.png` | `09-case-tech-390.png` |

肉眼检查结论：各页均无横向溢出（`documentElement.scrollWidth === innerWidth` 全部为 0）、表格在 `.table-scroll` 内横向滚动而非裁切页面、表头与状态胶囊不竖排折行、Toast 与抽屉/分步流程展示正常；截图脚本期间浏览器控制台 0 报错。

---

## 四、遗留说明

1. **分支基线**：改造在一个落后 `main` 20 个提交的旧 worktree 分支上开始，已先快进到 `main` 当前提交 `8161e02`（包含四模式前端与 `ui_login.cjs`），再在其上做改造；未修改 `main`，未推送远程。
2. **双智能体导出**：离线 HTML 双智能体报告仍使用「双边完成率」这一双智能体专属指标名（与测试断言一致），SPA 双智能体卡使用统一后的「作答完成率」；二者含义一致、口径说明均在报告方法区。
3. **`exporter.py`（Excel）**：本次只同步了离线 HTML 导出文案；Excel 导出的列名（如「准确率」「可评估率」）未在本轮同步（不影响导出测试与验收）。
4. **README 口径表**：README 中的旧口径说明未在本次同步范围内（非 UI 展示层）。
5. **`report.css`**：离线导出样式表未做 Token 化/断点收敛改造（不属于 `styles.css` 范围，导出测试仍全绿）。
