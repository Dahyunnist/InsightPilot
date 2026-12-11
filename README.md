# InsightPilot

本地、只读的零售分析 Agent 原型。支持退款指标、campaign 归因与合成营销净 ROI；要求明确日历日期。

电商退款率与营销 ROI 是财务决策指标，必须固定分子、分母、日期窗和数据版本，结果还要能复核。自由 Text-to-SQL 会让退款订单率与退款金额率口径混淆，也可能跨租户读数、泄露 PII 或执行写操作；临时拼出的 SQL 难以稳定审计和重放。InsightPilot 因此只让模型选择登记指标和维度，再由模板编译 SQL；SQLGlot AST 白名单、SQLite 只读授权、2 秒超时和 250,000 条 SQLite 虚拟机指令预算共同拦截越权与超耗。固定全年 campaign attribution 模板单独限 1,000,000 步，仍受 2 秒超时约束。50,000 单均为固定种子的合成订单，不是客户数据或生产效果证明。

## 启动

需要 Python 3.11+。SQL 策略使用 SQLGlot。模型驱动的评测与 CLI 需要根目录 `.env`，包含 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`；可选 `LLM_TIMEOUT_SECONDS`、`LLM_MAX_COMPLETION_TOKENS`。`.env` 已加入忽略列表，不应提交密钥。

首次配置可复制 `.env.example` 为 `.env` 并填写模型服务配置。`.env.example` 只含空白占位值。

IP-3 Compose HTTP 验收需 Docker Engine、Docker Compose v2 和包索引网络。PowerShell 脚本以 UTF-8 BOM 保存，兼容 Windows PowerShell 5.1。运行 `scripts/run_ip3_compose.ps1` 会先检查 daemon、Compose 配置和独立项目是否已有容器；本地已有 `python:3.12-slim` 时使用该缓存构建，缺少时才拉取基础镜像。随后等待健康检查、运行 HTTP/只读查询探针，最后只清理本脚本的容器与网络，不删卷。成功或失败后都可重跑；已有同项目容器时脚本停止以免覆盖。

需要验证 PostgreSQL/RLS 时，在 Windows PowerShell 运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/run_ip1_rls.ps1 -Execute -ConfirmDatabaseCreation
```

该 runner 只接受绑定到 `127.0.0.1:55432` 的合成 PostgreSQL，拒绝已有测试容器，使用临时数据库盘，验证结束后停止服务但不删卷。Docker daemon 无法访问时不会创建数据库；把验证记录为 pending，待 Docker Desktop 可用后重跑。IP-3 HTTP 冒烟验证健康检查和只读查询，不代表容器性能测量。

只验证本地 API 和固定 S0 数据查询时，无需 `.env` 或模型服务。离线冒烟脚本会临时生成固定数据，启动本机 API，检查健康状态，并将查询答案与独立 SQL 结果比较：

```text
.\.venv\Scripts\python.exe scripts/smoke_local.py
```

```text
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe data/seed.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m insightpilot.evaluate --output reports
.\.venv\Scripts\python.exe -m insightpilot.cli "2026-10-05 到 2026-10-11 华东金额退款率是多少？"
.\.venv\Scripts\python.exe -m insightpilot.cli "2026-10-05 到 2026-10-11 各品类批准退款金额贡献度是多少？"
```

回答带指标公式、日期区间、数据版本、参数化 SQL、结果行和独立汇总复核。所有 SQL 来自本地模板；模型只抽取结构化计划。SQLGlot AST 白名单、SQLite authorizer、只读 URI、`query_only`、2 秒执行上限、250,000 条 SQLite 虚拟机指令预算与 100 行上限共同约束查询。固定全年 campaign attribution 模板单独限 1,000,000 步，仍受 2 秒上限约束。兼容历史多域数据和小型 S7 夹具时保留 20 倍扫描额度；新的 50,000 单 S4 v3 基准仍使用 250,000 步。

