# 智能体数值准确性测评

本地测评页面：批量执行黄金集中的确定数值题，实时调用智能体与 SQL，再由配置在 `settings.toml` 的 OpenAI-compatible 评估 LLM 对「题目契约 + 智能体原文 + SQL 基准」做结构化评估。

结果对比由 **单一的 LLM 评估链路** 完成：正常数值题只产生一套自动结论，人工平反覆盖自动总体结论。

- 题目通过率：智能体已生成结果题数 / 计划测评题数（分母为开跑即固定的选题清单，不随完成数增长）
- 准确率：`final_verdict=QUALIFIED` 题数 / 可评估题数（部分作答不计入分子）
- 可评估率：有有效 LLM 结论或已人工平反的题数 / 已完成题数
- 专题通过率：`CX` / `LS` / `DMA` / `JL` / `BJ` 五类前缀的合格率（`metrics.category_pass_rate`）
- 七维一致率：期间 / 范围 / 粒度 / 字段 / 行覆盖 / 数值 / 单位口径，按题计数，UNKNOWN 与 NA 不进分母

## 评估链路

    智能体调用 ─┐
                ├─> 原始证据落盘 ─> 构建 LLM 证据包 ─> LLM 严格 JSON 评估
    SQL 查询 ───┘                                      │
                                                       v
                                      Schema 校验 + 数值容差复核
                                                       │
                                                       v
                                      llm_evaluation.json 持久化
                                          ├─> 详情页结果对比
                                          └─> 批次指标聚合

- 智能体调用失败、SQL 失败、水位变化、非数值题：不调用 LLM，直接标记无法评估 / 不评分。
- LLM 调用失败、返回非法 JSON、证据包超过上限：保存 `UNEVALUABLE` 与对应问题码。
- 详情页 GET、批次 GET 和指标聚合只读取持久化结果，不会触发 LLM 网络请求。
- 程序只做结构校验、数值容差复核、持久化和聚合，不产生第二套规则比较结论。

题目总体结论：`QUALIFIED`（合格）/ `PARTIAL`（部分作答）/ `UNQUALIFIED`（不合格）/ `UNEVALUABLE`（无法评估）。
固定诊断维度：`period`、`scope`、`grain`、`field_coverage`、`row_coverage`、`numeric_accuracy`、`unit_caliber`。
主要问题码优先级：`PERIOD_MISMATCH > SCOPE_MISMATCH > GRAIN_MISMATCH > CALIBER_MISMATCH > UNIT_MISMATCH > MISSING_FIELD > MISSING_ROW > WRONG_VALUE > CONTRADICTORY_TEXT`。

## 配置

部署配置填写在私有的 `config/settings.toml` 中。 [完整配置示例](config/settings.example.toml)

| 配置 | 用途 |
|---|---|
| `[app]`、`[paths]`、`[watermark]` | 服务地址、运行目录和数据水位检查 |
| `[database]`、`[evaluator_llm]` | 只读数据库和评估模型的服务凭证 |
| `[platform]` | 业务平台请求超时、重试和代理 |
| `[agent]` | `platform.enabled = false` 时使用的普通 HTTP 智能体接口 |

