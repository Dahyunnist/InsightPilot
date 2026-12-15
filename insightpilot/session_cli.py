"""Local, model-free session adapter. The local user controls this SQLite file."""
import getpass
import json
import os
from pathlib import Path

from .agent import InsightPilot
from .dialogue import Dialogue, Principal
from .terminal import render


class FixedPlan:
    def __init__(self, plan):
        self.selected = plan

    def plan(self, question):
        return self.selected


def execute_local(database, plan, actor):
    if actor.tenant != "local":
        raise ValueError("SQLite sessions require the local profile")
    core = InsightPilot(FixedPlan(plan), database, tracer=None)
    return core.analyze(repr(plan), permission_scope=actor.scopes, authorized_region=actor.region)


def chat(args):
    def identity():
        return Principal(getpass.getuser(), "local",
                         tuple(os.getenv("INSIGHTPILOT_API_SCOPES", "refund:read").split(",")),
                         os.getenv("INSIGHTPILOT_API_REGION") or None)

    db = Path(os.getenv("INSIGHTPILOT_DATABASE_PATH", "data/insightpilot-s0.sqlite"))
    Path("data").mkdir(exist_ok=True)
    manager = Dialogue(Path("data/dialogues.sqlite"), identity, lambda p, a: execute_local(db, p, a))
    version = args.version
    if args.question is None:
        print("退款分析 · UTC · /new 新任务 · /cancel 取消草稿 · /exit 退出")
    while True:
        try:
            text = args.question if args.question is not None else input("你 › ")
        except EOFError:
            return
        if text == "/exit":
            return
        result = manager.turn(args.session, version, text)
        if result["status"] == "conflict":
            print(json.dumps(result, ensure_ascii=False) if args.json else result["message"])
            return
        version = result.get("version", version)
        print(json.dumps(result, ensure_ascii=False) if args.json else
              result["message"] if "message" in result and result["status"] != "failed" else render(result))
        if args.question is not None:
            return
