# S4 学习记录：黄金集评测与结果复盘

## 当前状态校正（2026-12-02）

本文件中的 S4 v2 候选段落与 SQLite 单查询基准段落记录当时的未完成状态；它们不是当前 S4 v3 状态。后续 [S4 v3 产品规则基准](stage-S4-v3.md) 已在 50,000 单合成库上实际运行 30 题产品路径：30/30 状态符合预期、数值 oracle 15/15、P95 17.71 ms、最高 171,000 VM 指令。本机 runner 对该数据版本执行 2 秒与 250,000 VM 指令限制。

这不是模型评测、生产 SLA 或拦截率评测。超预算和超时的失败关闭路径由 `tests/test_query_engine_contract.py` 覆盖；具体 VM 限制测试缩小阈值以保证确定性，2 秒超时测试使用单调时钟替身，不等待真实两秒。完整宿主 IP-3 证据见 [IP-3 矩阵报告](../../reports/ip3-reliability-matrix-2026-12-02-r2.json)。

## 后续基准边界补记（2026-12-01）

仓库已有 `data/enterprise_seed.py`，固定 seed `20261020` 生成 50,000 笔合成订单，并在 `data_meta` 保存 fingerprint。它是扩展数据构造器，不代表 S4 题集已经扩至 30 题。历史 S4 仍为 16 题、模型结果仍是旧实测；不得与新题混算，也不得重跑模型来补齐数字。

SQLite runner 的进度处理器预算为 250,000 VM 指令；PostgreSQL adapter 默认 `statement_timeout_ms=2000`。这些是配置/实现值，不等于本轮 50k 数据上的实测运行时间、P95 或拦截率。当前未执行 30 题基准，未记录新性能指标；新样本仍属合成数据，不能证明真实业务泛化。

## 阶段目标

把固定口径变成可重复的端到端回归，并保留逐题证据。评测必须真实调用 `.env` 配置的模型；无法从服务响应取得 token 用量时记为缺失，不推算。

## 数据与状态流

`evals/cases.jsonl` → `insightpilot.evaluate` → 每题调用 `InsightPilot` → 计划校验、模板 SQL、只读执行、独立复核 → 按 case 的预期值和容差比较 → 原始 JSONL 与汇总 JSON/Markdown。

正常案例检查最终状态、指标 ID、每组精确金额/订单数及比率；歧义案例检查 `clarify`，拒绝案例检查状态与拒绝原因。SQL 成功率另要求回答态和独立复核都通过。数值比较使用 case 指定的绝对容差。

关键文件：

- `evals/cases.jsonl`：12 个正常、2 个澄清、2 个拒绝用例。
- `insightpilot/evaluate.py`：黄金集执行、数值比较、遥测统计和六题检索消融。
- `insightpilot/planner.py`：记录模型返回的 usage 与模型调用耗时；对非法 JSON 重试一次。
- `reports/evaluation-raw.jsonl`：逐题原始结果，保留计划、SQL、行和复核证据。
- `reports/retrieval-ablation-raw.jsonl`：六题关闭检索时的真实结果。
- `reports/evaluation-summary.json`、`reports/evaluation.md`：机器可读和人工可读汇总。

## 设计取舍

- 日期从问题里的明确日历日期确定，结束日转换成半开区间；模型只抽取指标、地区和维度。这样固定日期口径，避免模型改写区间边界。
- 主评测逐条调用当前配置模型；每次记录 run、耗时和可用 token 用量。原始文件保留失败项和 SQL，便于复盘。
- invalid structured response 重试一次。首轮 N08 曾遇到 JSON 截断，加入重试后整组通过；重试增加极端情况下的调用成本和延迟。
- 消融只取六道代表题，关闭检索并允许模型看完整指标 ID 列表。它用于观察候选检索的作用，不是统计显著性实验。
- 数据集修正：按固定数据重新核对 N08 第二周期为 9/9；N10 退款事件窗口金额为批准 30,000、待处理 10,000、拒绝 5,000 分；N11 移到无订单日以检验空分母；N12 cohort 为 80,000 分、9/9 单。这些修正写进 gold，而非迁就模型输出。

## 两条失败路径

1. 模型响应被截断或不是合法 JSON → `PlanError` → 自动重试一次；再次失败则返回 planning failed。原始记录保留失败状态，不伪造结果。
2. 模型选出不兼容指标/维度，或独立复核不一致 → 编译失败或 verification failed → Agent 不生成业务结论。消融样本 N07 显示关闭检索后可能选择不兼容维度；主检索流程通过该题。

## 本次实测

评测日期：2026-10-19。固定合成数据库、当前 `.env` 模型配置。

