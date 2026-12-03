# IP-3 学习记录：HTTP 服务与运行边界

## 2026-11-30 合成并发阶梯与幂等恢复

现有隔离 Compose runner 已支持本地合成 SQLite HTTP 的 1/5/20 并发、同键重放、键冲突、PostgreSQL outage/recovery 与连接池恢复；无需新增 harness。安全分支源码 SHA `692c9bb8e2d431390a935859de76d52e88a5b2ea` 上单轮宿主矩阵通过，模型/API 外呼为 0，镜像和 pip 安装层命中本地缓存，未执行镜像拉取。真实采样：并发 1 为 p50/p95 `224.262/224.262 ms`，1/1 成功；并发 5 为 `220.292/227.801 ms`，5/5 成功；并发 20 为 `21.133/274.459 ms`，8 成功、12 个 429、0 个 503。20 并发的统计包含快速返回的 429，不能解读为成功请求延迟或稳定吞吐；这是一轮同步 burst，不代表生产容量或 SLA。

幂等：首次/同键重放均 HTTP 200 且同一 run，换键内容冲突 HTTP 409；PostgreSQL outage 返回 502，同键重放保持相同 run，恢复后查询 HTTP 200。恢复后池 `pool_size=1`、`pool_available=1`、`requests_waiting=0`。三个专用 Compose 项目清理后均为 0 容器、0 网络，未删卷。服务就绪 60 秒、HTTP 请求最长 15 秒、MCP 取消 120 秒、子 runner 清理 30 秒均有界。

脱敏数据与原始 summary/cleanup SHA-256：`reports/ip3-reliability-performance-public-2026-11-30.json`。原始矩阵文件保留于本地未跟踪 `.tmp/`，公开报告省略 run ID、问题、SQL、结果与路径。只采一轮；需重复样本和环境控制后，才能讨论延迟稳定性。

## 2026-11-30 安全发布分支取消重放修复

取消探针为每轮运行生成唯一 `Idempotency-Key`，避免旧的活动 run 让新探针只收到 202、随后观察不到本轮 replay。仅回移 IP-3 合成可靠性 runner 及其测试/Compose 依赖；未包含账本、gold、IP-4 数据或用户报告。既有公共宿主摘要由回归测试校验：运行中 replay 为 202、取消为 202、持久终态为 `cancelled`，三个专用 Compose 项目无容器/网络且不删卷。此前 `2b745d8` 摘要没有记录源码 SHA；本轮须在安全分支提交后重跑矩阵，再保存摘要 SHA 与提交 SHA 的绑定证明，不能追认旧运行绑定当前代码。

定向离线回归：`tests/test_ip3_compose_runner.py`、`tests/test_ip3_reliability_runner.py`、`tests/test_ip3_reliability_matrix.py`、`tests/test_ip3_http_probe.py`、`tests/test_ip3_postgres_fixture.py`、`tests/test_ip3_process_restart_probe.py`、`tests/test_ip3_host_matrix_evidence.py` 共 25 项通过。安全分支提交 `0c0f96e1a7cc91cf352476432336519372d2fa86` 上真实 Docker 合成宿主矩阵通过，summary 将该 SHA 记录为源码身份；取消运行中 replay 202、cancel 202、持久终态 `cancelled`。PostgreSQL outage/recovery 为 502/200，重启后状态为 `interrupted`。清理证明三专用 Compose 项目共 0 容器、0 网络，卷未删除。模型调用为 0。脱敏公开证明及原始 summary/cleanup 的 SHA-256 在 `reports/ip3-reliability-host-public-attestation-2026-11-30.json`；原始产物保留于未跟踪 `.tmp/`。此证据仅覆盖固定 planner 与合成 SQLite/PostgreSQL，不代表 Collector 集成、生产负载或 IP-4 双后端模型评测通过。

## 2026-11-14 请求超时的持久取消标记

API 请求等待超过 `request_timeout_seconds` 时此前只设置内存取消事件，`/runs/{id}` 的持久记录仍显示 `cancel_requested=false`。现在 504 返回前先尝试写入 RunStore 取消标记，再设置协作事件；若存储暂时不可用，仍发送内存取消信号。新增不启动 ASGI/asyncio 的同步 endpoint 回归：确认 504 后记录为 `running` 且 `cancel_requested=true`，释放固定阻塞 planner 后最终落为 `cancelled`；同一幂等键随后重放返回原 run 的 409，不会二次规划。真实供应商 SDK 是否响应取消信号仍需独立宿主验证；此改动只覆盖 API 与 RunStore 的协作取消语义。

## MCP 请求取消信号桥接

MCP 工具异步运行于 AnyIO worker thread。SDK 请求取消事件桥接为核心 `threading.Event`，分析核心在阶段边界检查并停止。取消不能中断已经在进行中的供应商 HTTP 请求；底层网络取消仍需供应商客户端验收。

真实取消桥接依赖 MCP SDK 2.0.0 的内部请求上下文：`Context.request_context.session._request_outbound.cancel_requested`。通知由 SDK dispatcher 关联到原工具请求；工具监视该事件并设置核心 `threading.Event`。升级 MCP SDK 时必须重验这个内部字段与取消语义。

2026-11-14 宿主 Compose 验收通过：stateful Streamable HTTP 使用真实 TCP 客户端发送取消通知。`client_cancel_received=true`、`core_cancel_event_observed=true`、`worker_finished=true`、`model_calls=0`，数据全为 synthetic。HTTP 幂等和并发 smoke 同轮通过；容器与网络均清理。报告在系统临时目录 `insightpilot-ip3-cancel-retry-20261114`。本机 Windows Python 3.14 的 asyncio loop 初始化会挂起，因此异步单元回归转在 Compose 的 Linux Python 3.12 镜像执行。取消不保证中断已发出的供应商 HTTP 请求，仍需供应商客户端单独验收。

