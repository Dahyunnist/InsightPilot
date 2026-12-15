"""Finite, serial comparison of verified metrics over one SQLite snapshot."""
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from .dialogue import AMOUNT, ORDER
from .metrics import METRICS, REGION_VALUES
from .planner import QueryPlan
from .session_cli import execute_local


@dataclass(frozen=True)
class AnalysisPlan:
    queries: tuple[QueryPlan, ...]
    dependencies: tuple[tuple[int, ...], ...]
    budget: int = 8

    @classmethod
    def compare(cls, periods, metrics=(ORDER, AMOUNT), regions=(None,), dimension=None):
        if not (1 <= len(periods) <= 2 and 1 <= len(metrics) <= 2 and 1 <= len(regions) <= 4):
            raise ValueError("最多两个指标、两个时间段、四个地区。")
        items = tuple(QueryPlan(m, start, end, r, dimension, metric_version=METRICS[m].definition_version)
                      for start, end in periods for r in regions for m in metrics if m in (ORDER, AMOUNT))
        if len(items) != len(periods)*len(metrics)*len(regions) or len(items) > 8:
            raise ValueError("仅支持最多八次退款率查询。")
        return cls(items, ((),)*len(items))

    def execute(self, database, actor, cancel=None):
        if actor.tenant != "local" or not actor.owner or actor.region == "":
            raise PermissionError
        if not 1 <= len(self.queries) <= 8 or len(self.dependencies) != len(self.queries) or not 0 <= self.budget <= 8:
            raise ValueError("Invalid analysis budget")
        for i, (q, deps) in enumerate(zip(self.queries, self.dependencies)):
            if q.metric_id not in (ORDER, AMOUNT) or q.periods or any(not 0 <= j < i for j in deps):
                raise ValueError("Unsupported plan")
            m = METRICS[q.metric_id]
            if not set(m.access_scopes) <= set(actor.scopes) or (actor.region and actor.region != q.region):
                raise PermissionError
            if (q.metric_version != m.definition_version or q.start_date < m.effective_from
                    or date.fromisoformat(q.start_date) >= date.fromisoformat(q.end_date)
                    or q.region is not None and q.region not in REGION_VALUES
                    or q.dimension is not None and q.dimension not in m.valid_dimensions):
                raise ValueError("Invalid metric contract")
        deadline = time.monotonic() + 20
        def check(status, remaining, pages):
            if pages > 16384 or time.monotonic() >= deadline or cancel and cancel.is_set():
                raise TimeoutError("Snapshot budget exceeded")
        results = []
        spent = 0
        with TemporaryDirectory() as tmp:
            snapshot = Path(tmp)/"snapshot.sqlite"
            with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(snapshot)) as dest:
                source.backup(dest, pages=128, progress=check)
            for i, (q, deps) in enumerate(zip(self.queries, self.dependencies)):
                item = {"index": i, "metric": q.metric_id, "source": "rows.value", "verified": False}
                results.append(item)
                if any(not results[j]["verified"] for j in deps):
                    item["reason"] = "dependency_failed"
                elif spent >= self.budget or time.monotonic() >= deadline or cancel and cancel.is_set():
                    item["reason"] = "cancelled" if cancel and cancel.is_set() else "budget"
                else:
                    spent += 1
                    result = execute_local(snapshot, q, actor)
                    if result["status"] == "answered" and result["verification"]["passed"]:
                        item.update(verified=True, answer=result)
                    else:
                        item["reason"] = result.get("reason") or result.get("stage") or result["status"]
        n = sum(r["verified"] for r in results)
        return {"status": "answered" if n == len(results) else "partial" if n else "failed",
                "queries_run": spent, "items": results}