当前会澄清相对日期、模糊退款率和多指标问题；会拒绝写请求与个人信息请求。固定数据只有 30 单和 32 条退款，不能代表真实企业数据。扫描预算按 SQLite 虚拟机指令计，不是物理磁盘字节数。

API 绑定 `127.0.0.1:8000`，提供 `POST /analysis`、`GET /runs/{id}`、`POST /runs/{id}/cancel`、`GET /health`。MCP 使用独立 loopback 端口 `127.0.0.1:8001/mcp`，暴露分析工具和指标/契约资源。API 与 MCP 按检索到的指标检查 `refund:read` 或 `marketing:read` scope。配置 `INSIGHTPILOT_API_TOKEN`、`INSIGHTPILOT_API_SCOPES=refund:read,refund:cancel,marketing:read`，可选 `INSIGHTPILOT_API_REGION=华东`。未配置 token 时仅供本机 loopback 开发；不要改成公网监听。

运行记录持久化到 `data/insightpilot-runs.sqlite`，保留 90 天，可用 `INSIGHTPILOT_RUN_RETENTION_DAYS` 调整。记录保存问题哈希、常见手机号/邮箱/身份证的脱敏文本，以及结果中的指标版本、SQL、参数、数据版本和复核证据；不保存原始问题。重启时未完成任务标记为 `interrupted`。进程内并发默认上限 8，SQL 执行可取消；模型 HTTP 请求只受 `LLM_TIMEOUT_SECONDS` 限制，取消会在模型返回后生效。

2026-12-09 Codex 宿主在 Linux 容器、`--network none` 下复验 `tests.test_s6_runtime`，14 tests 在 1.507 秒内通过，含 marketing scope API 测试。证据绑定 checkout `a96a15e`、镜像 `insightpilot-ip3-compose-api-probe:latest`（digest `sha256:87b8a70ce79171b0641fc69dead4f04d0e65a6f76143d7968361d8fc35b756de`）；完整命令见 [S6 学习记录](docs/learning/stage-S6.md)。测试使用合成 SQLite 与进程内 TestClient，不是宿主 TCP、PostgreSQL 或生产认证验收。Windows Python 3.14.5 的 TestClient 运行仍卡在 Proactor `socketpair` 初始化；最小 asyncio 复现相同阻塞。

API 与 MCP 服务需在两个终端分别启动：

```text
.\.venv\Scripts\python.exe -m insightpilot.api_server
```

```text
.\.venv\Scripts\python.exe -m insightpilot.mcp_server
```

## S4 黄金集评测

S4 的 16/16 是历史结果：12 次正常回答调用模型；2 次澄清与 2 次拒绝由确定性 guard 处理。旧简历和演示文本曾把 16 次都写成正常回答，本次已更正。

`evals/cases.jsonl` 固定 12 个正常分析、2 个澄清和 2 个拒绝用例。运行上方评测命令会逐条调用 `.env` 配置的模型，并生成 `reports/evaluation-raw.jsonl`、`reports/retrieval-ablation-raw.jsonl`、`reports/evaluation-summary.json`。原始结果包含 SQL 与查询证据；只在本地保存，不应上传客户数据或密钥。当前结果见 [评测报告](reports/evaluation.md)。演示流程和简历描述见 [五分钟演示](docs/demo.md) 与 [简历要点](docs/resume-bullets.md)。

本项目面向电商财务分析，不接受自由 Text-to-SQL。模型只选择受版本约束的指标、时间和维度；SQL 由模板编译，并经过只读策略、字段权限、执行预算和独立结果复核。自由生成 SQL 会扩大注入、越权读取、PII 暴露和口径漂移风险，也让结果难以审计复现。无法映射到已批准口径的问题应澄清或拒绝，不应临时拼接 SQL。

## S5 版本化语义目录