## 幂等重放与限流次序

分析接口现在先认证、校验幂等键并查重，再对新工作计入每分钟限额。相同主体、幂等键与问题的重放返回原 run，不消耗新工作额度；不同问题仍返回 409。限流仍保护新建分析，超限返回 429。回归覆盖限额为每分钟 1 次时首请求和幂等重放成功、另一新请求被限流。取消、超时、容量信号量与 PostgreSQL 连接池保持原有测试边界；这些离线测试不能替代宿主 Postgres 集成。

## 本机 HTTP 基线（非 Compose）

固定规划器处理合成 SQLite 数据，规划延迟 150 ms。真实 Uvicorn HTTP 服务按并发 1、5、20 各发一轮同步 `/analysis` 请求。没有模型调用。p50/p95 含 429 快速拒绝，因此不等于成功分析的独立延迟分布；请求同步等待分析结果，也不是异步任务吞吐。

| 并发 | 请求 | 成功 | 429 | 503 | p50 | p95 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 1 | 0 | 0 | 209.027 ms | 209.027 ms |
| 5 | 5 | 5 | 0 | 0 | 224.398 ms | 234.743 ms |
| 20 | 20 | 8 | 12 | 0 | 13.390 ms | 261.613 ms |

20 并发时 8 个分析占满工作槽，12 个请求收到 429；没有 503。较低 p50 来自快速拒绝。

幂等重放返回相同 run ID 和 `Idempotency-Replay: true`；相同键换问题返回 409。现有运行时回归测试 25 项通过，覆盖速率限制、504 超时、协作取消、工作槽恢复、取消端点和 RunStore 生命周期。PostgreSQL 单连接池耗尽后恢复、statement timeout 后恢复见 `reports/ip1-ip2-postgres-acceptance-v1.json`。

## Compose 容器复验

`docker-compose.ip3.yml` 和 `Dockerfile.ip3` 只装载合成数据与固定规划器。2026-11-12 用户提供本机 Compose 成功运行结果：容器 healthy 后清理；并发 1 为 1/1 HTTP 200，p95 194.475ms；并发 5 为 5/5 HTTP 200，p95 210.985ms；并发 20 为 8/20 HTTP 200、12 个 429、0 个 503，p95 225.932ms（包含被拒绝请求）。幂等首请求与重放均 200、run_id 相同、重放头为 true；同 key 不同问题返回 409。使用 synthetic planner 与 SQLite，0 模型调用；不覆盖 PostgreSQL/RLS 或生产负载。证据见 `reports/ip3-docker-smoke-20261112.json`。

本机 Compose 验收结果：

在仓库根目录复跑：`.\scripts\run_ip3_compose.ps1`。脚本先检查 Docker Engine、Compose v2、Python venv、缓存的 `python:3.12-slim` 和当前项目容器；镜像缺失时不自动 pull。若端口 58080 被其他服务占用，Compose 启动会失败并进入 finally 清理本项目资源；手动停止命令为 `docker compose -f .\docker-compose.ip3.yml down`。不要添加 `-v`。

2026-11-13 离线宿主检查中，Docker CLI 存在，但 daemon pipe `//./pipe/dockerDesktopLinuxEngine` 返回 `Access is denied`。因此本轮无法读取 `python:3.12-slim` 镜像是否仍在本地，也无法确认当前 Compose 容器状态；没有启动或清理任何容器。此前 2026-11-12 用户提供的 healthy/HTTP smoke 记录仍是最近可用运行证据，不据此推断当前 Docker 状态。

| 检查 | 结果 |
| --- | --- |
| 幂等首请求 / 重放 | 200 / 200，同一 `run_id` |
| 幂等冲突 | 409 |
| 并发 1 / 5 | 全部 200 |
| 并发 20 | 8 个 200，12 个 429，0 个 503 |
| 后端 / 规划器 / 模型调用 | 合成 SQLite / 固定规划器 / 0 |
| 容器与网络 | 验收后清理 |

以上数字来自用户提供的本机运行结果。历史本机 HTTP 延迟数据仍见 `reports/ip3-http-acceptance-v1.json`，不作为 Compose 延迟证据；Compose 输出本次未归档延迟字段。

复现命令：

```powershell
.\scripts\run_ip3_compose.ps1
```

本次仅覆盖合成 SQLite 与固定规划器的一次 Compose 验收。结果不代表真实业务数据、模型能力、生产表现或一般性能提升。Docker 不可用时可运行 `scripts/smoke_local.py` 验证本机健康检查与只读查询；该冒烟不替代容器测量。

## Compose 强制进程终止与恢复（2026-11-11）

路线 IP-3 还要求主动终止运行中的服务进程。本轮新增 `docker-compose.ip3-restart.yml` 与 `scripts/verify_ip3_process_restart.py`，复用本机 `insightpilot-api-probe:latest`（Python 3.12.15，image ID 前缀 `e42bdb34efa5`），未构建或拉取镜像。环境只挂载源码目录，不挂载 `.env`；规划器固定等待 4 秒，数据为合成 SQLite，无模型或外部 API 调用。请求经 localhost 真实 HTTP 端口映射进入 FastAPI。

运行命令：

