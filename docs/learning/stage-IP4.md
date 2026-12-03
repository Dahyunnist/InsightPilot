# IP-4：跨业务域冻结评测与双后端回归

## 交付

- 冻结 12 道全新合成题：退款 6 道、营销 ROI 6 道；可回答题与拒答/澄清题各 6 道。
- `evals/ip4-blind-v1.jsonl` 只含题目 ID 与问题文本。评测 Agent 只收到 blind 问题；gold 在独立评分器中加载，不进入 planner 或 Agent 请求。
- `evals/ip4-gold-v1.jsonl` 由独立 Python 源行/事件账本生成。所有数值结果都与编译后的只读 SQLite SQL 逐组交叉核对。
- manifest 固定数据版本、seed、快照、数据 fingerprint、blind/gold SHA-256，并记录与历史 eval 的规范化问题重叠数为 0。
- `insightpilot.ip4_evaluate` 对同一冻结集运行 SQLite + `RulePlanner`，输出总分、业务域分数、Wilson 95% 区间、题目 bootstrap 区间、题级失败及拒答指标。
- PostgreSQL 实测脚本在 PostgreSQL 16 上导入两个租户的完整合成数据，按 SQLGlot 生成的 PostgreSQL SQL 执行 6 道可回答题；检查两个租户的结果、无 tenant 上下文 fail-closed、DML 拒绝和 statement timeout 后恢复。

## 离线 SQLite 结果

运行日期：2026-10-23。没有调用模型；账本未改动，模型调用 0，估算费用 $0。

| 业务域 | 通过 | 题数 | 严格准确率 | Wilson 95% 区间 |
| --- | ---: | ---: | ---: | --- |
| 退款 | 6 | 6 | 100% | 60.97%–100% |
| 营销 ROI | 6 | 6 | 100% | 60.97%–100% |
| 合计 | 12 | 12 | 100% | 75.75%–100% |

规则基线可回答题通过 6/6。三道预期拒答题全部正确拒答；可回答题错误拒答 0；拒答题被错误接受 0；不支持的营销地区请求被接受 0。所有数值题的独立核验通过。

题目经过业务域分层抽样，数量小且是合成固定集。区间仅说明本集的不确定性，不能推断生产准确率。规则基线不是模型评测，不能替代之后的真实模型盲测。

## PostgreSQL 实测

本机 Docker CLI 初始受 workspace 沙箱限制，访问 `docker_engine` 命名管道返回 permission denied。授权的只读检查通过后确认 Docker 29.1.3 可用，已有 `postgres:16-alpine` 镜像；以 tmpfs 启动一次性 PostgreSQL 16.15 容器完成测试。

应用层接好后，`scripts/verify_ip4_postgres.py` 经 FastAPI → InsightPilot → psycopg `PostgresQueryEngine` 执行完整 12 题。tenant-a 和 tenant-b 各 12/12 通过；每租户退款 6/6、营销 ROI 6/6。R03 退款归因 JOIN 与 M01 ROI JOIN 在两租户都匹配独立 Python gold 和 SQLite verifier。PG/SQLite data version 与 fingerprint 一致。三题预期拒答全部正确；错误拒答 0、错误接受 0、不支持地区被接受 0。

另实测缺 tenant 被拒、应用只读角色 DELETE 被拒、50 ms `statement_timeout` 后可继续查询，以及 max_size=1 连接池以 200 ms checkout timeout 拒绝超额借用、释放连接后恢复。完整结果见 `reports/ip4-postgres-verification.json`。此前 psql-only 结果保存在 `reports/ip4-postgres-psql-verification.json`。

## 成本上界预核算

现有模型成本账本 `reports/model-experiment-cost-ledger.json` 显示 $4.00 总上限尚余 $3.72695595；本阶段未发模型请求。若未来对 12 题各做最多 2 次请求，按每次最多 2,000 输入 token、1,024 输出 token，并采用账本的未缓存输入 $0.30/M、输出 $1.20/M 峰值价，预留上界为 $0.0438912。既有已计估算与该预留合计 $0.31693525，低于 $4.00；这只是上界核算，不是本阶段花费或授权调用。