各指标现在提供定义版本、生效日、粒度、来源表与字段血缘、适用维度、访问范围和来源文档。MCP `metrics://refund-catalog` 返回同一版本化目录。规划器把检索到的指标元数据按需注入；执行前校验维度符合该指标语义契约。未定义的 `refund_event_rate` 保持禁用，模糊“退款率”继续澄清。API/MCP 的 Bearer scope 与地区约束见 S6。

IP-2 增加目录 v2 的分子/分母、业务域、时区与 freshness 元数据，以及合成营销 ROI 指标。运行 `python -m data.multidomain_seed` 生成 `data/insightpilot-multidomain.sqlite`；ROI 公式、费用事件去重、退款撤销、UTC 边界和未归因口径见 [多域数据契约](docs/enterprise-data-contract.md)。`python -m data.build_marketing_roi_holdout` 冻结开发/测试题与独立 gold。当前这些小集合用于离线口径回归，不是模型能力估计。

### 声明式语义配置与缓存

`config/semantic_model.yaml` 是受严格校验的 JSON 子集 YAML，集中声明表字段白名单、必需 schema、已批准 join、地区别名、指标结果单位和查询模板。加载器返回独立副本；Agent 与规划器也会复制并重验注入配置。SQLite 在引擎创建时按 `data_meta.data_version` 校验当前可用指标的表与 lineage 字段；API startup 以只读 reader 角色校验 PostgreSQL schema，其他入口在首次租户只读事务中校验。schema 不符会在服务接收查询前失败。`refund_amount_by_status`、`approved_refund_event_amount`、`approved_refund_amount`、`approved_refund_amount_rate`、`approved_refund_amount_contribution`、`approved_refund_order_counts`、`approved_refund_cohort_summary`、`approved_refund_order_rate` 和 `approved_refund_campaign_attribution` 现使用受限 YAML 声明式 AST；11/11 指标均由 `config/semantic_model.yaml` 提供受校验模板：9 个使用声明式 AST，`inventory_turnover` 与 `marketing_net_roi` 使用逐项审阅的静态 SQL 维度变体。静态 SQL 保留字段、表、函数和只读 AST 校验；默认 AST 上限仍为 500，审阅模板最多 600。AST 支持白名单 JOIN、绑定过滤、受控 UTC 日/月维度、空值策略、多列聚合（含 COUNT DISTINCT）、订单粒度 rollup、加权 SUM 和总量份额；退款金额率按订单先聚合，避免多退款重复计入实付金额；贡献率和活动归因按全组金额归一，缺失 attribution 进入“未归因”组。声明式结果由 SQLite 只读源行 Python oracle 独立校验；PostgreSQL 仅在其 tenant 数据版本/指纹匹配 SQLite 参考库时通过同一 oracle，否则 fail closed。

2026-12-09 宿主报告验证了 `inventory_turnover` YAML SQL 变体及非 reviewed SQL 的 `refund_amount_by_status` 声明式 JOIN；两个合成 tenant 的 SQLite/PostgreSQL 结果严格匹配独立 Python oracle。JOIN r1 绑定 source SHA `6269a8d`，工作树 dirty。r2 在提交 `144d5ef` 后加入 orders/refunds RLS 负例。r3 修复 PowerShell Docker 前置检查：不再把原生 stderr 重定向到 `$null`，并把 runner SHA 写入报告。r3 绑定 source SHA `144d5ef`、verifier SHA `1fd6d82f9a66145d3c2c42bd4dc041e11d7699c5800b136579826380acb2cb29`；runner SHA 见报告。跨租户和缺 tenant context 的订单/退款可见计数均为 0；JOIN 与独立 oracle 严格相等。随机 Compose 项目清理后容器/网络为 0，未删卷。见 [声明式 JOIN r3 parity](reports/ip1-semantic-join-postgres-host-2026-12-09-r3.json) 和 [清理报告](reports/ip1-semantic-join-postgres-host-2026-12-09-r3.cleanup.json)。另有 `marketing_net_roi` 审阅 SQL parity，见下方报告。结果只适用于微型合成 fixture，不证明完整业务指标、生产数据或性能。2026-12-08 报告绑定迁移前模型哈希，仅留作历史记录。图表单位由指标合同驱动；混合单位结果不生成单值图表。添加配置不能绕过 schema、字段血缘、SQL AST 或结果复核门控。