```powershell
.\.venv\Scripts\python.exe scripts\verify_ip3_process_restart.py
```

结果：运行中的幂等请求先以 202 重放并取得同一 `run_id`；对 API 容器发送 SIGKILL 后，客户端收到 `RemoteDisconnected`。Compose 启回同一个容器 ID，`RunStore` 恢复后 `/runs/{id}` 返回 `interrupted` 且无结果；同一幂等键重试返回 409 `result_unavailable`，没有重复执行。验收用时 6.688 秒；容器和专用网络清理成功。完整报告见 `reports/ip3-process-restart-acceptance.json`。

该验收只覆盖固定规划器、合成 SQLite 和一次强制进程终止；不证明 PostgreSQL 场景、模型请求中断、OpenTelemetry、持续负载或生产恢复能力。IP-3 仍部分完成。

## SQLite 故障注入与 PostgreSQL 连接池恢复（2026-11-11）

新增 `tests/test_ip3_database_recovery.py` 与 `scripts/verify_ip3_postgres_disconnect.py`。SQLite 回归用合成数据库、固定规划器和一次性故障注入器：首次查询阶段断连返回并持久化 `failed`；规划调用数为 1，证明无自动重试；相同幂等键重放原失败且不再规划；同键换问题返回 409；新键重试成功。另一项并发 API 回归在固定规划器执行期间请求取消，验证结果和持久运行状态均为 `cancelled`、`cancel_requested=true`，幂等重放不重复执行。Python 3.12 容器定向测试 2/2 通过。

PostgreSQL 回归在一次性 tmpfs PostgreSQL 16 容器中装入合成双租户 fixture，由管理员定向 `pg_terminate_backend` 断开应用连接池会话。池丢弃坏连接并重新连库，后续只读查询成功；报告为 `reports/ip3-postgres-disconnect.json`。脚本不会自动重试业务查询。

此轮没有在 PostgreSQL 整个服务停机期间经过 FastAPI 请求，因此 PostgreSQL 故障时 API `RunStore` 状态与幂等重放尚未端到端验证；也未测模型请求中断、OpenTelemetry、持续负载或生产恢复。仅验证 PostgreSQL 客户端会话被强制断开后的连接池恢复。没有使用项目 `.env`、客户数据或真实模型调用。

## PostgreSQL 服务停机、恢复与连接池重建（2026-11-11）

新增 `docker-compose.ip3-db-outage.yml`、`scripts/ip3_postgres_probe_app.py` 与 `scripts/verify_ip3_postgres_service_outage.py`。真实 HTTP API 使用固定规划器和合成退款数据；模型端点为不可达 dummy 地址，规划器计数器确认没有外部模型调用。PostgreSQL 16 使用隔离容器自身可写层；没有宿主机数据卷或 `.env`。数据库停机后对同一 PostgreSQL 容器执行 `start`，确保角色和 fixture 与原服务相同。

首次端到端重启检查失败：pool 在服务重新启动后持续尝试旧连接，且发现 tmpfs 会在容器停启时清空数据库目录。`PostgresQueryEngine` 现仅对自有池发生 psycopg `OperationalError` / `InterfaceError` 时，在当前失败请求返回后废弃旧池；下一请求惰性创建新池，不重放失败 SQL。调用方注入的池不由引擎关闭；SQL statement timeout (`57014`) 不触发池重建。新增回归覆盖连接错误重建、非连接错误与 statement timeout 保留池。

完整验收报告：`reports/ip3-postgres-service-outage.json`。步骤：基线查询 HTTP 200、planner 次数 1；`docker compose stop postgres` 后 API health 仍 200；查询以 HTTP 502 `failed` / `dataset` / `db_execution` / `database_execution` 持久化，规划器次数不变且模型调用数 0；同幂等键返回相同 `run_id` 和 replay 标记；`docker compose start postgres` 后直接连接探针成功，新分析 HTTP 200，planner 总次数 2，池可用连接由 0 回到 1。Compose `down --remove-orphans` 成功，无残留容器。定向 Python 3.12 回归 18/18 通过。

该数据库验收覆盖一次本机合成 PostgreSQL 服务停机和同容器恢复，不代表生产负载或 SLA。当时模型请求中断、OpenTelemetry 和持续负载尚未验收；离线 trace 验收见下节。IP-3 保持部分完成。未读取 `.env`，无客户数据及真实模型调用。

## OpenTelemetry 离线 trace 脱敏验收（2026-11-11）

新增可选 tracing seam：设置 `OTEL_EXPORTER_OTLP_ENDPOINT` 时，API 启动 OTLP/HTTP exporter 和 `BatchSpanProcessor`，API `analysis` span 包住 Agent `run` 子 span；关闭时执行 provider shutdown/flush。`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` 可覆盖 traces URL；否则从 endpoint 添加 `/v1/traces`。未设置 endpoint 时 API tracing 无操作。SDK 与 exporter 不加入默认依赖，需额外安装 `requirements-otel.txt`。span 只写 `run.id`、结果状态、失败阶段、固定错误分类与层级；不记录问题文本、异常文本、SQL、SQL 参数、tenant ID，也不自动记录 exception event。失败 status description 只用错误分类/阶段。Exporter 出错不会影响分析请求。

