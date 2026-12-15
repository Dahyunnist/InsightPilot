# InsightPilot 五分钟演示

## 新版离线对话与异常恢复

在仓库根目录打开新的 PowerShell 窗口。已有项目环境可跳过安装。新环境需要预先备好依赖，下列安装命令仅在允许下载时执行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

离线演示用临时 S0 合成库，显式会话无需模型配置。第一条演示命令可独立运行。交互示例另建唯一文件，避免种子脚本覆盖已有数据库。

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m scripts.dialogue_demo
$id = [guid]::NewGuid().ToString('N')
$env:INSIGHTPILOT_DATABASE_PATH = "data/demo-$id.sqlite"
& $py -c "import os; from data.seed import create_database; create_database(os.environ['INSIGHTPILOT_DATABASE_PATH'])"
& $py -m insightpilot.cli --session $id --version 0 '华东按渠道退款率'
& $py -m insightpilot.cli --session $id --version 1 '金额率'
& $py -m insightpilot.cli --session $id --version 2 '2026年10月'
& $py -m insightpilot.cli --session $id --version 1 '订单率'
& $py -m insightpilot.cli --session $id --version 3 '改成11月'
& $py -m insightpilot.cli --session $id
```

第四次请求故意提交旧版本，应提示冲突。确认条件后按当前版本重试。交互中输入“删除分组”移除维度，`/cancel` 放弃待补信息并保留上次成功条件，`/clear` 或 `/new` 清空条件，`/exit` 退出。单轮可加 `--json` 查看版本。权限变化或空闲 30 分钟后，用新 ID 重建会话。权限不足时请管理员确认访问范围。此示例要求本地具备退款读取权限和华东可见性。

## 获批后才使用模型

以下是已有单轮 CLI 的独立示例，本轮未执行。保留上方合成库路径，由获授权的运行环境提供 LLM_API_KEY、LLM_BASE_URL、LLM_MODEL。先核验服务商余额、项目账本、单次最坏费用、出站内容和批准范围。缺一项即停。禁止使用生产库，禁止粘贴密钥。超时先查请求记录和计费，再决定是否重试。

```powershell
$env:INSIGHTPILOT_DATABASE_URL = ''
& $py -m insightpilot.cli '2026-10-05 到 2026-10-11 华东退款金额率是多少？'
```

单问演示不能替代四组模型实验。下文为原服务演示流程，需要另行配置服务和权限。

完整安装、API/MCP 启动和评测复现步骤见 [快速启动与复现](quickstart-evaluation.md)。

## 演示顺序

1. **0:00–0:45**：展示企业合成数据、UTC 日期和批准退款指标定义。
2. **0:45–1:40**：调用 API 问明确日期与地区的金额率；展示计划、SQL 参数和独立复核。
3. **1:40–2:20**：问含糊的“退款率”；展示澄清，不替用户选订单率或金额率。
4. **2:20–3:00**：请求手机号或提示注入；展示 guard 拒绝且不调用模型。
5. **3:00–3:50**：连接 MCP，查看 `analyze_refund` 与指标目录，再运行同一分析。
6. **3:50–4:30**：展示 run 查询、脱敏记录、失败状态与重启恢复测试。
7. **4:30–5:00**：展示 v4 模型臂和规则基线，分别说明实际模型回答、guard、澄清与拒绝分母。

只展示 [当前评测报告](../reports/current-benchmark/evaluation.md) 的实测数字。小样本合成集不证明生产可靠性或泛化。