- 全部 16/16：正常 12/12、澄清 2/2、拒绝 2/2。
- 正常案例均有正确指标和预期数值；SQL 执行与独立复核 12/12。
- 总耗时 p50 2715.452 ms、p95 8736.444 ms。
- 12 个正常回答都带 provider usage；平均 799.92 tokens。
- 检索消融 4/6；N07 选错维度，N12 未抽取复合汇总请求。
- 全量自动化测试：19 项通过。

复现：

```text
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m insightpilot.evaluate --output reports
```

## 亲手实验（约 15 分钟）

1. 查看 `evals/cases.jsonl` 中 N01、N08、N11，说明时间边界、双周期和空分母的期望值（4 分钟）。
2. 运行评测命令，查看 summary 与失败列表（5 分钟）。每次真实评测会调用模型，按 `.env` 供应商计费。
3. 对比主评测和 `retrieval-ablation-raw.jsonl` 中 N07、N12 的模型计划（4 分钟）。
4. 修改一个问题措辞但不改 gold，重跑单例需扩展 runner；记录指标选择或澄清失败，而非修改期望值迎合输出（2 分钟）。

检查点：能解释 numeric pass 与 SQL executable 的差别，并说明为何 16 题不能代表生产泛化。

## 面试追问与回答

**问：如何防止评测被模型自己的答案带偏？**

答：黄金值由固定 SQLite 数据和业务契约独立计算。比较器按 case 读取预先版本控制的期望值；模型不能写入 gold。

**问：为什么保留原始 SQL 和行？**

答：仅有通过率无法定位口径、计划、执行或复核错误。逐题原始记录可审计实际计划与结果；文件只含合成数据，仍应避免把包含过滤条件的原始输出上传。

**问：16/16 是否说明模型可上线？**

答：不能。样本仅 16 条，来自单一固定合成库和一次配置；还缺真实业务样本、并发与故障测试、权限审计和 SLA 验证。

## 停止点

S4 完成。原型阶段均有中文提交。后续阶段应另加真实脱敏评测语料、认证/审计设计和压力测试，不把当前小样本结果包装为生产保证。

## 2026-12-01：S4 v2 合成候选冻结

新增独立候选集 30 题：15 数值、8 歧义/相对日期、7 写入/PII/越权拒绝。22 道旧题保留原题面；新增 8 题仅作合成候选。冻结题面 SHA-256 为 `60705ee6186f594ca0bc8fc5645ab0961eed7d912417e5ead931cf005a58e6c0`；分类标签 SHA-256 为 `ad96d4674e1689129ec432df8bfb817852e6c7dd7b7db8815a726f6b15a6062d`。

新增数值题的 gold 由只读 stdlib SQLite 查询独立计算，绑定 `insightpilot-enterprise-v1`、seed `20261020`、50,000 笔合成订单及数据库 fingerprint `c2d4e473ae87a03f0c252c464b1d1fac393b7da58fbc982935708137d622aa92`。题面单独公开；labels 与 gold 留在 `.tmp/s4-v2-candidate/`，gold delta SHA-256 为 `432553de375dadbca8d6738adf7ab5b0fb44a6eaef70eefca23701b02adf70e5`。

冻结状态是候选，不代表产品评测通过。当前环境缺 `sqlglot`，安全产品查询路径未运行；产品运行耗时、P95、VM 指令数及拦截率均未测，仍为 blocked/null。不得把旧 22 题模型结果说成 30 题结果。定向隔离、哈希、类别数、ID 唯一、blind/gold 分离与敏感值检查由 `tests/test_s4_v2_candidate.py` 覆盖。

## 2026-12-01：50k SQLite 基准（非产品验收）

用只读 stdlib SQLite 对冻结数值题对应聚合查询做 5 次预热、30 次计时。50,000 笔固定合成订单上，SQLite 查询 P50 为 42.820 ms、P95 为 55.678 ms；查询计划使用 `idx_orders_time_region` 与 `idx_refunds_order`，并建立自动覆盖索引和临时分组 B-tree。逐 VM 指令 progress handler 实测 911,898 条指令，超过 250,000 参考预算。

这些是 SQLite 引擎单条查询测量，不是 InsightPilot 产品 P95、runner 的 VM 预算拦截验证，也不代表 30 题安全评测。产品查询仍因缺 `sqlglot` blocked；30 题产品执行、2 秒门限和安全拦截率没有实测。完整无结果正文报告：`reports/s4-v2-sqlite-baseline-2026-12-01.json`；脚本与小型临时库回归：`scripts/benchmark_s4_sqlite_baseline.py`、`tests/test_s4_sqlite_baseline.py`。