`tests/test_ip3_tracing.py` 用注入式内存 span exporter 对真实 FastAPI 测成功和数据库身份读取失败：均生成 API 父 span 与 Agent 子 span；成功标记 OK，失败标记 ERROR 并带 `database_execution` / `db_execution` 分类。Fake provider 验证 endpoint、批处理器挂载和 shutdown；endpoint 缺失时确认无操作。Exporter endpoint 使用 `.invalid`，没有真实 Collector 网络请求。断言覆盖问题标记、租户标记、日期 SQL 参数与地区参数均不出现在 span。Python 3.12 离线容器、源码只读挂载、网络关闭，trace、IP-3 故障恢复和查询引擎定向测试 15/15 通过；无真实模型调用。

该步骤先验证可选 OTLP 导出配置与脱敏契约；当时未连真实 Collector。实际 Collector 联通见下节。模型请求中断、采样/保留策略和生产导出链路仍未验收。

## 本机 OTel Collector 联通验收（2026-11-11）

本机已有官方 `otel/opentelemetry-collector-contrib:0.138.0` 镜像。新增 `docker-compose.ip3-otel-local.yml` 的 `otel-acceptance` profile、Collector 最小 OTLP/HTTP receiver + batch + debug exporter 配置，以及 `scripts/ip3_otel_probe_app.py` / `scripts/verify_ip3_otel_collector.py`。profile 使用 Compose `internal: true` 网络，无 host ports；API 和 Collector 不连外网。脚本固定使用 dummy LLM 配置和固定 planner，不挂载 `.env`，只装合成退款库。

可复现流程：将 `requirements-otel.txt` wheel 下载至仓库临时目录 `.tmp-ip3-otel-wheels`，再用 `--network none` 安装至 `.tmp-ip3-otel-packages`；运行验收脚本后删除两个目录。脚本只使用本机已有 Collector 镜像，镜像 tag 加 `pull_policy: never`；profile teardown 显式带 profile，检查 API/Collector 容器和内部网络均已清理。命令：

```powershell
New-Item -ItemType Directory -Force .tmp-ip3-otel-wheels, .tmp-ip3-otel-packages | Out-Null
docker run --rm --network bridge -v "${PWD}/requirements-otel.txt:/requirements-otel.txt:ro" -v "${PWD}/.tmp-ip3-otel-wheels:/wheels" insightpilot-api-probe:latest python -m pip download --dest /wheels -r /requirements-otel.txt
docker run --rm --network none -v "${PWD}:/workspace:ro" -v "${PWD}/.tmp-ip3-otel-wheels:/wheels:ro" -v "${PWD}/.tmp-ip3-otel-packages:/packages" insightpilot-api-probe:latest python -m pip install --no-index --find-links=/wheels --target=/packages -r /workspace/requirements-otel.txt
.\.venv\Scripts\python.exe scripts\verify_ip3_otel_collector.py
Remove-Item -Recurse -Force .tmp-ip3-otel-wheels, .tmp-ip3-otel-packages
```

实测 HTTP 分析 200 / `answered`，模型调用数 0。Collector 收到 1 条 trace、2 个 span：API root `insightpilot.api.analysis` 与 Agent child `insightpilot.agent.run`，同 trace ID，状态均为 answered。问题标记、测试 bearer token、租户标记、日期与地区参数均不在 Collector 输出。完整证据见 `reports/ip3-otel-collector.json`。临时 profile 及网络已移除；OpsPilot 容器 9 个，验收前后相同，未触碰。

这是本机官方 Collector 单次联通验收，不代表生产 Collector 部署、采样/保留策略或持续负载。模型请求中断仍未验收；IP-3 仍部分完成。

## 慢规划器超时与失败重放（2026-11-11）

新增 `test_model_timeout_persists_failure_and_idempotent_retry_does_not_replan`。可控 fake planner 进入等待后，API 请求超时返回 504；同键重放仍为运行中 202，没有启动第二次规划。释放 fake planner 后，它返回合成 `PlanError`；RunStore 持久化 `failed` / `planning`，结果不含 plan 或 rows。终态同键重试返回同一 `run_id` 的 502 已存失败，planner 调用数仍为 1。新幂等键发起后续请求则成功并持久化 `answered`，planner 调用数增至 2。测试没有真实模型调用，也没有伪答案。

同文件既有取消回归验证显式取消持久化 `cancelled`、同键重放不重复规划；进程重启验收 `reports/ip3-process-restart-acceptance.json` 验证遗留 `running` 变为 `interrupted`，同键重试返回 `result_unavailable` 而不重执行。Python 3.12 禁网容器中，IP-3 数据库恢复、S6 运行边界、S12 恢复回归共 23/23 通过。假 planner 只覆盖 API/RunStore 中断语义，不模拟供应商 SDK 的底层网络取消。IP-3 仍部分完成。

## 2026-11-13 Compose runner 修复与冒烟尝试

Compose runner 固定独立项目名，先检查配置和遗留容器，再用 `build --pull` 构建基础镜像；启动后等待健康状态，退出时只清理该项目容器/网络，不删卷。UTF-8 BOM 保留，兼容 Windows PowerShell 5.1。Docker Hub token 请求超时，构建未完成、容器未启动；详见 `reports/ip3-docker-smoke-20261113.json`。PowerShell parser/runner 行为测试覆盖脚本格式、构建顺序、隔离与清理。IP-3 live smoke 仍 pending，未调用模型。

## 2026-11-13 取消与事件登记竞态

审查确认幂等键以 principal scope 后哈希入库；SQLite `BEGIN IMMEDIATE` 与唯一索引保证同键同问题只建一个 run；不同问题复用同键返回冲突。超时先返回 HTTP 504 并置取消事件，worker 终结后持久化失败/取消结果；进程重启把遗留 `running` 标为 `interrupted`。