`SemanticPlanCache` 按规范化问题、租户、scope、授权地区、数据版本/指纹和目录版本隔离，带 TTL 与容量上限。缓存命中仍重新检查权限、编译并执行只读 SQL。可通过 `INSIGHTPILOT_TRACE_JSONL` 输出固定字段审计记录：`trace_id`、受限的 `user_role`、`matched_metric`、`compiled_sql_hash`、`cache_hit`、`row_count`、`latency_ms`；不写问题、SQL 原文或结果。

提交 `3a72914` 后再次运行 PostgreSQL 合成 parity：`inventory_turnover`、`marketing_net_roi` 与 `refund_amount_by_status` 均与对应 SQLite/独立 oracle 严格匹配；orders/refunds RLS、只读角色和隔离清理通过。报告绑定该 source SHA 且 `source_worktree_dirty=true`，不代表干净工作树构建；模型调用为 0，两个合成 tenant。PostgreSQL schema 只在合成 fixture 验证，未在生产数据库验收；该报告不证明性能或生产结论。见 [r4 parity](reports/ip1-semantic-join-postgres-host-2026-12-09-r4.json) 与 [r4 cleanup](reports/ip1-semantic-join-postgres-host-2026-12-09-r4.cleanup.json)。

S4 v3 语义缓存 r16 于 2026-12-09 按当前语义配置重跑 30 道冻结合成题，冷/热各 30/30；报告绑定 blind、gold、50,000 单数据库、数据指纹、evaluator、agent、验证器、SQL 编译器、查询引擎、执行器与语义配置的 SHA-256，以及脱敏审计哈希。冷态规划器调用 23 次，热态 8 次；15 个已回答用例全部命中缓存。r16 单次本机 P95 为 39.537/39.933 ms；单次样本不证明稳定延迟收益。r16 通过。报告明确 0 模型调用、观测模型成本 USD 0、成本节省未测量；这是 RulePlanner/SQLite 确定性回归，不是模型盲测或生产性能测试。旧 r2-r15 报告均保留；r16 报告与脱敏审计见[语义缓存 r16 报告](docs/learning/s4-v3-semantic-cache-2026-12-09-r16.json)及[审计记录](docs/learning/s4-v3-semantic-cache-2026-12-09-r16.audit.jsonl)。IP-2 当前目录审计记录 11 个指标、0 次模型调用，见[IP-2 目录审计 r6](docs/learning/ip2-metric-catalog-audit-2026-12-09-r6.json)。

新增 S4 v3 真实模型冷/热配对 runner：同一 Agent、相同 30 道冻结合成题和权限/数据范围，先冷运行再热重放；checkpoint 可恢复冷态计划，报告按真实 token usage 估算成本节省，缺失 usage 时不伪报节省。计划绑定模型、冻结数据和 ledger/source 哈希，不含题目或 gold；必须显式设置 `LLM_MODEL`，授权 ID 必须等于计划 SHA。离线 runner/cache 聚焦套件 **25 passed、9 subtests passed**。当前仅生成零网络计划：SHA-256 `e45f0fb7995e65c398469588a6a3aefea4761ad8a3f4d22fd832feed9bfb98e2`，模型 `deepseek-v4-flash`，30 题×2 轮、最多 120 请求、reserve `$0.28224`、project cap `$15`、inference_calls=0。真实冷/热模型效果与成本节省仍未测；执行前还需新鲜 provider balance 和 ledger 证据，并批准该精确 SHA。

