# InsightPilot 面试说明

## 两分钟介绍

InsightPilot 解决电商财务查数时的口径问题。用户说“退款率”时，按退款订单数和按退款金额计算，分母不同。系统先让用户选口径，补齐日期，再检查地区、权限和指标版本。“改成11月”只更新日期，之前的华东和按渠道分组继续生效。

架构采用受约束的计划与执行流程。规划器输出结构化 QueryPlan。编译器生成参数化查询，只读策略限制执行，独立计算复核分子和分母。需要跨期比较时，AnalysisPlan 在一份 SQLite 快照上调度有限子计划。失败的子项不提供数字。系统没有开放式反复调用工具的 ReAct 循环。

新会话使用本地规则和确定性追问。测试覆盖进程重启、版本冲突和权限变化。九个合成开发场景中，带澄清的直接查询与结构化查询都通过九项。这个实验无法证明 QueryPlan 比同等条件的真实模型生成 SQL 更准确。它提供了可检查的授权与执行边界。

## 一个实际失败及恢复

首轮四组都拒绝了“改成11月”。安全检查把编辑查询条件当成修改数据。修复限定可识别的完整编辑语句，其他输入继续接受原有检查。另一个问题来自评分器处理无分组标签。首轮和修正后的逐项判定见 reports/upgrade-evaluation/first.json、rerun.json。重新运行 python -m scripts.upgrade_eval 可核对同一批场景。未使用盲测集。

## 现场定位

- python -m scripts.dialogue_demo 演示缺项追问、条件变更、过期版本和四项比较。
- insightpilot/dialogue.py 管理草稿和权限变化。冲突时检查最新条件，授权失效后新建会话。
- insightpilot/sql.py、sql_policy.py 和 verification.py 负责生成、约束和复核。无法复核时停止给数。
- insightpilot/analysis_plan.py 处理依赖与部分结果。insightpilot/snapshot.py 是单指标 PostgreSQL 试验入口。
- 取舍与迁移风险见 [ADR](adr-dialogue-v2.md)。生产权限、实际模型费用、跨实例缓存和真实 PostgreSQL 隔离需要独立验收。