修复一个取消窗口：run 已持久化为 `running`、内存取消事件尚未登记时，取消请求会保存 `cancel_requested=1`，但旧代码丢失事件通知。事件登记后现在重读持久标记并补设事件。新增 Event barrier 纯进程回归：在该窗口请求取消，worker 观察取消并持久化终态；同键重放仍指向原 run，planner 只执行一次，查询执行数为零。该定向回归通过。

尝试运行现有 TestClient API 回归时，Windows Python 3.14 在 `asyncio.new_event_loop()` 的本地 socketpair 初始化处挂起，测试未进入断言；Selector loop 也无法初始化。未启 Docker、模型或外部服务。PostgreSQL/RLS 与并发负载仍待宿主联调。

## 2026-11-13 宿主 Compose、API 与 RLS 验收

PowerShell Parser 与 UTF-8 BOM 检查通过。首次 runner 强制刷新基础镜像时，Docker Hub token 请求超时；本机随后确认 `python:3.12-slim` 已缓存，runner 改为缓存存在时 `build --pull=false`、缺失时才拉取。第二次宿主运行构建通过（pip 层命中缓存），Compose health 为 healthy，真实 HTTP API smoke 通过，0 模型调用。幂等首次/重放均 200 且 run ID 一致，冲突 409；并发 1/5/20 分别返回 1/1、5/5、8/20 个 200，20 并发另有预期 12 个 429、0 个 503。脚本 down 已移除专用容器与网络。明细见 `reports/ip3-compose-http-20261113.json`。

独立 PostgreSQL/RLS runner 也已通过：PostgreSQL 经 FastAPI/InsightPilot/PostgresQueryEngine 跑冻结 synthetic cases，tenant-a、tenant-b 各 12/12；缺失 tenant 被拒，DML 被拒，statement timeout 与连接池耗尽/恢复均符合预期，数值经独立 SQLite gold 核验。runner stop 发出警告；随后只读检查确认本次专用容器已 `Exited (0)`，再移除该容器，未删卷。RLS 详情见 `reports/ip4-postgres-verification.json`。

本次 `tests.test_ip3_database_recovery` 5/5 通过，含取消事件登记竞态、并发同键只保留一个可执行 run、取消/超时重放和数据库失败恢复。Compose 负载仅为合成 SQLite 上最多 20 个短 burst，不是持续并发验收；PostgreSQL RLS corpus 固定为每租户 12 题、顺序执行。

首次 registry token 超时与宿主权限边界、Compose HTTP、RLS、清理及负载限制汇总见 `reports/ip3-host-integration-20261113.json`。此前“TestClient 无法初始化”的默认沙箱尝试已由宿主权限 API 回归通过覆盖。

## 2026-11-15 当前 Compose / MCP 宿主复验

统一入口 `scripts/run_ip1_ip3_host_validation.ps1` 报告 IP-3 passed，`model_calls=0`，结束后没有残留 InsightPilot 容器。HTTP 测试使用固定 synthetic planner（150 ms）和 synthetic SQLite，不调用模型：并发 1 为 1/1 个 200；并发 5 为 5/5 个 200；并发 20 为 8 个 200、12 个预期 429、0 个 503。幂等重放返回同一 run_id，冲突返回 409。P95 包含 429 请求；这是一组短突发，不是持续吞吐或生产 SLA。

MCP Streamable HTTP 取消测试确认 client cancel 到达核心、取消事件被观察、worker 正常结束。宿主摘要和逐项 JSON 见 `reports/host-validation-ip1-ip3-2026-11-15/`；manifest SHA-256 为 `23f6b264ad119315dc68321e0cce7afa71a2380e4bddced6809fb006bab7d738`。旧 pending 条目描述较早的网络失败；当前复验通过，但生产 Collector、真实模型中断和持续负载仍未验收。

附加本轮复现的离线回归：`tests/test_ip3_mcp_cancellation.py tests/test_ip3_database_recovery.py` 为 8/8，另两组共 13/13；合计 21/21，出现 10 条 FastAPI `on_event` 弃用警告。受限执行首次停在 Windows 本地 socket 初始化，未计通过；提权后同组 8 项全部通过。宿主 runner 本身也报告 IP-3 passed。

## 2026-11-15 服务可靠性故障审计

审查 API 请求超时/协作取消、RunStore 持久失败、同键并发幂等、重放不重复执行、租户隔离、request ID、速率/并发上限；SQLite 查询有只读连接、2 秒超时、VM 指令预算与 100 行限制。PostgreSQL 池上限为 8，获取连接超时 5 秒，语句超时默认 2 秒；池耗尽、statement timeout、服务停机及恢复已有合成 PostgreSQL 验收证据，见 `reports/ip4-postgres-verification.json`、`reports/ip3-postgres-service-outage.json`。

本轮强化 `test_sqlite_disconnect_is_terminal_idempotent_and_new_run_recovers`：注入一次 SQLite 执行断连，断言 502 可诊断、`X-Request-ID` 与 `run_id` 一致、错误类别明确且无答案/行数据；失败同键重放和换题冲突不再规划或执行查询；新键恢复成功，执行计数只增加一次。租户越权读取/取消仍由 `tests/test_api_tenant_identity.py` 覆盖。故障报告为 `reports/ip3-reliability-fault-audit-2026-11-15.json`。