## S7 企业合成基准与归因

原 S0 固定夹具保持不变。新增 `data/enterprise_seed.py` 生成确定性 50,000 单、约 10,000 笔退款的扩展库，含 4 地区、4 渠道、6 品类、客户分层、20 活动、多触点权重、迟到入库退款和约 1% 缺失归因。运行 `python -m data.enterprise_seed` 后，以 `INSIGHTPILOT_DATABASE_PATH=data/insightpilot-enterprise.sqlite` 切换数据。`data.enterprise_seed.quality_report()` 输出 orphan、超额退款、权重错误、迟到行和归因覆盖率。新活动归因需 enterprise 数据版本；S0 上会澄清，不会发 SQL。表粒度和字段约束见 [enterprise 数据契约](docs/enterprise-data-contract.md)。

新增 `region`、`month_utc` 分组和带权多触点活动归因；组级复核用单独查询路径逐组核对。回答还带确定性 `visualization` 规范，可由 API/MCP 客户端渲染为月趋势线或分类柱图。

历史 `evals/enterprise-blind-v1.jsonl` 只有 3 道题，结果保留供审计，不作为泛化证据。S10 新增 11 道未运行过模型的 `enterprise-blind-v2`，gold 由独立 Python 逻辑生成，题集 manifest 记录哈希和精确题泄漏检查。评测报告与边界见 [S10 学习记录](docs/learning/stage-S10.md)。

2026-12 新增 S4 v3 本地确定性回归：冻结 30 道合成题（15 道数值、8 道澄清、7 道拒答），数值题用独立只读 SQL oracle；50,000 单样本上当前结果 30/30，数值口径 15/15。2026-12-01 单次历史 P95 为 17.71 ms、单题最高 171,000 VM 步；最新五轮实测和源码绑定见 [r3 报告](reports/s4-v3-rule-repeatability-2026-12-02-r3.json)。硬上限 250,000 步、超时 2 秒。结果是 RulePlanner 与 SQLite 的合成基准，不是模型准确率、盲测或生产性能。题目与哈希见 [S4 v3 manifest](evals/s4-v3-30-manifest.json)，逐题结果见 [S4 v3 报告](docs/learning/s4-v3-rule-report-2026-12-01.json)。

S11 对 v2 每题运行三轮真实模型评测；原始 21/33 结果、逐题波动、bootstrap 区间、token 与延迟分布见 [重复评测报告](reports/enterprise-v2/evaluation.md)。事后审计发现三道题的日期早于指标生效日，原始 gold/分数保留并明确标为无效口径样本；v2 不再作盲 holdout。

S12 根据 v2 暴露的问题修复生效日期校验、地区字面值规范化和注入拦截。API/MCP 认证失败、脱敏审计、并发拒绝、取消和独立进程重启恢复均有自动化证据。新固定路径测试见 [S12 学习记录](docs/learning/stage-S12.md)；v2 已暴露，不用它声称修复后模型泛化。

S13 已冻结修复后 v3 holdout：11 题，4 道需数值回答，均核对指标生效日期；独立 Python gold、数据指纹与题目哈希见 [v3 manifest](evals/enterprise-holdout-manifest-v3.json)。冻结与静态验证记录见 [S13 学习记录](docs/learning/stage-S13.md)。模型运行在冻结提交之后进行。

S14 v3 三轮结果为 33/33，含 12 次正确数值模型回答；题目级 Wilson 区间与小样本边界、两组消融和 24 次实际模型调用记录见 [v3 评测报告](reports/enterprise-v3/evaluation.md)。这只支持当前合成 holdout，不支持客户总体泛化、生产竞争力或 Agentic-RL。