## 复现

```powershell
.\.venv\Scripts\python.exe -m data.build_ip4_holdout
.\.venv\Scripts\python.exe -m insightpilot.ip4_evaluate
.\.venv\Scripts\python.exe -m unittest tests.test_ip4_holdout -v
```

PostgreSQL 16.15 双租户 API 实测（需先准备专用临时数据库）：

```powershell
$env:INSIGHTPILOT_IP4_ADMIN_PASSWORD = "<临时管理员密码>"
docker compose -f docker-compose.ip4.yml up -d --wait
# 设置 INSIGHTPILOT_IP4_ADMIN_DSN、INSIGHTPILOT_IP4_APP_ROLE、INSIGHTPILOT_IP4_APP_PASSWORD
.\.venv\Scripts\python.exe scripts\prepare_ip4_postgres.py
# 设置 INSIGHTPILOT_IP4_APP_DSN
.\.venv\Scripts\python.exe scripts\verify_ip4_postgres.py
docker compose -f docker-compose.ip4.yml down
```

驱动脚本通过 FastAPI → InsightPilot → `PostgresQueryEngine` 跑完整盲集。tenant-a、tenant-b 各 12/12；R03 与 M01 JOIN 均通过；预期拒答 3/3、错误拒答 0、误接受 0。无 tenant 上下文被拒，DML 被数据库拒绝；50 ms statement timeout 与 max_size=1 pool 耗尽后均恢复。报告写入 `reports/ip4-postgres-verification.json`。测试库在 Compose tmpfs 中，准备脚本会重建专用库 public schema；仅用于一次性测试容器。

费用账本未变，本阶段没有模型请求。
## 剩余边界

IP4 离线盲集、独立 SQL/Python gold、SQLite 规则基线、同一 FastAPI app 的 PostgreSQL 双租户查询和连接池恢复均已实测。服务端 bearer-token 映射提供可信 tenant ID；客户端 tenant header 不参与授权。未知/缺失主体 fail-closed。并发传递、RunStore 租户归属另见 IP1 认证主体隔离补记。

## 冻结模型盲测计划

模型运行前锁定 manifest、blind/gold SHA-256、数据版本/fingerprint、`deepseek-v4-flash`（DeepSeek 当前接受的旧别名）、temperature 0、输出上限 1,024、每题最多 2 次请求、UTF-8 prompt 上限 51,000 bytes。scorer 固定为 `insightpilot.ip4_evaluate.compare`，包含状态、指标、切片、日期、精确数值和独立 verifier。计划覆盖 SQLite 一次及 PostgreSQL 两租户，共 36 题、最多 72 次 API 请求。

