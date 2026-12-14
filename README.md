# InsightPilot

“华东上周的退款率是多少？”按退款订单数算，和按退款金额算，答案可能相差很大。InsightPilot 先确定指标口径、日期和筛选条件，再执行受约束的只读查询，让分析结果可以独立复算。

[数据字典](docs/data-dictionary.md) · [API 与 MCP 接入](docs/quickstart-evaluation.md) · [演示指南](docs/demo.md)

## 本地运行

使用 Python 3.11 或更高版本。先用自带的合成数据跑通本地查询，无需数据库服务或模型密钥。 以下命令使用 PowerShell。

```powershell
git clone https://github.com/Dahyunnist/InsightPilot.git
cd InsightPilot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## 先验证一个数字

```powershell
python scripts/smoke_local.py
```

脚本会临时生成数据、启动本地 API，再用独立 SQL 复算金额退款率。终端会打印分子、分母和比值。看到「答案与独立 SQL 一致；模型调用：0」即表示本地查询链路正常。

## 用自然语言查询

在项目根目录创建 `.env`，填入模型服务的 `LLM_API_KEY`、`LLM_BASE_URL` 和 `LLM_MODEL`。以下查询会调用模型。

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
python data/seed.py
python -m insightpilot.cli "2026-10-05 到 2026-10-11 华东金额退款率是多少？"
```

把「金额退款率」改成「退款率」，观察系统是否会要求区分订单和金额口径。核对答案时，重点看指标版本、时间范围和 SQL 参数。

## 接入应用

```powershell
python -m insightpilot.api_server
```

本地分析接口为 `POST http://127.0.0.1:8000/analysis`。鉴权、请求示例和 MCP 配置见[接入指南](docs/quickstart-evaluation.md)。

需要更大数据量时，可运行 `python -m data.enterprise_seed` 生成 50,000 单合成数据，再按[数据契约](docs/enterprise-data-contract.md)切换数据库。运行记录可能包含 SQL、参数和业务结果，按敏感数据管理。

---

[开发记录与评测说明](DEVELOPMENT.md)