当前统一基准为 v4：30 道独立合成题、16 道数值回答、13 道确定性 guard、1 道模型澄清；独立 Python gold、同题规则基线和真实模型逐题结果见 [当前评测](reports/current-benchmark/evaluation.md)。评分漏洞与 v4 复盘见 [S15 学习记录](docs/learning/stage-S15.md)，启动与无模型复现见 [快速启动](docs/quickstart-evaluation.md)。S4、v2、v3 保留为历史记录，不与 v4 混算。

## S8 轨迹与奖励

每次分析记录六个确定性阶段的状态，不保存问题或模型思维链。企业评测按独立 gold 计算指标、维度、数值和复核奖励；该分数用于诊断，不代表强化学习。设计与边界见 [S8 学习记录](docs/learning/stage-S8.md)。

## S9 冻结集策略实验

运行 `.venv/Scripts/python -m insightpilot.strategy_experiment`，从配对消融估计检索动作奖励，用 B03 冻结评估。当前训练偏向语义检索，但冻结集没有胜过固定检索基线；不支持 Agentic-RL 声明。详见 [S9 学习记录](docs/learning/stage-S9.md) 和 [策略报告](reports/strategy-experiment.json)。

IP-3 有两次宿主矩阵记录。自动化报告绑定代码提交 `7b35444`：并发 1/5 分别成功 1/1、5/5；并发 20 成功 8/20、预期限流 12/20，未出现 503，P95 分别为 199.494、199.769、222.405 ms。最新复测绑定代码提交 `489d5f6`，状态为用户终端回报：并发 1/5 分别成功 1/1、5/5；并发 20 成功 8/20、12/20 因 `concurrency_limit` 返回 429，未出现 503。P95 分别为 217.501、219.483、297.175 ms；并发 20 的 P95 含 429 响应。该次同时通过取消终态、PostgreSQL 故障恢复、重启恢复和三个专用 Compose 项目清理；26 个请求 ID 均匹配。该次报告由用户终端输出归档，未在本工作树独立复核。2026-12-07 本工作树又独立运行专用 PostgreSQL 服务故障验收：连接终止后连接池恢复；数据库关闭期间 API 仍健康，分析以 502/`database_execution` 持久化失败，同键重放复用原 run ID，planner 未再次调用；数据库恢复后只读请求成功，复用缓存计划。合成 fixture、固定 planner、外部模型调用为 0，容器/网络清理通过、卷保留。详见[PostgreSQL 宿主故障验收](reports/ip3-postgres-service-outage-2026-12-07.json)。所有本机矩阵均不代表生产 SLA 或持续吞吐；并发数据见[自动化矩阵报告](reports/ip3-reliability-matrix-2026-12-02-r5.json)与[最新用户宿主摘要](reports/ip3-reliability-matrix-2026-12-02-r6-user-host.json)。


S4 v3 最新已归档五轮确定性重复基线：每轮 30/30、数值 oracle 15/15；P95（ms）为 21.171, 22.071, 22.794, 22.287, 22.291，评测器源码 SHA-256 为 `4dcef7d286590c049d9c3a00f1cd2bc96600d633e92ee5aef51803305ac8e01f`。每轮执行 15 次只读数值查询；最高采样 VM 步数下界 216,000/250,000，无超时或 VM 预算拦截。这里的零拦截表示五轮样本未超限；超时和 VM 超限拒绝另由 [边界测试](tests/test_query_engine_contract.py) 使用合成夹具验证。固定 50,000 单数据质量核查无孤儿退款、超额批准退款、异常归因权重；498 单无归因是合成数据预设边界。同一合成集重复运行不构成模型能力或生产 SLA 证据。运行 `python scripts/reproduce_s4_v3_rule.py` 可在系统临时目录重建数据并运行五轮，聚合 JSON 输出到 stdout，不读取仓库 `.tmp/`，也不覆盖已提交报告。如需保存结果，`--output` 必须指向新路径；该选项会覆盖已存在文件。详见 [最新五轮聚合报告](reports/s4-v3-rule-repeatability-2026-12-02-r3.json)。