本机定向回归通过 2/2。第一次受限执行停在 Windows asyncio socketpair 初始化；在本机授权运行后测试进入断言并通过。没有启动 Docker、模型、外部服务，也没有读取 `.env`。本轮未覆盖真实供应商 HTTP 取消、长时间持续负载、真实生产 Collector 配置或生产数据；连接池耗尽结论引用既有隔离合成 PostgreSQL 报告，不代表生产容量或 SLA。

## 2026-11-16 IP-3 错误分类复核

离线复核确认同键幂等、并发去重、取消标记、请求超时、429 限流及连接池断开/恢复已有针对性回归。发现数据身份读取路径把 PostgreSQL `42501`（权限拒绝）按 `42*` 通配规则归为 `schema_error`；普通查询路径则已正确返回 `permission_denied`。这会让 API 在 dataset 阶段把 RLS/列权限配置错误报告成 schema 问题。

现将 `42501` 单独映射到 `permission_denied`，保留缺表/缺列的 `schema_error` 映射。新增 SQLSTATE 回归覆盖该分支；`tests/test_query_engine.py` 与 `tests/test_ip3_database_recovery.py` 共 `18 passed`。本次只做离线测试，没有连接 PostgreSQL、调用模型或读取 gold。此前各类 API 生命周期验证仍按已有报告描述，不将本次小修复外推为生产可靠性证明。

## 2026-11-15 IP-3 本地复核边界

Compose runner、宿主入口和 Docker smoke 报告解析的离线测试通过 9/9。尝试运行 `scripts/load_api.py` 的固定合成负载时，20 并发 `TestClient` 测试在 30 秒内没有输出或报告；进程已中断，该次没有负载结果。该脚本走进程内 TestClient，不是 TCP HTTP 测试。

本轮 Docker daemon 返回 `permission denied while trying to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine`，所以未能检查本地镜像，也未启动容器或拉取镜像。镜像可用性未知。既有 `reports/host-validation-ip1-ip3-2026-11-15/ip3-compose-http.json` 记录了 Compose 真实 HTTP 合成验收通过，但不是本轮新跑的结果；本轮记录见 `reports/ip3-local-recheck-2026-11-15.json`。模型调用 0，未使用真实数据。

在有权限访问 Docker Desktop 的项目根目录，可用以下命令先检查 daemon 和本地基础镜像；任一检查失败都会停止，不会拉取镜像：

```powershell
$ErrorActionPreference = 'Stop'
& docker version --format '{{.Server.Version}}'
if ($LASTEXITCODE -ne 0) { throw 'Docker daemon unavailable; stopped without pulling images.' }
& docker image inspect python:3.12-slim --format '{{.Id}}' 2>$null
if ($LASTEXITCODE -ne 0) { throw 'python:3.12-slim is not cached locally; stopped without pulling images.' }
.\scripts\run_ip3_compose.ps1 -ArtifactDirectory ('.tmp\ip3-compose-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
```

runner 的构建仍可能访问 Python 包源，除非所需构建层已缓存。此门禁只保证 Docker 基础镜像缺失时不会自动拉取。

## 2026-11-15 宿主 Compose 复验补记

用户随后在有权限的宿主用唯一目录 `.tmp/ip3-compose-host-11df9d5f66dd403192f2242b571b5b1a` 执行 Compose runner。只读核对该目录三份产物并独立断言：Compose HTTP 幂等首次/重放 200、同键冲突 409；并发 1 为 1/1 个 200，并发 5 为 5/5 个 200，并发 20 为 8 个 200、12 个 429、0 个 503。MCP Streamable HTTP 取消报告中 client/core/worker 三项均为 true。HTTP 总计 26 个请求、14 个 200 和 12 个 429；模型调用 0，只用合成数据。Compose 构建和启动通过、清理后无容器是用户报告；当前会话 Docker daemon 仍拒绝访问，未能独立复查清理或镜像拉取历史。

MCP 日志有取消后的 SSE `ClosedResourceError`，同时记录 session DELETE 返回 200，保存报告的取消完成标记均通过。负载是短突发，不代表持续吞吐或生产 SLA。产物 SHA-256 与复核详情见 `reports/ip3-local-recheck-2026-11-15.json`。先前 TestClient 进程内负载仍未完成，不计入本次 Compose HTTP 结果。

## 2026-11-16 IP-3 全项离线复核

按升级路线逐项核对：同主体幂等键与问题哈希、`BEGIN IMMEDIATE` 并发去重、异题冲突、运行中取消、请求/SQL 超时、429 速率与并发上限、503 RunStore/worker 故障、502 数据库错误，以及连接池坏连接后的惰性重建。取消和超时后 RunStore 状态由测试确认；pool 生命周期与 SQLSTATE 由 fake pool 回归确认。PostgreSQL 池耗尽和恢复沿用既有隔离合成报告，本次按要求不启动容器，因此不算本次实测。

发现无效幂等键和同键异题冲突响应缺少 `run_id` / `X-Request-ID`。现两条 422/409 拒绝响应都返回匹配 ID；回归确认不会规划。新增限流回归确认同键重放不消耗新任务额度，下一条无键请求返回 429 与 `Retry-After`；RunStore 启动故障返回 503、带匹配 ID 且不调用规划器。

IP-3 定向组：`48 passed`、7 个 subtests。全量 `tests/` 受禁止读取 gold 限制，排除 32 个引用 gold 的模块后运行其余离线测试：`146 passed, 1 skipped, 50 subtests passed`。唯一 skip 为需显式启用 PostgreSQL 的集成测试。无模型请求、无外网、无容器。此结果是 gold-free 子集，不等于完整 `tests/` 全套通过，也不代表生产 SLA。

