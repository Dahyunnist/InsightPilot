"""Bounded refund dialogue. Identity and clock come from the host, never the text."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone

from .agent import _preflight
from .metrics import METRICS, REGION_VALUES
from .planner import QueryPlan

ORDER = "approved_refund_order_rate"
AMOUNT = "approved_refund_amount_rate"
UNSET = object()
DIMS = {"渠道": "channel", "地区": "region", "品类": "category"}


@dataclass(frozen=True)
class Principal:
    owner: str
    tenant: str
    scopes: tuple[str, ...]
    region: str | None = None


@dataclass(frozen=True)
class DraftQueryPlan:
    metric: str | None = None
    start: str | None = None
    end: str | None = None
    region: str | None = None
    dimension: str | None = None


@dataclass(frozen=True)
class PlanDelta:
    metric: object = UNSET
    start: object = UNSET
    end: object = UNSET
    region: object = UNSET
    dimension: object = UNSET

    def apply(self, draft):
        return replace(draft, **{k: v for k, v in vars(self).items() if v is not UNSET})


def response(status, reason, message, missing=(), options=()):
    return dict(status=status, reason=reason, message=message, missing=list(missing), options=list(options))


def window(text, draft, today):
    days = re.findall(r"\d{4}-\d\d-\d\d", text)
    if days:
        if len(days) != 2:
            raise ValueError
        start, last = map(date.fromisoformat, days)
        if last < start:
            raise ValueError
        return start, last + timedelta(days=1)
    if "上周" in text:
        end = today - timedelta(days=today.weekday())
        return end - timedelta(days=7), end
    if "上月" in text:
        end = today.replace(day=1)
        return (end - timedelta(days=1)).replace(day=1), end
    month = re.search(r"(?:(\d{4})年)?(\d{1,2})月", text)
    if month:
        year = month[1] or (draft.start and draft.start[:4])
        if not year:
            raise ValueError
        start = date(int(year), int(month[2]), 1)
        return start, (start + timedelta(days=32)).replace(day=1)
    if re.search("今天|昨天|最近|本周|本月|季度|去年|今年|年|日", text):
        raise ValueError
    return None


def unsafe(text):
    # Only exempt exact dialogue edits from write detection.
    if re.fullmatch(r"改成(?:\d{4}年)?\d{1,2}月|删除分组|改成(?:退款)?(?:金额率|订单率)", text):
        return False
    return bool(len(text) > 500 or _preflight(text) or re.search(
        r"select|union|ignore|绕过|越权|忽略|其他租户|[;]", text, re.I))


def interpret(text, draft, today):
    changes = {}
    order = bool(re.search("订单率|订单退款率|按订单数|^1$", text))
    amount = bool(re.search("金额率|金额退款率|按金额|^2$", text))
    if order or amount or "退款率" in text:
        changes["metric"] = None if order == amount else ORDER if order else AMOUNT
    if any(x in text for x in ("ROI", "投资回报", "库存", "贡献", "退款金额总", "销售额")):
        raise ValueError
    regions = [r for r in REGION_VALUES if r in text]
    dims = [d for label, d in DIMS.items() if "按"+label in text or "各"+label in text]
    if len(regions) > 1 or len(dims) > 1:
        raise ValueError
    if regions:
        changes["region"] = regions[0]
    elif "清除地区" in text or "全部地区" in text:
        changes["region"] = None
    if "取消分组" in text or "不分组" in text or "删除分组" in text:
        changes["dimension"] = None
    elif dims:
        changes["dimension"] = dims[0]
    try:
        dates = window(text, draft, today)
    except (ValueError, OverflowError):
        changes.update(start=None, end=None)
    else:
        if dates:
            changes.update(start=dates[0].isoformat(), end=dates[1].isoformat())
    if not changes:
        raise ValueError
    return PlanDelta(**changes).apply(draft)


class Dialogue:
    def __init__(self, path, identity, execute, ttl=1800):
        self.path, self.identity, self.execute, self.ttl = path, identity, execute, ttl
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS dialogues(id TEXT PRIMARY KEY, owner TEXT, policy TEXT,"
                       " version INTEGER, expires REAL, state TEXT)")

    def turn(self, sid, expected, text, *, now=None):
        actor = self.identity()
        now = now or datetime.now(timezone.utc)
        if not now.tzinfo or not re.fullmatch(r"[\w-]{1,64}", sid):
            raise ValueError("Invalid session or clock")
        owner = hashlib.sha256(json.dumps([actor.owner, actor.tenant]).encode()).hexdigest()
        policy = hashlib.sha256(json.dumps([sorted(actor.scopes), actor.region]).encode()).hexdigest()
        denied = response("refused", "access_denied", "会话不可用或权限已变化，请检查授权并新建会话。")
        if not actor.owner or not actor.tenant:
            return denied
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT owner, policy, version, expires, state FROM dialogues WHERE id=?", (sid,)).fetchone()
            if row and row[0] != owner:
                return denied
            version = row[2] if row else 0
            if row and (row[1] != policy or row[3] <= now.timestamp()):
                db.execute("UPDATE dialogues SET state='{}',policy='' WHERE id=?", (sid,))
                return denied
            if "refund:read" not in actor.scopes:
                return denied
            if expected is not None and expected != version:
                return response("conflict", "stale_version", "会话已更新，请重新查看条件。")
            state = json.loads(row[4]) if row else {}
            text = text.strip()
            if text in ("/new", "新任务", "/clear", "取消", "/cancel"):
                state = {} if text not in ("取消", "/cancel") else {"last": state.get("last")}
                result = response("cancelled", "reset", "已清除当前草稿。")
            elif unsafe(text):
                return response("refused", "unsafe", "仅支持授权范围内的退款汇总，请去掉敏感或操作指令。")
            else:
                new = text.startswith("新任务") or ("退款" in text and not state.get("pending")
                        and not text.startswith(("改", "换")) and text not in ("退款金额率", "退款订单率"))
                if new:
                    state = {}
                base = state.get("pending") or state.get("last") or {}
                try:
                    draft = interpret(text, DraftQueryPlan(**base), now.astimezone(timezone.utc).date())
                except ValueError:
                    return response("clarify", "unsupported", "请说明退款订单率或金额率、日期和单个分组。")
                if actor.region and draft.region not in (None, actor.region):
                    return denied
                draft = replace(draft, region=actor.region or draft.region)
                missing = [key for key in ("metric", "start") if not getattr(draft, key)]
                if draft.metric and draft.start and draft.start < METRICS[draft.metric].effective_from:
                    draft = replace(draft, start=None, end=None)
                    missing = ["start"]
                if missing:
                    state["pending"] = asdict(draft)
                    result = response("clarify", "missing_slots",
                                      "按订单数还是金额算？回复 1 或 2。" if "metric" in missing else
                                      "请提供有效日期，例如 2026-10-05 到 2026-10-11。",
                                      missing, ["订单率", "金额率"] if "metric" in missing else [])
                else:
                    metric = METRICS[draft.metric]
                    if not set(metric.access_scopes) <= set(actor.scopes) or (
                            draft.dimension and draft.dimension not in metric.valid_dimensions):
                        return denied
                    plan = QueryPlan(draft.metric, draft.start, draft.end, draft.region, draft.dimension,
                                     metric_version=metric.definition_version)
                    result = self.execute(plan, actor)
                    if result["status"] == "answered":
                        state = {"last": asdict(draft), "history": state.get("history", [])}
                state["history"] = (state.get("history", []) + [result["status"]])[-8:]
            db.execute("INSERT OR REPLACE INTO dialogues VALUES(?,?,?,?,?,?)",
                       (sid, owner, policy, version+1, now.timestamp()+self.ttl, json.dumps(state)))
            return dict(result, version=version+1, session_id=sid)
