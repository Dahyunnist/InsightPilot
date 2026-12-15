# InsightPilot

“华东上周的退款率是多少？”按退款订单数算，和按退款金额算，答案可能相差很大。InsightPilot 先确定指标口径、日期和筛选条件，再执行受约束的只读查询，让分析结果可以独立复算。

[数据字典](docs/data-dictionary.md) · [API 与 MCP 接入](docs/quickstart-evaluation.md) · [演示指南](docs/demo.md)

## 离线退款对话

在已安装依赖的仓库根目录执行 `python -m scripts.dialogue_demo`。演示会先问清订单率或金额率，再追问日期。回复“改成11月”会保留地区和分组。权限不足时提示检查授权，不代替用户扩大权限。

使用合成库交互请看[演示和恢复步骤](docs/demo.md)。`--session` 启用本机规则会话，原单轮 CLI、API、MCP 保持各自入口。[九题离线复测](reports/upgrade-evaluation/README.md)中，两种带澄清的脚本各通过 9/9，未调用模型。详见[架构决策](docs/adr-dialogue-v2.md)。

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

### 在终端里连续提问

准备好本地数据库和模型配置后，在项目根目录运行 `python -m insightpilot.cli`。试着输入“上周华东的退款率是多少？”，按提示回复“2026-10-05 到 2026-10-11”，再选“1”按订单数算或“2”按金额算。查完后可以继续输入“按渠道分组”。终端会显示补全后的问题，再执行查询。

`/metrics` 列出权限范围内的指标，`/details` 显示上次结果的计算口径，`/new` 清除追问上下文，`/exit` 退出。直接传入问题也会得到中文回答。需要原始结构化结果的脚本请使用 `python -m insightpilot.cli --json "2026-10-05 到 2026-10-11 华东退款金额率是多少？"`。

本地 CLI 沿用显式配置的 `INSIGHTPILOT_API_SCOPES` 和 `INSIGHTPILOT_API_REGION`。未设置时沿用本地全目录和无地区限制的行为。共享环境应通过有身份认证的 API 访问，本地环境变量无法替代服务端授权。

## 接入应用

```powershell
python -m insightpilot.api_server
```

本地分析接口为 `POST http://127.0.0.1:8000/analysis`。鉴权、请求示例和 MCP 配置见[接入指南](docs/quickstart-evaluation.md)。

需要更大数据量时，可运行 `python -m data.enterprise_seed` 生成 50,000 单合成数据，再按[数据契约](docs/enterprise-data-contract.md)切换数据库。运行记录可能包含 SQL、参数和业务结果，按敏感数据管理。

---

[开发记录与评测说明](DEVELOPMENT.md)
