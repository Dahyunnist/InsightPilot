"""Interactive and single-question terminal for the shared read-only core."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .agent import build_core
from .config import load_settings
from .metrics import required_access_scopes
from .runner import QueryExecutionError
from .terminal import EXAMPLE, clean, follow_up, regroup, render

HELP = """直接输入问题，或使用以下命令
  /metrics   查看可用指标       /details   查看上次结果的计算口径
  /new       放弃当前追问       /exit      退出
  /help      查看帮助           Ctrl+C     取消当前输入或分析

查完后可直接说“按渠道分组”或“按品类看”。
例如：""" + EXAMPLE


def style(text, code):
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb":
        return f"\033[{code}m{text}\033[0m"
    return text


class Session:
    def __init__(self, app):
        self.app = app
        self.region = os.getenv("INSIGHTPILOT_API_REGION") or None
        configured = os.getenv("INSIGHTPILOT_API_SCOPES")
        self.scopes = None if configured is None else tuple(sorted({
            item.strip() for item in configured.split(",") if item.strip()
        }))
        self.catalog = {key: metric for key, metric in app.metric_catalog.items()
                        if self.scopes is None or set(metric.access_scopes).issubset(self.scopes)}
        if self.scopes is not None:
            # This process owns a fresh core. Restrict the planner's candidate IDs too.
            app.planner.metric_catalog = self.catalog
        self.reset()

    def reset(self):
        self.pending = None
        self.last = None

    def ask(self, question):
        if self.region and self.region not in self.app.region_values:
            return {"status": "refused", "reason": "invalid_region_scope"}
        if self.scopes is not None:
            required = required_access_scopes(question, semantic_model=self.app.semantic_model)
            missing = required.difference(self.scopes)
            if missing:
                return {"status": "refused", "reason": "insufficient_scope",
                        "required_scopes": sorted(missing)}
        return self.app.analyze(question, authorized_region=self.region, permission_scope=self.scopes or ())

    def command(self, command):
        if command == "/new":
            self.reset()
            return "已清除上次问题。可以开始新的查询。"
        if command == "/metrics":
            return "\n".join("  " + metric.label for metric in self.catalog.values()) or "暂无可读指标，请联系管理员申请查询权限。"
        if command == "/details":
            if not self.last or self.last.get("status") != "answered":
                return "还没有可解释的结果。请先完成一次查询。"
            metric = self.last["metric"]
            return f"{metric['name']} · {metric['formula']}\n时间口径：{metric['time_basis']}\n数据版本：{self.last['data_version']}"
        return HELP if command == "/help" else "没找到这个命令。输入 /help 查看用法。"

    def chat(self):
        print(style("InsightPilot", "1;36") + "  ·  本地只读分析  ·  /help 帮助  /exit 退出")
        print("例如：" + EXAMPLE)
        if self.region in self.app.region_values:
            print("当前可查地区：" + self.region)
        while True:
            try:
                line = input(style("\n补充 › " if self.pending else "\n你 › ", "1;36")).strip()
                if not line:
                    continue
                if line in ("/exit", "/quit", "退出"):
                    return
                if line.startswith("/"):
                    print(self.command(line))
                    continue
                question = follow_up(*self.pending, line) if self.pending else regroup(self.last, line)
                if self.pending and line.isdecimal() and question == line:
                    print("请选择 1 或 2。" if self.pending[1] == "ambiguous_metric" else
                          "请写明起止日期，例如 2026-10-05 到 2026-10-11。")
                    continue
                self.reset()
                if question != line:
                    print(style("本次查询  " + clean(question), "2"))
                if sys.stdout.isatty():
                    print(style("正在分析…", "2"), flush=True)
                result = self.ask(question)
                self.last = result
                if result.get("status") == "clarify" and result.get("reason") in (
                        "missing_time_range", "ambiguous_metric"):
                    self.pending = (question, result["reason"])
                print(style("InsightPilot  ", "1;36") + render(result, interactive=True))
            except EOFError:
                return
            except KeyboardInterrupt:
                self.reset()
                print("\n已取消。输入 /exit 退出。")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="insightpilot", description="只读业务分析。省略问题进入对话。")
    parser.add_argument("question", nargs="?", help="一次性提问")
    parser.add_argument("--json", action="store_true", help="单次提问时输出完整 JSON，供脚本使用")
    parser.add_argument("--session", help="本地离线退款会话 ID")
    parser.add_argument("--version", type=int, help="期望的会话版本")
    args = parser.parse_args()
    if args.json and not args.question:
        parser.error("--json 需要同时提供一个问题")
    try:
        if args.session is not None:
            from .session_cli import chat
            return chat(args)
        settings = load_settings(Path.cwd())
        session = Session(build_core(settings))
        if args.question is None:
            session.chat()
        else:
            result = session.ask(args.question)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, OSError, QueryExecutionError) as exc:
        message = "无法启动分析。请检查项目目录、数据库路径和语义配置。"
        if isinstance(exc, ValueError) and str(exc).startswith(("Missing required", "LLM_", "LLM ")):
            message = "请检查项目目录中 .env 的模型地址、名称、密钥和超时配置。不要把密钥粘贴到对话中。"
        raise SystemExit(message) from None


if __name__ == "__main__":
    main()
