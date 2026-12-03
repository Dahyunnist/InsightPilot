# IP1 PostgreSQL RLS 宿主验收

`-CanaryOnly` 是独立的合成 RLS 步骤：只建角色、单张带两个随机标记的 canary 表，检查 tenant-a/tenant-b/缺失/未知上下文、复用连接、DML/DDL 拒绝；随后 finally 清理专用容器与网络，不删除卷。该路径不读取 IP4 blind/gold，也不加载真实数据。必须提供不存在的 `-ArtifactDirectory`。若安全 worktree 没有 `.venv`，可设置 `IP1_PYTHON` 指向已有项目解释器。

命令示例：`$env:IP1_PYTHON='C:\path\to\python.exe'; .\scripts\run_ip1_rls.ps1 -Execute -ConfirmDatabaseCreation -CanaryOnly -ArtifactDirectory .tmp\ip1-rls-canary-unique`。仅在本机 PostgreSQL 镜像已存在时运行；不会自动拉取镜像。

2026-11-30 新增 fail-closed canary gate：任一租户看到另一租户标记、reader 可执行 DML/DDL、角色有 superuser/BYPASSRLS、缺失/未知租户看到行，或连接复用隔离失败，均判失败。首轮宿主尝试误走完整 synthetic fixture loader，因安全 worktree fixture 缺少 `orders` 表而失败；未进入 blind/gold verifier。失败目录与启动日志保留在本地 `.tmp/`。之后 canary-only 初始化直接创建两个受限角色，不读 SQLite fixture。独立 Docker canary 随后通过：tenant-a/b 各只见 1 个标记，缺失/未知上下文见 0 行；同一 PostgreSQL backend 复用；DML 和 DDL 均被拒绝；角色无 superuser/BYPASSRLS；模型调用 0。离线 canary/runner 静态回归 12 passed、10 subtests passed。未采集性能延迟，不报告 p50/p95；未运行完整 IP-1 verifier，故不宣称完整 IP-1 验收。

`scripts/run_ip1_rls.ps1` 只使用合成 PostgreSQL Compose 服务。缺省密码由本次 PowerShell 进程临时生成，不读取 `.env`；结束时只停止 `postgres` 服务，不删除卷。Docker daemon 不可用时脚本非零退出并提示启动 Docker Desktop。

静态回归核对 runner 清理范围及 RLS SQL 的 ENABLE/FORCE、tenant context 和只读角色。此处不代表宿主 PostgreSQL/RLS 已通过；需在仓库根目录运行 `.\scripts\run_ip1_rls.ps1` 并检查退出码与验收报告。

## 宿主操作与清理

在仓库根目录运行 `.\scripts\run_ip1_rls.ps1` 默认只做 dry-run。宿主验收命令：`.\scripts\run_ip1_rls.ps1 -Execute -ConfirmDatabaseCreation`。Runner 先拒绝同名容器，再设置进程级临时凭据；创建合成库后先运行 `prepare_ip4_postgres.py`，再运行 RLS verifier。finally 只停止本次目标服务，不删除卷。即使 up 返回失败，也会尝试 stop；stop 失败只输出通用警告，不覆盖原错误。静态测试命令：`.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_ip1_rls_runner.py'`。静态测试核顺序、环境变量恢复路径与清理边界；未运行 Docker 宿主集成。验收证据需含两租户隔离、无 tenant 拒绝、DDL/DML 拒绝、超时与池恢复；不要粘贴密码或 DSN。

本机可独立运行 `tests/test_ip1_rls_config_guard.ps1`，覆盖 loopback 正确绑定、非回环地址、错误端口和无效 JSON；该测试不启动容器。