IP-4 S4 v3 真实模型评测已完成：冻结 30 题运行 5 轮，每轮 30 题均评分、26/30 通过；共 56 次请求，峰值单价估算 `$0.0401652`，低于 `$0.3528` 预留。项目硬 cap 已按授权提高到 `$15`；请求最多 150 次，单题最多 2 次调用、每题墙钟 30 秒。仅发送合成题、候选指标和允许指标 ID；gold、数据库行、SQL、查询结果和密钥未出站。汇总见[模型评测报告](reports/s4-v3-model-eval-aggregate-2026-12-03.json)，逐次运行文件仅保存在 `.tmp/`。

复核发现原始 5 轮中的 4 个失败均是规则误把“地区筛选 + 按渠道分组”识别为双分组；不是模型错误。修正规则后，仅复测这 4 道此前零模型调用的冻结题，4/4 通过，实际 4 次请求，最多预留 `$0.018816`，保守费用估算 `$0.009408`。本次是定向回归，不改写原 30 题×5 轮的 26/30；未重跑其余 26 题。报告：[定向复测](reports/s4-v3-region-filter-regression-2026-12-03.json)。

当前证据范围：50,000 单是固定 seed 的合成数据；S4 v3 是独立 30 题安全/预算边界集，五轮模型对照每轮 26/30 通过。现有真实模型检索对照来自另一套 IP-4 冻结 22 题：开启检索 21/22，关闭检索 10/22，42 次请求，峰值估价 `$0.0401622`；只描述该题集。不能把这 22 题当作 S4 v3 的前 22 题，也不能拼成 30 题模型评测。

假设另开 8 题补充评测，现有单题最多 2 次请求、每次最多 4,000 输入 token（按 4,000 bytes 保守折算）和 960 输出 token，最多 16 次；按 DeepSeek Flash 峰价 `$0.30/$1.20` 每百万输入/输出 token，预留上界 `$0.037632`，按 `$1=¥7.5` 保守折算为 `¥0.28224`。价格见[官方定价](https://api-docs.deepseek.com/quick_start/pricing/)；折算假设高于 CFETS 2026-12-02 中间价 6.7079（[来源](https://www.chinamoney.org.cn/english/bmkcpr/index.html?tab=2)）。单题 30 秒上限给出 8 题 240 秒的模型等待界，另有 15 秒余额查询上限；它不构成端到端 10 分钟硬保证。现有 runner 只执行冻结的 30 题×5 轮，未提供 8 题子集模式；预检也没有当前供应商余额，项目账本时间戳未知。因此本轮未发送推理请求，补跑条件未满足；该检索消融证据仍限于上述 22 题。

### IP-4 v13 PostgreSQL parity（2026-12-10）

修复冻结 v13 parity runner 的两处阻断：使用不含库存表的专用 RLS bootstrap；将 PostgreSQL schema 检查改为读取系统目录元数据，避免受限 reader 因列级授权而误报缺字段。宿主复测 22/22 题在两个合成租户均与 SQLite 一致；容器和网络按随机 Compose 项目清理，零模型调用。测试报告：[IP-4 v13 PostgreSQL parity](reports/ip4-v13-postgres-parity-2026-12-10-r7.json)。该结果只证明冻结合成数据的 SQLite/PostgreSQL 确定性 parity，不证明真实模型质量或生产性能。

### YAML 营销指标 PostgreSQL parity（2026-12-09）

`marketing_net_roi` 审阅 SQL 在两个独立合成租户上与 SQLite 结果逐行一致，并匹配独立 Python oracle；RLS 探针确认无跨租户活动或费用行，缺租户上下文时无行可见。专用 PostgreSQL 容器和网络已清理，临时卷未删除。复现报告：[营销 ROI PostgreSQL parity](reports/ip1-marketing-net-roi-postgres-host-2026-12-09.json)。测试范围是小型合成 fixture，不表示生产数据、性能或泛化结果。
