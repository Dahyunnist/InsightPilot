# S5 学习记录：版本化指标语义目录

## 阶段目标

让“指标”成为有版本、生效时间、粒度、血缘、适用维度与权限标签的语义对象。模型按检索结果获取必要元数据，SQL 执行仍走原模板、AST 白名单、只读连接和独立复核。

## 原理与数据流

业务问题 → 确定性指标候选检索 → 候选 Metric 元数据注入结构化计划请求 → 校验指标 ID 与合法维度 → 固定 SQL 模板 → 多层只读执行 → 独立数值复核。MCP 目录资源调用同一 `catalog_document()`，无需复制第二份指标内容。

Metric 元数据含公式、UTC 时间基础、refund status、定义版本、生效日、grain、源表、字段 lineage、valid dimensions、access scopes、契约来源和示例问题。`refund_event_rate` 仍明确列在排除定义中，因为产品契约未冻结分子/分母。

关键文件：

- `insightpilot/metrics.py`：单一语义目录和确定性候选检索。
- `insightpilot/planner.py`：将检索定义作为模型上下文，并拒绝不适配该指标的维度。
- `insightpilot/agent.py`：结果记录指标版本、粒度、定义来源和 lineage。
- `insightpilot/mcp_server.py`：MCP 资源发布目录文档。
- `tests/test_s5_semantics.py`：目录完整性、模糊指标、维度边界。

## 取舍与失败路径

- 历史实现曾以 Python 常量作为目录 source of truth。2026-12-07 起，版本化指标与模板映射已迁至 `config/semantic_model.yaml`；保留的 Python 实现只承载逐项审阅的旧模板编译器，不再定义目录内容。
- `access_scopes` 当前是元数据标签，不能单独构成授权；S6 在 API 边界执行 token scope 和行范围约束。
- 语义元数据由项目维护者编写，不接收用户问题中的任意 SQL/说明作为可信系统指令。SQL 示例来源需引用受控契约，未来检索也只从已审核目录取内容。

失败路径：

1. 模糊“退款率”同时召回订单率和金额率 → planner 澄清，不把候选排名当业务授权。
2. 模型把退款事件日指标搭配品类维度 → 语义契约校验报 planning error，SQL 不会运行。

## 复现与结果

```text
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

S5 新增 3 项测试。目录可 JSON 序列化，定义包含版本/血缘/来源；含混退款率保留两个候选；不兼容维度在计划阶段拦截。项目全部 22 项测试通过。

## 亲手实验（约 12 分钟）

1. 查看 `catalog_document()` 中金额率元数据，追踪 `orders.paid_amount_cents` 与 `refunds.amount_cents`（3 分钟）。
2. 查询 MCP 资源 `metrics://refund-catalog`，确认同一 `catalog_version` 和 metric version（3 分钟）。
3. 把测试计划维度改成 `category` 并选 `approved_refund_event_amount`，观察 SQL 执行前失败（3 分钟）。
4. 阅读 S0 的 `refund_event_rate` 澄清案例，说明为何缺失定义不能由模型填空（3 分钟）。

## 面试追问

**问：版本字段如何避免历史报表换口径？**

答：每次 run 固化 definition version、effective date、contract/data version 和计划；改公式需新版本并显式选择生效边界。当前代码已经记录指标版本，但尚未提供多版本查询回放。

**问：语义检索会不会变成 prompt injection？**

答：只从维护者审阅的目录注入字段化定义；输出再按 metric ID、scope 与合法维度校验。检索文本从不获得 SQL 执行权限。

**问：为什么不直接接向量数据库？**

答：现有 8 个指标适合确定性关键词召回。向量检索增加运维和来源漂移风险，尚无规模证据证明必要。

## 停止点

S5 完成。当前适用对象仍为冻结的 S0 契约；更大的场景基准与多租户行级权限留到后续阶段。

## 2026-12-03 目录发布稳定性回归

新增离线契约测试，确认同一指标目录序列化结果稳定、metric ID 唯一且排序固定，并确认发布的数据契约版本覆盖所有指标声明的 required data versions。该测试只调用本地目录常量，不启动 API/MCP transport、不访问数据库或外部服务。S5 定向测试 10 项通过；这验证目录发布一致性，不代表历史指标版本可回放或多租户授权已验收。

