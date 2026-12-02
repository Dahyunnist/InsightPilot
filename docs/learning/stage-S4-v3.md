# S4 v3：50,000 单规则基准与业务边界

## 目标

用冻结的合成订单数据验证数值查询、澄清和拒答路径。该轮验证 RulePlanner、模板 SQL、SQLite 执行限制和独立只读 SQL oracle；不调用语言模型。

## 数据与流程

`scripts/freeze_s4_v3.py` 生成 50,000 单企业合成库，并冻结题目、manifest 与哈希。`scripts/evaluate_s4_v3_product.py` 逐题调用产品的规则规划、Agent、查询执行及结果验证；数值题再由独立 SQL oracle 从基础表复算。题目包括 15 道数值、8 道需澄清和 7 道应拒答。

## 结果

- 30/30 状态符合预期；数值题 oracle 15/15。
- 2026-12-01 单次历史 P95 17.71 ms，单题最高 171,000 VM 步；当前五轮 P95 以最新源码绑定报告为准。
- 查询硬限制为 2 秒、250,000 VM 步、最多 100 行。
- 数据库 SHA-256：`f5309afaf1de375d09477105aea623f424e8db3ac43a382c08379c22633f7262`。
- Blind 题目 SHA-256：`cdaa350c3b65da40f9b542ae5e9c0d2cc91c526382504660a29e848462475c27`。
- Gold SHA-256：`e1ab80e9da147b3594fe7926ad8d467a1228e443e1be8de88d76964b960710ad`。
- 完整逐题数据见 [`s4-v3-rule-report-2026-12-01.json`](s4-v3-rule-report-2026-12-01.json)。

结果边界：这不是盲测、模型准确率或生产性能。Gold 在本地评分；数据和问题均为合成。SQLite 进度处理器按 1,000 步间隔采样，报告中的 VM 步数为区间下界。

## 复现

```powershell
$env:LLM_API_KEY='test-only'
$env:LLM_BASE_URL='http://127.0.0.1'
$env:LLM_MODEL='test-only'
python scripts/reproduce_s4_v3_rule.py
python -m pytest tests/test_s4_v3_e2e_contract.py tests/test_s4_v3_freeze.py tests/test_query_engine_contract.py tests/test_s4_v3_repeatability_report.py -q
```

命令在系统临时目录生成独立合成库与冻结输入，不读取仓库 `.tmp/`，不覆盖已有报告。环境变量只为导入 API 的本地测试提供占位配置；不发模型请求。五轮 P95 是历史聚合报告数值；新运行会输出新的实测 P95。完整回归在 Windows Python 3.14 环境仍受 `test_ip3_mcp_cancellation.py` 异步事件等待阻塞；`test_s7_enterprise_dataset.py::S7EnterpriseDatasetTests::test_concurrency_limit_and_live_cancel_survive_request_boundary` 单测也因 2 秒内 planner 未进入而失败。不能将定向测试替代全套回归。

## 设计取舍与失败路径

聚合退款查询限定到符合订单范围的数据，避免对 50,000 单全表重复扫描；索引支持订单状态、时间和退款关联。新的 S4 v3 数据严格使用 250,000 VM 步。历史多域数据和小型 S7 夹具保留旧的 20 倍额度，避免本轮改动破坏既有契约；该例外不适用于 S4 v3。

超出 VM 步数或执行超时会失败关闭；不支持或含歧义的请求进入澄清/拒答路径，不发 SQL。S7 并发取消回归仍失败，需在可稳定运行异步事件循环的环境修复后复测。

## 亲手实验与面试问答

1. 运行冻结与评测脚本，核对三项哈希及 30/30 结果。
2. 修改临时题目的截止日期或允许指标，观察冻结哈希检查如何拒绝变化。
3. 解释独立 SQL oracle 为什么比 Agent 自己复核自己的结果更可信。

追问：为什么 VM 步数是区间下界？为什么规则基准不能声称模型效果？历史数据的兼容额度为何不影响新基准？答案分别是采样粒度、评测对象与数据版本分界；复现时应结合代码和报告说明。


## 2026-12-02：五轮确定性重复基线

同一冻结 S4 v3 合成集连续运行五次：每轮状态 30/30、数值 oracle 15/15，模型调用 0。旧 r2 的 P95 为 23.172, 24.569, 22.603, 23.382, 22.405，绑定旧评测器 SHA `a2513a3c7b846eb97b87440c606174a988e438c377acf83139f77908f27b3c9c`，仅作历史记录。

最新五轮报告 [r3](../../reports/s4-v3-rule-repeatability-2026-12-02-r3.json) 绑定评测器 SHA `4dcef7d286590c049d9c3a00f1cd2bc96600d633e92ee5aef51803305ac8e01f`，P95（ms）为 21.171, 22.071, 22.794, 22.287, 22.291；整套分析单轮最大延迟为 39.697–43.217 ms。每轮执行 15 次只读数值查询，最大采样 VM 步数下界为 216,000/250,000；运行样本没有超时或 VM 预算拦截，单测另以超限夹具验证两道硬门槛。报告同时绑定重跑器、冻结器、50k 数据生成器、blind/gold/database hashes；记录数值指标为退款订单率 8 题、退款金额率 7 题。生成器使用固定 seed `20261020`，50,000 单数据质量核查为退款无孤儿、批准退款不超实付、归因权重总和无异常；498 单无活动归因是预设数据边界，9,757 条退款记录晚于退款事件一天以上。

可复现命令：`python scripts/reproduce_s4_v3_rule.py --output reports/s4-v3-rule-repeatability-2026-12-02-r3.json`。它在独立系统临时目录新建 50,000 单合成库，运行五轮产品 RulePlanner，并只写聚合数值、哈希和 P95；不读仓库 `.tmp/`，不产生模型请求。契约测试覆盖指标目录/生效窗、15/8/7 分类、2 秒/250,000 VM 配额、未知指标 fail-closed、哈希漂移拒绝、失败样本保留、重复运行一致与聚合报告脱敏。结果只代表固定合成集上的规则路径，不代表 LLM 能力、独立样本或生产 SLA。

评测器显式关闭只读 SQLite 连接，避免 Windows 临时库句柄残留。r2 与 r3 均保留，报告合同测试分别校验历史哈希和当前 SHA。

## S4 v2 探索脚本边界

未跟踪的 `scripts/evaluate_s4_v2_product.py` 不纳入正式 S4 评测证据：它从本机冻结候选读取 gold delta，但 15 道数值题里仅 1 道有精确 oracle，其余 14 道未评分；输出还含逐题状态。它不能证明 30 题数值准确率，也不替代 v3 的脱敏聚合报告。本轮仅审阅脚本逻辑，未读取其 `.tmp` 输入、运行脚本或提交该文件。

该结果复用同一 50,000 单合成库和同一题集，不是独立样本、模型评测或生产 SLA；VM 计数按 1,000 步采样。