业务平台启用后，测评人员在首页填写被授权账号、密码和图形验证码。密码不写入配置或批次数据；`platform.persist_login = true`（默认）时，业务平台会话凭证保存在 `runtime/workbench_login.json`（权限 600），服务重启或浏览器丢失测评 Cookie 后自动恢复，直到平台会话过期。设为 `false` 则只保存在进程内存。 [真实接口接入使用说明](docs/真实接口接入使用说明.md#连接业务平台)

## 启动

### 1. 首次准备

```bat
cd /d <本项目目录>
python -m pip install -r requirements.txt
if not exist config\settings.toml copy config\settings.example.toml config\settings.toml
```

**data 目录单独私发**（不入 git）：拉取代码后，把私发的 `data` 文件夹整个放回 `<本项目目录>\data`（标准集文件均直接位于 `data\golden\`），再启动服务。没有 data 也能启动服务、浏览目录（健康检查显示 `golden: missing`）。

### 2. 启动服务

```bat
python start.py
```

或双击 `start_eval.bat`（自动优先用 `.venv` 里的 Python）。浏览器会自动打开 `http://127.0.0.1:8765/`；端口、运行时目录都在 `settings.toml` 里改。

### 3. 健康检查

`GET /api/health` 返回黄金集、存储、数据库、智能体与评估 LLM 状态：

- `evaluator_llm = configured`：`enabled=true` 且 `base_url`、`model`、`api_key` 齐全
- `evaluator_llm = disabled`：`enabled=false`
- `evaluator_llm = not_configured`：缺少必要配置

健康检查只判断配置完整性，不调用模型，不返回密钥。

### 4. 停止

终端 `Ctrl+C`（或直接关窗口）。所有数据只落在本地 `runtime\`，数据库全程只读（仅 SELECT），不会写业务库。

## 操作说明

### 1. 首页：新建测评

打开 `http://127.0.0.1:8765/`，在首页填写被授权的业务平台账号、密码和图形验证码。登录后点 **「新建测试会话」**，测评平台会直接在工作台的 **任务** 区创建一个任务，再点 **「新建测评」** 选择题目。业务会话 ID 在首题发送后生成，后续题目继续使用该会话。切换账号时点 **「切换账号」** 后重新登录。

首问的模型代码由业务平台当前智能体模板动态读取。模板以后切换模型时，不需要再修改本地配置或重新粘贴 cURL。

每个测试会话对应工作台任务区中的一个独立任务，不会创建或选择项目空间。停留在业务工作台任务列表时，需要刷新页面才能看到测评平台刚创建的任务；自动测评进行中请保持同一会话页面关闭。历史项目空间和任务原样保留。

| 配置项 | 说明 |
|---|---|
| 题目范围 | 仅实时模式出现：顺序 10 题 / 随机 10 题 / 业务核对题 / 每类 2 题（10 题）/ 每类随机 5 题（25 题）/ 指定题号 / 全部。「每类 2 题」按黄金集顺序对 5 个场景大类各取前 2 题；「每类随机 5 题」每类随机抽 5 题，每次运行不同 |
| 指定题号 | 范围选「指定题号」时填写，逗号分隔，如 `CX-001, LS-001, DMA-001` |
| 自定义题目（临时题） | 范围选「自定义题目」时，一行一题粘贴任意问题。题面能精确命中黄金题的沿用原题契约；命中不了的统一套用黄金集末尾占位题 `TMP-000` 的 SQL 基准（固定 `-999999`），评估照常跑，结论必然不合格。占位题不参与任何自动选题范围 |
| 智能体输出报告（10 题） | 覆盖明确地区与月份、最近已发布一期、省略地区、缺少条件的简短请求、周数据可用性和格式导出。HTML 导出自动带上前置专项，两题在同一会话中相邻执行。 |
| 基准时间 | 固定用当前时间（不可传历史时钟） |
| 智能体名称 | 批次标注，默认 `water-loss-agent` |

点「开始」即后台执行，页面可关闭，稍后在首页批次列表点开查看。每题几十秒（视智能体、SQL 与 LLM 耗时）。

接口方式建批：`POST /api/runs`。

报告评测按正文、组织、业务期间和交付格式逐项核验。数据可用性题接受明确说明目标范围和期间的缺数回复。省略组织和期间的简短请求检验智能体第一轮如何运用已有上下文或澄清。平台返回的结构化文件记录用于交付判断，正文缺失或文件需要打开确认时可在题目详情进入工作台复核。报告批次显示请求完成率、报告合格率和逐项证据，并使用同一套批次导出入口。独立业务基准用于另行核对报告中的指标真值。

**实时模式专属**：同一业务平台会话内题目按顺序执行；批次结束或中断后，回首页点 **「确认网页任务已结束，解除暂停」** 才能开下一批（防止同会话并发作答）。

### 2. 概览页 `/runs/{run_id}`

- 顶部指标卡：**题目通过率 / 准确率 / 可评估率**，下方是状态分布（合格 / 部分作答 / 不合格 / 无法评估）
- **问题定位**：七维一致率紧凑条 + 前三个主要问题（`primary_issue_distribution`，按题去重），用于回答「准确率低在哪里」
- 批次运行中会显示实时进度面板（已完成题数、当前题目），刷新页面即可跟进
- 「题目结果」表支持按题号/问题关键词搜索、按状态和结果类型（统计值/明细）筛选，并展示每题的主要问题短标签；点题号进入详情页
- 右上角 **导出 JSON / 导出 Excel / 离线 HTML**

历史批次若没有 `llm_evaluation.json`，对应题目显示「无法评估 / 尚无 LLM 评估」。

### 3. 题目详情页 `/runs/{run_id}/cases/{case_id}`

上半部分左右对照：**智能体返回结果** vs **SQL 真实结果**（原文直出，Markdown 表格照常渲染）。下方四个页签：

| 页签 | 内容 |
|---|---|
| 结果对比 | 唯一的 LLM 结论：一行总体结论（结论标签、置信度、summary）+ 七个固定维度（状态与短原因）+ 差异表（问题类型、位置/字段、智能体值、SQL 值、说明）+ 底部元信息（模型 · prompt_version · 评估时间 · 耗时）。无评估时只显示「本题尚无 LLM 评估结果」 |
| 智能体请求与返回 | 原始请求/返回报文 |
| SQL 查询 | 查询摘要与完整 SQL；「只读补查」可修改绑定参数重新查询（模板只读，补查结果仅作参考、不改原评分） |
| 执行记录 | 智能体运行概览和执行时间轴。时间轴按顺序展示推理摘要、叙述、调用时刻、命令、参数、结果与调用耗时。数值题还展示 SQL 查询与核验记录 |

导出的离线 HTML 中，展开题目的「执行过程」即可查看同一份时间轴。 [报告内容与数据口径](docs/report-design.md)

### 4. 人工平反

详情页右上角有四个平反按钮：**合格 / 部分作答 / 不合格 / 无法评估**。点选即覆盖自动判定（按钮显示已覆盖样式），再点回自动判定值即撤销。平反后概览页的准确率、可评估率与专题通过率随之更新，`manual_verdict` 落库保留；七维一致率和问题分布保留 LLM 原始诊断，不因总体平反被擦除。

### 5. 失败处理

- LLM 调用失败：单题 `UNEVALUABLE`，问题码 `LLM_CALL_FAILED`，保存脱敏错误类型与重试次数，不影响后续题目。
- LLM 返回非法结构：按配置有限重试，最终保存 `LLM_RESPONSE_INVALID`；原始响应只保存在受控的 `llm_evaluation.json` 中，页面不渲染原始响应。
- 输入过大：证据包不静默截断 SQL 行，超过 `max_input_chars` 时保存 `LLM_INPUT_TOO_LARGE`。
- 低置信度：`confidence < min_confidence` 转为 `UNEVALUABLE`，`needs_human_review=true`，页面提示需要人工复核。

### 6. 安全

- `settings.toml` 与 `runtime/workbench_login.json` 必须保持在 `.gitignore`；日志、API、健康检查均不输出密码、api_key、token、Cookie、Authorization。
- 智能体回答和 SQL 文本均视为不可信输入；发送给外部 LLM 的只有评估必要字段，不发送数据库连接信息、执行 SQL 文本和请求头。
- 前端渲染 summary / reason / evidence / explanation 前统一 `escapeHtml`。

## 黄金集数据

标准集只有一套，评测只读 `data/golden/`：`golden_dataset.json`（题面/SQL/容差/标准值）、`漏损问答黄金测评集.xlsx`（同内容表格）、`黄金测评集_问答打印.md`（阅读稿）。

平台「业务核对题」筛选读取 `golden_dataset.json` 每题的 `business_verified` 标记。

### 标准集构建

构建代码内置于本项目 `golden_builder/`。在项目根目录执行：

```bash
python -m golden_builder.runner                         # 基准日 = 今天，跑全量并覆盖标准集
python -m golden_builder.runner --base-date 2026-08-17  # 指定基准日（如业务核对快照）
python -m golden_builder.runner --compile-only          # 只编译契约，不连库
```

数据库凭据读 `config/settings.toml` 的 `[database]`。详见 `golden_builder/README.md`。

## 测试

```bat
python -m pytest tests -v
```

UI 冒烟脚本 `tests/ui_sql_recheck.cjs` 需要本机 Chrome、Node Playwright、服务运行在 `http://127.0.0.1:8765`，并设置 `LIVE_SMOKE_RUN=<批次号>`。

离线报告冒烟检查使用本机 Chrome 和 Node Playwright。传入一份含题目结果的导出文件即可检查筛选、展开、移动端布局与打印。

```bash
node tests/ui_export_report.cjs path/to/report.html
```

## Windows 分发

```powershell
.\package.ps1
```

将 `dist/agent-accuracy-evaluator` 拷到同事电脑，填写本地 `settings.toml` 后运行 `start_eval.bat`。

分发包不应包含 `.env`、数据库密码、智能体/评估模型密钥和 `runtime/` 历史运行数据。
