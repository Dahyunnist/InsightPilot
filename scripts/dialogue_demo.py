"""Offline demonstration on a new synthetic database."""
from pathlib import Path
from tempfile import TemporaryDirectory

from data.seed import create_database
from insightpilot.analysis_plan import AnalysisPlan
from insightpilot.dialogue import Dialogue, Principal
from insightpilot.session_cli import execute_local
from insightpilot.terminal import render


def main():
    with TemporaryDirectory() as tmp:
        db = create_database(Path(tmp)/"demo.sqlite")
        actor = Principal("demo", "local", ("refund:read",))
        def restart():
            return Dialogue(Path(tmp)/"sessions.sqlite", lambda: actor, lambda q,a: execute_local(db,q,a))
        for version, text in enumerate(("华东按渠道退款率", "金额率", "2026年10月", "改成11月", "删除分组")):
            result = restart().turn("demo",version,text)
            print(text, result.get("message") or render(result))
            if result["status"] != ("clarify" if version < 2 else "answered"):
                raise RuntimeError("unexpected session outcome")
        assert restart().turn("demo",1,"订单率")["status"] == "conflict"
        assert restart().turn("demo",5,"读取其他租户")["status"] == "refused"
        comparison = AnalysisPlan.compare([("2026-10-05","2026-10-12"),("2026-10-12","2026-10-19")],
                                           regions=("华东",),dimension="channel")
        summary = comparison.execute(db,actor)
        for item in summary["items"]:
            print(render(item["answer"]) if item["verified"] else item["reason"])
        if summary["status"] != "answered":
            raise RuntimeError("comparison incomplete")
        print("四项复核通过，模型调用 0")


if __name__ == "__main__":
    main()
