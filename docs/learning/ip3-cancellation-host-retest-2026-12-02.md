# IP-3 取消探针与宿主矩阵复测（2026-12-02）

## 故障与修复

旧探针把初始 HTTP 请求提前完成一概当失败。接口的幂等重放可先返回 `202 running`，所以脚本会在工作线程仍被 gate 持有时误报失败。探针现在先确认 gate 已持有，再验证相同幂等键的运行中重放；取消后释放 gate，并轮询同键重放到终态。验收仍要求 `202 running`、取消请求 `202`、最终 `409 cancelled` 和持久化取消标记，没有放宽。

回归测试覆盖初始 `202`、运行中重放、取消以及终态 `409`。执行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_probe_ip3_http.py tests\test_ip3_reliability_matrix.py -q
```

结果：9 项通过。修复提交：`955133a2258e6155e9886ff37d47443f1395419c`。

## 宿主复测

在 Windows Docker Desktop 上使用合成 SQLite/PostgreSQL fixture 和固定 planner，执行 `scripts/run_ip3_reliability_matrix.ps1 -Execute -ConfirmSyntheticMatrix`。本次不调用模型或外部 API，使用本机缓存镜像；结束后检查三个专用 Compose 项目，容器数与网络数均为 0，未删卷。

- HTTP 突发：1 并发 1/1 成功，P95 177.984 ms；5 并发 5/5 成功，P95 184.215 ms；20 并发 8/20 成功、12/20 被并发上限拒绝为 429、无 503。20 并发 P95 201.175 ms，包含被拒请求。
- 幂等：同键重放返回同一运行；不同请求体冲突返回 409。
- 取消：运行中重放 202；取消请求 202；终态与持久化状态均为 `cancelled`，终态重放 409。
- 数据库：PostgreSQL 连接中断后查询恢复；服务停机时分析返回 502，服务恢复后返回 200。
- 重启：运行中服务进程被终止后，记录恢复为 `interrupted`；同键重试返回 409，避免重复执行。

机器可读、去除运行 ID 与本机绝对路径的报告：[IP-3 矩阵](../../reports/ip3-reliability-matrix-2026-12-02-r2.json)。它记录源提交、源码哈希和临时原始证据哈希。

## 样本边界

这是一台 Windows 主机上的一次有限合成实验，固定 planner 不代表真实模型负载。20 并发中 12 个请求被预期的并发门限拒绝；P95 包含这些响应。数据不能证明生产吞吐、模型质量或 SLA。
