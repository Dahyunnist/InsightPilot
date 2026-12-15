# 2026-12-14 架构审计
基线 f4400b4，origin 为 GitHub Dahyunnist/InsightPilot。本地 interview-demo-20261211 的 f718c16 与缓存远端运行代码一致，远端另有文档归档和合同调整。主工作树初始无 Git 可见改动，未切换其他工作树或合并分叉的本地 master。requirements.txt 固定 SQLGlot、FastAPI、MCP 等直接依赖，psycopg 只约束主版本，无完整传递锁。
Windows Python 3.14.5 执行 python -m pytest -q --tb=short tests/test_s5_semantics.py tests/test_query_engine.py，28 通过，22 子测试，0 失败/跳过。pytest 缓存目录 WinError 183，不影响断言。

## 接口与依赖
insightpilot/cli.py 单问、交互或 --json，api.py 的 POST /analysis、GET /runs/{run_id}、POST /runs/{run_id}/cancel 和 MCP analyze_refund、refund_metric_catalog 共用 agent.py。配置 LLM_API_KEY、LLM_BASE_URL、LLM_MODEL、INSIGHTPILOT_DATABASE_PATH，服务端有 token、scope、地区及租户映射。HTTP 401/403/409/429 分别对应认证、授权、冲突与限流。业务结果 answered、clarify、refused、failed、cancelled。RunStore 保存运行记录，JSONL 导出审计元数据。
config/semantic_model.yaml 定义版本、字段和权限。planner 选择 QueryPlan，sql 编译绑定参数，sql_policy 与 runner/query_engine 限制只读执行，verification 独立复算。data 为合成生成器，tests 为回归，evals 为冻结清单，scripts 和 reports 为实验及证据。DEVELOPMENT.md 索引历史实验，旧 SQL 分支与规则基线保留作兼容和对照。未确认有可安全删除的依赖、脚本或配置，未删除任何历史材料。

## 改造后

显式 --session 经过 session_cli、Dialogue、固定计划适配器，复用原分析执行和核验。草稿、成功条件和有限状态摘要独立于 RunStore。AnalysisPlan 使用单份合成 SQLite 快照，以串行子计划表达比较。新增 source_adapter 转换上游退款事件，snapshot 提供 PostgreSQL 单指标试验入口。默认服务未切换数据库验证方式。缓存新增同键规划合并和核验后写入，/ready 单独检查数据库。见[决策与迁移限制](adr-dialogue-v2.md)。

## 风险与改动
高风险：旧终端字符串拼接可能丢失条件，权限变化后应使草稿失效。PG 参考快照漂移会阻断核验。中风险：缓存写入早于执行，重复请求可能重复付费。固定口径不适合自由 SQL。新增显式会话、有限组合、快照核验和离线对照，单轮入口继续兼容。模型默认不参与新离线流程。