按[DeepSeek 官方峰时价格](https://api-docs.deepseek.com/quick_start/pricing/)每 1M 未缓存输入 $0.30、输出 $1.20，并把 UTF-8 字节数保守计为输入 token，上界预留 $1.2116736。运行前成本账本尚余 $3.72695595；预留后为 $2.51528235，总额仍低于 $4.00。冻结明细见 `reports/ip4-model-preregistration.json`。实际费用只按响应 usage 回执估算峰时价格；完整结果及账本增量见 `reports/ip4-model-blind-verification.json` 与 `reports/model-experiment-cost-ledger.json`。

单轮执行实际发出 18 次请求，输入 11,331 tokens、输出 7,657 tokens；按峰价并把所有输入计为未缓存，估算 $0.0125877。账本剩余 $3.71436825。严格 scorer：SQLite 12/12；PostgreSQL tenant-b 12/12；tenant-a 10/12。tenant-a 的 IP4-R01、IP4-R02 失败于 query 阶段。已通过的 RulePlanner PG 全集为两租户各 12/12，故模型结果未证明常规 RLS 路径故障；本次模型报告没有保留具体 query 错误，不能进一步断定失败原因。未重跑模型盲测，冻结题集及 gold 未改。三组 guard 均全通过。

## 冻结封存与无模型跟进

冻结集、manifest、规则基线、PostgreSQL 验收、盲测预注册和模型结果 SHA-256 已写入 `reports/ip4-freeze-seal.json`；`scripts/verify_ip4_freeze_seal.py` 验证通过。没有修改或重跑冻结集/盲测。R01/R02 开发副本在 SQLite 与 PostgreSQL 两租户下均由 RulePlanner 通过；诊断覆盖 plan、schema identity、SQL compile、tenant scope、DB execution、verification。原始模型报告只保留 `query` 阶段，未保存脱敏错误、SQL fingerprint 或模型计划，因此无法区分 query adapter 的 SQL policy、tenant scope 或数据库执行原因；开发副本没有复现失败。后续失败会记录脱敏结构化分类，不含原始 SQL、参数、租户、DSN 或数据库错误文本。报告：`reports/ip4-r01-r02-dev-diagnostic.json`。

另建 refunds 与 marketing ROI 两个独立验证集，各 4 条可答、2 条 guard；gold 由 Python 行/事件账本独立计算，并与只读 SQLite SQL 对齐。两集分别在 SQLite、PostgreSQL tenant-a、PostgreSQL tenant-b 达到 6/6；数值、false refusal、false accept 均通过。RLS tenant scope 探针确认每个已绑定作用域只见自身租户，缺上下文返回 0 行。12 并发 bearer 请求回归也通过。详见 `evals/domain-validation-v1/` 与 `reports/domain-validation-v1.json`。全程 0 模型请求，费用账本不变。

## 新分域集模型盲评预注册

只评退款、营销 ROI 两个新集，不评旧 IP4。锁定 `deepseek-v4-flash`、temperature 0、输出 1,024 tokens、每题最多 2 次调用、每请求 UTF-8 prompt 51,000 bytes。评分器固定 `insightpilot.ip4_evaluate.compare`；逐题报告独立 oracle、compiled SQL、严格分数、false refusal、false accept 和 usage。SQLite 跑一次，PostgreSQL 两租户各一次；合计 36 题、最大 72 次请求。

用每次 52,000 输入 tokens、1,024 输出 tokens做峰值上界。按[DeepSeek 官方 Flash 峰价](https://api-docs.deepseek.com/quick_start/pricing/)未缓存输入 $0.30/M、输出 $1.20/M，最多预留 $1.2116736。账本余 $3.71436825，预留后余 $2.50269465，低于 $4 cap。预注册锁、prompt、scorer 和两集哈希见 `reports/domain-validation-model-preregistration.json`。旧 R01/R02 的错误内容缺失已记录为监控缺陷；不推测或补写原始根因。

已按预注册执行一轮：SQLite、PostgreSQL tenant-a、tenant-b 各 12/12；每臂 refunds 6/6、marketing ROI 6/6。24 次请求，输入 14,874 tokens、输出 10,680 tokens；按峰价并将输入全按未缓存估算 $0.0172782，账本余 $3.69709005。三臂 answerable 均 8/8、guard 均 4/4；false refusal 0、false accept 0。逐题独立 oracle、compiled SQL、严格分数、拒答及 usage 见 `reports/domain-validation-model-blind-report.json`。旧 IP4 未重跑、未调分；账本与预注册 SHA 在 `reports/model-experiment-cost-ledger.json` 中。

单轮评测完成：SQLite、PostgreSQL tenant-a、tenant-b 各 12/12；每臂 refunds 6/6、marketing ROI 6/6。24 次请求，输入 14,874 tokens、输出 10,680 tokens；按峰价未缓存输入估算 $0.0172782，账本余 $3.69709005。三臂 answerable 均 8/8、guard 均 4/4；false refusal 0，false accept 0。每题 scorer、独立 oracle、SQL 和 usage 见 `reports/domain-validation-model-blind-report.json`。旧 IP4 冻结结果不变。

## IP-4 阶段复核

独立集含退款与 marketing ROI 两域，各 4 道可答题、2 道 guard。Python 行/事件账本生成 gold，并在 Agent 外评分；blind/gold 哈希分开锁定。SQLite 规则基线两域均 6/6。保存的 PostgreSQL 规则报告中，tenant-a、tenant-b 两域亦各 6/6。false refusal、guard false accept、不支持地区误接受均为 0。旧模型盲评仍保留 SQLite、tenant-b 各 12/12，tenant-a 10/12；冻结失败 IP4-R01/R02 根因未知。

语义检索关闭 10/20、独立验证关闭 9/20、主臂 17/20，来自另一份企业合成 holdout 的单轮历史消融。仅作描述，不与本轮 12 道独立题混合，也不证明因果增益。汇总见 `reports/ip4-stage-comparison-v1.json`。样本小，不能推断生产准确率或总体泛化。

本轮没有模型调用，费用账本未变，预算余 $3.69709005。旧 IP4 冻结文件和报告未改；封存校验 7 项通过。

## 2026-11-14 双域离线复验与隔离包

审计确认原 v13 已有 22 题退款/营销 ROI 双域集、独立 Python gold 与 SQLite 交叉核验、PostgreSQL 双租户历史报告、RulePlanner 与无 verifier 离线结果。缺口是 blind 与 gold 原来并列在 `evals`，同题集没有检索候选覆盖报告；历史检索/verifier 消融来自另一套题，不能当作本集模型因果对照。

新增 `benchmarks/ip4-offline-prep-v1/`：`agent-visible/` 仅含退款 12 题、营销 ROI 10 题的 `{case_id, question}`；gold 放在平级 `scoring-private/`。manifest 锁定盲题/gold 各域 SHA、SQLite 文件 SHA、数据 fingerprint、seed、快照、builder/scorer SHA。SQLite 文件由固定 seed 可重建，不提交 14 MB 数据副本。冻结数据 fingerprint `9171b5a859f09882038c38516e725122383f4e252e773a302324ba1b016da0e9`，SQLite SHA-256 `654663f4176fc4c91aa723c8d83d5f1e462ce90e0967e8b5c76cb53df5fcf311`。

新增 `scripts/run_ip4_offline_audit.py` 与 `tests/test_ip4_offline_bundle.py`。没有模型/API 请求，也未读取私人数据。规则基线在 SQLite、PostgreSQL tenant-a、tenant-b 均为 15/22（可答 8/14、guard 7/8）；全部失败保留：`IP4V13-R02/R04/R05/R06/R07`、`IP4V13-M01/M09`。可答题错误拒答 4 题；明确拒答题误接受 0/3；guard 错误接受 1 题 `IP4V13-M09`。无独立 verifier 离线臂同为 15/22、失败 ID 一致；该臂仍有只读 SQL 策略保护，不代表安全 verifier 等效。metric retrieval 候选覆盖退款 8/8、营销 6/6；这是候选召回，不是模型回答准确率。

PostgreSQL 使用临时 tmpfs 实例和 synthetic fixture，逐租户跑完 22 题；状态、计划、数据身份和结果行与 SQLite 逐题一致，tenant-a 与 tenant-b 均 22/22，无 mismatch。容器已移除。定向自动化测试 2/2 通过。样本仅 22 个固定合成题，不能推断生产准确率。

同题集模型检索 on/off 对照现已完成，结果见[对照报告](../../reports/ip4-retrieval-ablation-model.json)。22 道题两臂共 42 次请求；峰值价格估算 `$0.0401622`，供应商账单未核。检索开启 21/22（可答 13/14、guard 8/8），关闭 10/22（可答 2/14、guard 8/8）。结果只代表冻结合成题集，不外推生产。批准最坏上限为 88 次、`$0.1873344`；执行预检推导实际最多 68 次，运行前预留 `$0.159936`。实时余额校验通过 CNY `9.23`，按 7.5 CNY/USD 预留 `1.19952` CNY。首次受限网络余额查询返回 `URLError`，未发出模型请求；联网重试仅重查余额后才开始评测。模型请求只含冻结问题、静态候选指标和允许指标 ID，不含 case ID、gold、SQL、查询结果或数据库行。账本剩余 `$4.50483355`；历史 V13 未决费用仍保留，未知账单不记为零。

## 2026-11-14 最终复验

运行 `scripts/verify_final_acceptance.ps1`，合成数据下的 PostgreSQL/RLS、权限拒绝、分域规则基线、IP4 冻结封存和报告哈希均通过；本次 0 模型请求，临时容器已移除。完整 `\.venv\Scripts\python.exe -m unittest discover -s tests -q` 共 206 项，通过。

首次全套测试发现 R3 的公开 blocked-run manifest 仍引用旧费用账本 SHA。更新生成的只读 manifest 后，`tests.test_run_manifest` 9 项通过，全套重跑 206 项通过。R3 状态仍为 blocked；只更新当前 ledger 哈希，不改写旧题、gold 或模型运行结果。FastAPI `on_event` 弃用警告仍存在。

## 2026-11-15 全套回归与宿主阻塞

全套回归由 Codex 在本机同一 `.venv` 验证。普通权限运行 pytest 时，首个 API 测试卡在 Windows asyncio socketpair；60 秒 faulthandler 栈指向 `socket.accept` 与 `asyncio` Windows proactor 建立 self-pipe，随后手动中断，exit 1。提权后同一 API 并发单测 1 passed。随后执行 `\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp=.pytest-temp-ip4-full`，全量 213 passed、148 subtests passed、46 warnings，160.45s，exit 0。此前本代理启动的 unittest session 无输出并以 Ctrl+C 中断，仍记为未通过；不把它计入成功结果。

IP-1/IP-3 宿主入口 `scripts/run_ip1_ip3_host_validation.ps1` 的 Docker 前置检查未通过：`docker info --format '{{.ServerVersion}}'` 返回 Docker Desktop Linux engine named pipe 不存在。入口未执行，未启动容器；本轮 0 模型调用。IP-1/IP-3 当前宿主验收仍阻塞，待 Docker daemon 可用后再运行入口。此前 pytest 临时目录与 `.tmp/` 均保留。

## 2026-11-15 v14 候选的当前验收缺口

外部 v14 候选的脱敏汇总显示：22 题离线 RulePlanner 基线 8/22（refunds 3/11、marketing ROI 5/11）；SQLite 与 PostgreSQL 两租户的逐题评分向量完全一致。该结果证明后端 parity，不证明答题质量已达标。候选状态仍是 `candidate_pending_owner_review`，没有模型调用；外部候选目录未纳入仓库。

仓库中的 IP4-v13 检查仍为 blocked：当前执行代码与冻结锁不匹配，且没有 v13 22 题 PostgreSQL 同哈希证据。11 月 15 日 v13 只读余额/预算预检虽曾显示 CNY 9.08 且预算上限通过，但代码锁失败；该余额不是 v14 的执行时余额证明，报告明确标记 v14 未开始。下一步先由负责人审阅 v14 候选和 8/22 基线，决定是否接受题集与口径；只有获准后，再对确切冻结哈希做执行时只读余额预检，并独立授权模型运行。当前不能把 IP-4 标为完成，也不能重用 v13 或在未审阅时运行 v14 模型。

## 2026-11-15 v14 离线负责人审阅

只读核验仓库外 v14 v5 候选及其脱敏 PostgreSQL 摘要。manifest、blind、gold、SQLite、builder、planner、scorer、原始 parity 和容器日志 SHA-256 均匹配；题目与 gold 为 22 个同 ID case，11/11 分域、14 道可答和 8 道 guard。RulePlanner 8/22，PostgreSQL 两租户与 SQLite 逐题评分向量一致。候选仍 pending owner review。

先前授权存档绑定 v13 blind hash；v14 使用新 blind/gold hash，因此授权不能视为完全相同。字段约束相同，但 v14 没有专用模型 runner、runner hash 或独立 prompt hash，也没有将所有运行参数锁在一份 v14 执行 manifest。Gold 与 blind 同处仓库外候选目录，当前无 ACL 隔离证据。负责人需先决定是否接受候选/口径、是否将授权扩展到 v14 hash、调用上限/重试/预算及 gold 访问边界。详情见 [`ip4-v14-owner-review-2026-11-15.md`](ip4-v14-owner-review-2026-11-15.md)。

离线候选与摘要测试 7/7 通过，0 模型调用。未改候选、gold 或 `.tmp`。IP-1 `data_meta` 宿主复验通过的独立 SHA 核验也记于该审阅包；OpsPilot 的 `verify-bad-release` 未混入 InsightPilot 阶段证据。

## 2026-11-16 v14 默认禁网预检切片

增加独立 offline-only lock、runner 与 stdin/stdout 子进程 payload worker。这是离线校验工具，不是授权模型 runner。代码路径不发网络请求；未建立 OS 级出站阻断。lock 固定 candidate manifest、blind/gold/SQLite、生成器/数据源、prompt/planner、scorer、查询运行时代码与 worker 哈希，显式标记未授权外发。worker 接收的 payload 只有合成问题和允许指标 ID；拒绝路径、gold、SQL、查询结果字段及未知字段。原 blind/gold 未改、未移动；gold 在父进程本地评分，worker 不接收其路径或内容。该边界是子进程数据契约，不是 OS ACL 沙箱。CLI 固定 canonical lock 路径和哈希；替换锁及无效锁 fail closed。

定向失败/通过测试 10/10。报告核验、哈希失配、payload 污染和禁网静态检查均覆盖。v14 仍未获模型调用授权；不复用 v13 授权。详情见 [`ip4-v14-owner-review-2026-11-15.md`](ip4-v14-owner-review-2026-11-15.md)。

## 2026-11-16 离线报告 digest 核验

`payload_sha256` 现在要求 64 位小写 SHA-256，并与本次 canonical sanitized payload 重算值一致。伪造、截断和非十六进制 digest 均 fail closed。该 digest 只校验离线记录，不证明服务端网络收发；runner 没有网络调用，OS 层出站仍未隔离。定向用例 1 项通过；只读 lock，没有打开候选 gold。

补充 API 修复：canonical digest 同时固定在 offline lock 中，`verify_result()` 与 `write_result()` 都必须匹配该值；`run_offline()` 重算当前 sanitized payload 并先与 lock 对照。完整 v14 离线相关测试组 22 passed、1 skipped。测试使用临时合成 fixture；没有读取外部候选 gold 或发起网络/模型请求。旧预检 JSON 保留原样，其 source hash 对应旧代码，不冒充当前 lock 下的新验收结果。


IP-4 新 30 题×5 轮模型评测仅有离线预算计划，峰值请求预留为 .3528；输入按 4,000 bytes 保守折算 4,000 tokens，输出上限 960 tokens，采用 DeepSeek Flash 峰价。该数值是规划上界，不是当前余额或 cap 余量；余量置 null，执行前需核对当前累计账本、供应商余额及重试预留。旧 22 题授权不覆盖新评测；当前模型调用为 0。计划仅保存冻结哈希和聚合预算，不含题面或 gold。详见 [预算计划](../reports/s4-v3-model-eval-budget-plan-2026-12-02.json)。

## 2026-12-02 S4 runner 离线交付

实现 `scripts/run_s4_v3_model_eval.py`，并以预算计划固定 manifest、blind、gold、数据库身份。零调用 dry-run 报告见 [脱敏预检摘要](../reports/s4-v3-model-eval-preflight-2026-12-02.json)，本机细项保留在 `.tmp/`；报告不含题面、逐题评分或账本消费明细。

调用上限为 150 次（含格式修复），峰值预留 $0.3528；单题最多 2 次请求、单题超时 30 秒、单次请求超时 15 秒。请求预算持久化到本地检查点后才允许发出；中断可按同一授权标识和冻结哈希续跑，已预留请求仍计入全局上限。检查点仅保存在 `.tmp/`，不纳入提交。用户字段严格限制为 `question`、`candidate_metrics`、`allowed_metric_ids`；gold 只在本地、全部回答结束后评分。离线测试 11 项及 3 个子测试通过。未读 `.env`、未检查供应商余额、模型调用 0；账本没有新鲜时间戳，真实评测仍 blocked，需新鲜预算/余额证据及新评测授权。