跨阶段边界：上述测试未覆盖 S5 的 MCP transport；IP-3 API HTTP 宿主矩阵另有用户终端证据，状态及样本范围见 [S7 HTTP 证据对账](stage-S7.md#2026-12-03-宿主-http-证据对账) 与 [覆盖矩阵](ip1-ip3-test-coverage-matrix.md#2026-12-03-宿主-http-证据补记)。本机 TestClient/Uvicorn 权限失败仍保留，不代表整体 HTTP 矩阵失败。

## 2026-12-07 语义模型 schema 与 JOIN 回归

SQLite schema 检查现在先验证核心表，再读取 `data_meta.data_version`，并校验该版本可用指标声明的源表与 lineage 字段。这样，缺少当前数据版本所需的可选表会在引擎创建时失败；旧 S0 fixture 不会被更高版本指标的表要求误伤。PostgreSQL 校验采用同一版本选择规则，fake catalog 用例覆盖有效目录、缺失活动 lineage 字段、非活动可选表。2026-12-07 又通过隔离宿主 PostgreSQL 服务中断/恢复验收；真实服务验证范围和端到端限制见下文。

声明式 SQLite 聚合 oracle 以只读字段投影独立读取各表，再用 Python 实现已批准的 inner/left JOIN、筛选、分组与聚合，不复用结果 SQL。`refund_amount_by_status` 的 PostgreSQL adapter 与同身份 SQLite 参考结果在 2026-12-09 宿主验收中完成跨后端比较；身份未验证时，`verification._verify_declarative_aggregate()` 仍 fail closed。PostgreSQL fake adapter 测试只证明编译、参数绑定、只读角色与 tenant scope，不替代宿主结果证据。较早回归和限制见下方历史记录；这些证据不证明生产部署或大表 oracle 性能。

## 2026-12-07 语义配置、缓存与审计复核

语义模型加载器现在拒绝未知顶层、指标和维度字段；指标 lineage 必须位于 SQL 字段 allowlist。数据库 schema 按 `data_version` 校验活动指标及其源表字段；PostgreSQL adapter 有模拟连接测试。2026-12-07 当时尚无 PostgreSQL JOIN 宿主结果 oracle；后续 2026-12-09 的窄范围验收已补 `refund_amount_by_status`，见下文。未知配置仍 fail closed。

2026-12-07 隔离宿主 PostgreSQL 故障矩阵通过，报告见 `reports/ip3-postgres-service-outage-2026-12-07.json`。它验证服务启动 schema、真实只读查询、连接池恢复、数据库服务级故障期间失败持久化/幂等重放及恢复后的缓存命中；固定 planner，无外部模型调用。首次运行找出 IP-3 fixture 漏 `campaigns` schema 与 Compose 漏挂语义配置，已修复；另将恢复后的 planner 预期改为缓存命中时不重复规划。该报告本身不覆盖 JOIN oracle；后续独立验收见 2026-12-09 报告。

`SemanticPlanCache` 的键包含规范化问题、tenant、permission scope、授权地区、数据版本/指纹和 catalog 版本；TTL 与最大条目数均有确定性边界测试。每次命中仍经过权限、编译和只读执行路径。JSONL 审计输出 `trace_id`、受限 `user_role`、`matched_metric`、`compiled_sql_hash`、`cache_hit`、`row_count`、`latency_ms`；不记录问题、SQL 或结果正文。S4 r16 的 60 条审计事件均满足字段与类型合同。

## 2026-12-09 营销指标 PostgreSQL parity

`refund_amount_by_status` 是 YAML `kind: aggregate` 模板，含 `refunds`→`orders` JOIN，不走 reviewed SQL。首份宿主报告见 [r1 parity](../../reports/ip1-semantic-join-postgres-host-2026-12-09.json)：两合成租户的 SQLite、PostgreSQL 与独立 Python oracle 严格相等；源 SHA `6269a8ddf90fc81b0a7d43f0c28008340ec7ff63`，运行时工作树为 dirty。其清理记录见 [r1 cleanup](../../reports/ip1-semantic-join-postgres-host-2026-12-09.cleanup.json)。

提交 `144d5ef` 后，使用仓库隔离 runner、本机缓存 `postgres:16-alpine` 镜像和随机 Compose 项目重跑。新增 orders/refunds RLS 探针通过：两个 tenant 只见自有订单/退款，跨租户计数为 0；缺 tenant context 时两表可见行数为 0。`refund_amount_by_status` 的 PostgreSQL、SQLite 和独立 Python oracle 对两个 tenant 严格相等。结果绑定 source SHA `144d5efde6a9587d395b9c32c41a2c17559802a8`、verifier SHA `1fd6d82f9a66145d3c2c42bd4dc041e11d7699c5800b136579826380acb2cb29`；工作树 dirty 是因本轮保留的未跟踪材料。r2 报告与清理记录见 [r2 parity](../../reports/ip1-semantic-join-postgres-host-2026-12-09-r2.json) 和 [r2 cleanup](../../reports/ip1-semantic-join-postgres-host-2026-12-09-r2.cleanup.json)。随机项目清理后容器/网络均为 0，卷未删除；不触碰其他 Compose 项目。测试只用小型合成数据，不证明生产数据或性能。
后续复验发现 Windows PowerShell 5.1 对 `docker version ... *> $null` 的原生流重定向会误报 Docker 引擎不可用。Runner 改为捕获 stdout、单独检查退出码，并把 runner SHA 写入 parity 报告。使用新随机 Compose 项目与本机现有镜像重跑通过；r3 报告绑定 source SHA `144d5efde6a9587d395b9c32c41a2c17559802a8`、verifier SHA `1fd6d82f9a66145d3c2c42bd4dc041e11d7699c5800b136579826380acb2cb29`、runner SHA `5715dfdbde2567905b26cac091810529e215a05a959d8ec319f298783b6495cd`。报告和 cleanup 见 [r3 parity](../../reports/ip1-semantic-join-postgres-host-2026-12-09-r3.json) 与 [r3 cleanup](../../reports/ip1-semantic-join-postgres-host-2026-12-09-r3.cleanup.json)。状态通过，模型调用 0；专用容器/网络清理为 0，未删卷。只证明本机微型合成 fixture。

同日 `marketing_net_roi` 审阅静态 SQL 也在两个合成租户完成 SQLite/PostgreSQL 与独立 Python oracle 对照，RLS、只读角色和清理通过，0 模型调用。见 [营销 ROI parity 报告](../../reports/ip1-marketing-net-roi-postgres-host-2026-12-09.json) 和 [清理报告](../../reports/ip1-marketing-net-roi-postgres-host-2026-12-09.cleanup.json)。该 SQL 不属于 YAML aggregate JOIN 证据。

S4 语义缓存 r4 在 50,000 单固定合成数据库上运行 30 题冷/热共 60 次，RulePlanner 与独立 oracle 均为 30/30；模型调用为 0。报告及首条审计 metadata 绑定 evaluator 源码 SHA、语义 YAML SHA、数据指纹和审计 SHA；冷/热 P95 为 27.888/20.323 ms，热态 15/15 个已回答样本命中缓存。报告合同与配置一致性回归通过；这些数据只证明本机合成规则路径，不证明模型成本节省、模型延迟或生产 SLA。报告见 [S4 r4 聚合结果](../../reports/s4-v3-semantic-cache-2026-12-07-r4.json)。

2026-12-09 审计字段回归发现非有限延迟可能序列化为非标准 JSON `Infinity`，布尔值也会被当作行数。JSONL 导出现在只接受非负有限数值和严格整数行数；合成回归确认无效值写为 `null`。Schema、PostgreSQL 启动校验、缓存隔离/TTL 与审计相关离线测试 82 项通过、50 个子测试通过；无真实模型或数据库调用。

## 2026-12-09 PostgreSQL parity 复验

在提交 `3a72914` 后，用仓库隔离 runner 和现有本机镜像复跑。`inventory_turnover`、`marketing_net_roi`、`refund_amount_by_status` 与 SQLite/独立 oracle 严格一致；orders/refunds RLS、只读角色及专用项目清理通过。报告绑定 source SHA `3a72914302da7f98ae58585d7ebc8a224cb3edd1`，并标记 `source_worktree_dirty=true`；runner/verifier SHA 与报告合同核验。模型调用 0，两个微型合成 tenant。见 [r4 parity](../../reports/ip1-semantic-join-postgres-host-2026-12-09-r4.json) 与 [r4 cleanup](../../reports/ip1-semantic-join-postgres-host-2026-12-09-r4.cleanup.json)。该结果不代表生产数据或性能。