## 2026-11-30 IP-3 公共 manifest 缺失 ID 校验

宿主矩阵摘要没有 run/trace/span ID。公共 manifest 必须将三项保留为 null，并将 `identifier_status` 标为 `blocked_not_recorded_in_summary`。新增 fail-closed validator 与纯内存合成负例；若把独立 Collector trace 的 run ID 填进矩阵项，或把缺失字段标成 recorded，校验失败。

## 2026-11-30 §8.1 provenance fail-closed 补强

复核发现 IP-3 public manifest validator 只检查 ID，未约束 dataset/split/model/prompt/tool/runtime/scorer 和成本估算字段；宿主公共摘要也未逐项表达这些 provenance 缺口。现 validator 要求矩阵与 Collector 记录都带固定字段集及逐字段状态；来源未记录的值必须为 null+blocked，未知成本必须为 null+blocked/unmeasured。真实存在的 Collector IDs 需标记 recorded，不能借给矩阵记录。公开摘要现显式列出 run/trace/span ID 为 null+blocked，并将 dataset/split/model/prompt/tool/runtime/scorer 与成本估算标为 null+blocked/unmeasured；不从别的运行、报告或目录推断补值。

新增纯合成负例覆盖缺字段、把缺失成本标成 estimated、把未知模型声称 recorded、以及缺数据却声称 dataset 已记录。未读取 Gold、账单或业务查询数据；没有模型调用。此校验只证明公共字段 fail-closed，不增加宿主矩阵的源码/运行身份，也不证明 Collector 集成或 IP-4 评测完成。

## 2026-11-30 取消竞态复核与 HTTP 组件复验

复核发现取消探针已有确定性 gate：worker 进入 planner 后保持运行；探针先观测 gate，再要求同一幂等键重放为 running/202，之后才发取消请求。`test_initial_202_race_after_gate_is_not_mistaken_for_replay` 保留早到的初始 202 为失败；新增 `test_cancel_request_202_is_not_accepted_as_terminal_cancellation`，确保取消接口的 202 不能冒充最终 cancelled。终态仍要求 analysis 409、状态 cancelled、持久状态 cancelled 和 cancel_requested=true；未放宽矩阵门槛。

本轮以本地既有镜像实跑 HTTP 组件，镜像内 `ip3_probe_app.py`、API、RunStore 与 seed 哈希和当前源码匹配。幂等首发/重放 200 且 run_id 相同、重放标记 true，异题冲突 409。取消重放在 gate 持有时为 202，取消请求为 202；释放后终态 HTTP 409/cancelled，RunStore 也是 cancelled。并发 1：1 个 200；并发 5：5 个 200；并发 20：8 个 200、12 个预期 429、0 个 503。模型调用 0。专用容器/网络清理通过，残留均为 0，未删卷。报告留在本机 `.tmp/ip3-cancel-idempotency-rerun-467a740a75644856a90214f53925c4e1/`；未复制原始请求 ID 或查询内容到跟踪文件。

为完整矩阵复跑，可靠性 runner 新增本地镜像模式：只使用已存在镜像，并先比对镜像内关键源码 SHA；Compose 显式使用空 env 文件，避免隐式读取项目 `.env`。PostgreSQL outage verifier 改为把合成 fixture 的数据库准备交给现有应用镜像执行，宿主仅依赖标准库；Compose 只读挂载准备脚本和 bootstrap SQL。本轮用户要求暂停后续 Docker/Compose 测试，因此 DB outage/recovery、process restart 与完整矩阵尚未复跑；这些改动当前只通过离线契约测试，不能宣称完整矩阵通过。

本安全发布线从 `origin/master` 提交 `236379f` 创建。后续 fetch 成功，远端 `master` 仍为该提交；远端尚无 `ip3-manifest-safe-release` 分支。

## 2026-11-30 IP-3 宿主实跑证据与发布边界

真实 Docker 合成宿主矩阵的脱敏摘要：`reports/ip3-reliability-host-public-summary-2026-11-30.json`。原始 summary、HTTP、PostgreSQL、restart 与 cleanup 产物保留在相邻本地工作区 `.tmp/ip3-cancel-retest-elevated-d85acd80051a4e93be474eb3e7aa46ae/`；摘要含各原始文件 SHA-256，可核对本机证据。矩阵状态 passed，取消阶段先观察 running replay 202，再接受取消 202，终态 HTTP 409 / cancelled；清理证明三个专用项目均为 0 容器、0 网络，未删卷。全程模型/API 外呼为 0。

原始矩阵没有记录 `git_sha`，因此摘要把源码身份留为 null/blocked，不能据此宣称该报告绑定到本安全分支。当前发布线仅含 IP-3 manifest validator 与纯合成负例；本轮取消键修复尚未安全移植到这条旧基线。远端 branch 目标不存在，暂不创建/推送，等待把完整 IP-3 probe 支撑代码安全回移并绑定可复现证据。该矩阵为有限合成样本，不证明生产 SLA；IP-4 双后端模型评测仍未完成。

## 2026-12-01 矩阵复跑尝试

取消 replay 的 fail-closed gate 和“初始 202 不能当 replay”回归已在 `56ae041`；本轮 IP-3 取消/runner 定向测试通过。已拉取获批基础镜像：`python:3.12-slim` digest `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`，`postgres:16-alpine` digest `sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d`。

矩阵在应用容器启动前失败：本地没有 `insightpilot-api-probe:latest`，入口要求只用现有应用镜像。本轮没有构建镜像或安装包。失败尝试的 cleanup 报告确认三个专用 Compose 项目均为 0 容器、0 网络；Docker 原有 9 个活动容器未触碰，未删卷。因此没有新的宿主取消验收结果。完整复跑门槛：在允许准备应用镜像依赖后构建镜像，再重跑同一矩阵。

## 2026-12-01 IP-3 完整宿主矩阵复验

修复 PowerShell 5.1 子进程诊断丢失：`Invoke-LoggedProcess` 用隐藏窗口启动进程，等待完成并读取 stdout/stderr 文件；输出先脱敏再归档，失败按真实退出码 fail closed。HTTP probe 与矩阵子进程统一该捕获方式。新增多行 traceback、合成凭据脱敏和非零退出码回归。

矩阵绑定源码提交 `77d570c5f379fc67dbba6abf09225cc370fd836a`，状态 `passed`，`synthetic_only=true`，`model_calls=0`。幂等首发/重放均 200 且 run_id 相同；取消重放先观测 202，取消请求 202，最终状态为 cancelled；并发 1/5/20 分别为 1/0/0、5/0/0、8/12/0 个 200/429/503；PostgreSQL outage/recovery 为 502/200；重启后状态为 interrupted。清理报告确认三个专用 Compose 项目容器和网络均为 0，未删卷。摘要与清理证明：`reports/ip3-reliability-host-public-summary-2026-12-01.json`、`reports/ip3-reliability-host-cleanup-2026-12-01.json`；完整临时证据保留在本地 `.tmp/`，不纳入提交。

离线定向测试 `tests/test_ip3_compose_runner.py tests/test_ip3_reliability_runner.py tests/test_ip3_http_probe.py tests/test_ip3_reliability_matrix.py`：`22 passed`。该矩阵是固定 planner/合成数据的本地 Docker 宿主验证，不证明生产 SLA，也不代表 IP-4 双后端模型评测完成。远端安全分支复核受 Windows OpenSSH `NtCreateDirectoryObject ... 0xC0000022` 阻断；本轮不推送。

## 2026-12-02 IP-3 宿主矩阵复验

从安全分支提交 `c5111dbe981ae4a273bac52d118bc75399162080` 运行完整合成矩阵。状态 `passed`；外部模型/API 调用 0。固定本地 planner 的计数是测试替身调用，不是供应商请求。

并发 1/5/20 分别有 1/1、5/5、8/20 个成功请求；20 并发其余 12 个请求按并发上限返回 429，503 为 0。P95 分别为 190.65、236.568、239.05 ms；所有 26 个请求均与运行记录匹配。最后一个 P95 包含被限流响应。矩阵还验证同键重放、冲突拒绝、取消终态持久化、PostgreSQL 断连/停服后的恢复，以及进程重启后 `interrupted` 与同键 409。

本轮取消探针允许 gate 释放前出现一次初始 202，但随后仍必须确认同键 replay，轮询持久状态直至终态，并要求 `final_terminal_observed=true`、HTTP 409、状态 `cancelled`。这避免把取消请求的 202 当作取消完成。清理检查通过：三个 IP-3 专用 Compose 项目的容器和网络均为 0；卷保留。正式报告 `reports/ip3-reliability-matrix-2026-12-02-r4.json` 只保存合成范围、聚合状态和性能数值，不含 run/trace ID、问题、SQL 或查询结果。原始宿主产物仍留在本机 `.tmp/`，没有纳入提交。

这是绑定单一源码 SHA 的本机合成 Docker 运行，不证明持续吞吐、生产 SLA 或 IP-4 模型效果。20 并发 P95 受 12 个 429 样本影响，不能与成功请求延迟等同。

## 2026-12-02 安全分支复跑与最新报告

根会话在 `7b35444` 上再次运行完整矩阵，状态 passed，模型/API 外呼均为 0。并发 1/5/20 成功数为 1/1、5/5、8/20；429 数为 0/0/12，503 均为 0；P95 为 199.494/199.769/222.405 ms。取消请求先返回 202，之后观察到持久终态 409 `cancelled`；PostgreSQL 故障/恢复为 502/200；重启后状态 `interrupted`。三组专用 Compose 容器和网络均为 0，卷保留。

脱敏报告 `reports/ip3-reliability-matrix-2026-12-02-r5.json` 绑定 `7b35444`，删除全部 run ID 和本机路径，只保留汇总状态、计数、延迟、源码 SHA 与样本限制。完整宿主产物保留在用户临时目录，不纳入仓库。该单次合成运行不代表持续吞吐、模型质量或生产 SLA。

## 2026-12-02 用户宿主 HTTP 矩阵回报

用户回传的汇总 `reports/ip3-reliability-matrix-2026-12-02-r6-user-host.json` 标记为 `passed_as_reported_by_user_host`，来源 `user_host_output`，绑定旧源码 SHA `489d5f676c13f9f53f7182db0e1e68ae8fc1e711`。HTTP 并发 1/5/20 分别成功 1/1、5/5、8/20；20 并发另有 12 个预期限流 429、0 个 503，20/20 请求 ID 匹配。幂等、取消 replay 终态、PostgreSQL outage/recovery、进程重启检查均报告通过。3 个专用项目清理后容器/网络均为 0，卷保留；模型与外部 API 调用均为 0。

这是用户终端摘要，原始 artifact 未在本工作树独立复核；不能声称更晚 HEAD 已重跑。它补充 IP-3 API HTTP 宿主证据，不验证 S7 50k 数据路径、生产 SLA 或持续负载。20 并发 P95 不在此摘要中，不补猜延迟值。
