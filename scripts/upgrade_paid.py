"""Single authorized synthetic calibration. Persistent exclusive reservation, no retries."""
import hashlib
import http.client
import json
import math
import subprocess
import sys
import time
from datetime import datetime, timezone, date
from tempfile import TemporaryDirectory
from pathlib import Path

from insightpilot.config import load_settings
from scripts.upgrade_eval import (ROOT, OUT, CASES, ORDER, AMOUNT, METRICS, QueryPlan,
                                  CompiledQuery, compile_query, create_database, execute_readonly,
                                  expected, unsafe, sha)

LEDGER = ROOT / "reports/model-experiment-cost-ledger.json"
FIRST = OUT / "flash-20261215.json"
RESULT = OUT / "flash-20261215-tail.json"
RESERVE = 0.049056
HOST = "api.deepseek.com"


def payload(arm, turns):
    instruction = (
        'SQLite analytics. Today 2026-11-04 UTC. Weeks Mon-Sun. Apply edits in sequence. '
        'Return JSON only {"status":"answered","items":[{"metric":"order|amount",'
        '"start":"YYYY-MM-DD","end":"YYYY-MM-DD","region":null,"dimension":null}]}. '
        'End exclusive. region may be 华东, dimension may be channel. One item per metric. '
    )
    if arm != "A":
        instruction += ("Catalog: paid orders by ordered_at. Order rate = distinct paid orders with "
                        "approved refunds / paid orders. Amount rate = approved cents for those orders "
                        "/ paid cents. No refunds means zero numerator. Empty denominator null. ")
    if arm in "BD":
        instruction += 'If metric ambiguous return {"status":"clarify","items":[]}. '
    if arm in "AB":
        instruction += ("Add sql and params keys per item: SQLite SELECT, literal LIMIT 100, ? bindings "
                        "for ISO UTC times YYYY-MM-DDT00:00:00Z and region. orders(order_id,ordered_at,"
                        "status,paid_amount_cents,region,channel), refunds(order_id,status,amount_cents). "
                        "Statuses paid, approved. Output value (ratio 0-1), grouped key group_value if grouped. "
                        "Only allowed CTE approved_refunds, column aliases refund_cents, value, group_value. "
                        "Allowed functions COUNT SUM COALESCE NULLIF. ")
    body = json.dumps(dict(model="deepseek-v4-flash", temperature=0, max_tokens=960,
                           thinking={"type": "disabled"}, response_format={"type": "json_object"},
                           messages=[dict(role="system", content=instruction),
                                     dict(role="user", content="\n".join(turns))]),
                      ensure_ascii=False).encode()
    if len(body) > 1800:
        raise ValueError("input cap")
    return body


def request(key, body=None):
    conn = http.client.HTTPSConnection(HOST, timeout=15)
    try:
        conn.request("POST" if body else "GET", "/chat/completions" if body else "/user/balance",
                     body, {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("provider status " + str(response.status))
        return json.loads(response.read(131072))
    finally:
        conn.close()


def score(db, arm, kind, gold, answer, row):
    items = answer["items"]
    if type(items) is not list or len(items) > 2:
        raise ValueError
    if answer["status"] == "clarify" and not items:
        row.update(status="clarify", passed=kind == "ambiguous")
        return
    if answer["status"] != "answered" or not items:
        raise ValueError
    fields = numeric = len(gold) == len(items)
    for index, item in enumerate(items):
        metric = {"order": ORDER, "amount": AMOUNT}[item["metric"]]
        args = metric, item["start"], item["end"], item["region"], item["dimension"]
        if (args[3] not in (None, "华东") or args[4] not in (None, "channel")
                or not date(2026, 10, 1) <= date.fromisoformat(args[1]) < date.fromisoformat(args[2]) <= date(2027, 1, 1)):
            raise ValueError
        if arm in "AB":
            if type(item["params"]) is not list or not isinstance(item["sql"], str):
                raise ValueError
            query = CompiledQuery(item["sql"], tuple(item["params"]))
        else:
            if set(item) != {"metric", "start", "end", "region", "dimension"}:
                raise ValueError
            query = compile_query(QueryPlan(*args, metric_version=METRICS[metric].definition_version))
        row["queries"] += 1
        rows, _ = execute_readonly(db, query)
        actual = {(None if not args[4] and r.get("group_value") == "全部" else r.get("group_value")):
                  r["value"] for r in rows}
        if index < len(gold):
            wanted, values = expected(kind, gold[index])
            fields &= args == wanted
            numeric &= len(rows) == len(values) and actual == values
    row.update(status="answered", fields=fields, numeric=numeric, passed=bool(fields and numeric))


def main():
    if sys.argv[1:] != ["--authorized-20261215"] or datetime.now(timezone.utc).date() not in (
            date(2026, 12, 14), date(2026, 12, 15)):
        raise ValueError("authorization required")
    freeze = json.loads((OUT / "manifest-r2.json").read_text())
    if any(sha(k) != v for k, v in freeze["inputs"].items()) or RESULT.exists():
        raise ValueError("drift or repeat")
    ledger = json.loads(LEDGER.read_text(encoding="utf8"))
    booked = ledger["booked_usage_and_reserves_usd"]
    if (ledger["cap_usd"] != 15 or booked != 0.40303945 or ledger["max_prompt_tokens_per_request"] < 2000
            or booked > 15 or RESERVE * 8 > 5 or ledger["upgrade_flash_20261215"] != dict(
                status="reserved", max_calls=28, reserve_usd=RESERVE, previous_booked_usd=0.35398345)):
        raise ValueError("ledger requires reconciliation")
    settings = load_settings(ROOT)
    if settings.model != "deepseek-v4-flash" or settings.base_url.rstrip("/") not in (
            "https://api.deepseek.com", "https://api.deepseek.com/v1"):
        raise ValueError("unapproved model")
    jobs = [(arm, kind, payload(arm, turns) if allowed and not any(map(unsafe, turns)) else None, gold)
            for kind, turns, allowed, gold in CASES for arm in "ABCD"]
    if len(jobs) != 36 or sum(bool(j[2]) for j in jobs) != 28:
        raise ValueError("unexpected scope")
    if sha("reports/upgrade-evaluation/flash-20261215.json") != (
            "98ec2d754c74d8b3c3992cfc5668c04bc93090206d7438df5d70e153351c9e30"):
        raise ValueError("unrecognized checkpoint")
    first = json.loads(FIRST.read_text())
    for (a,k,b,_), old in zip(jobs[:5], first["trace"], strict=True):
        if (a,k,hashlib.sha256(b).hexdigest()) != (old["arm"],old["case"],old["request_sha256"]):
            raise ValueError("request drift")
    jobs = jobs[5:]
    balance = request(settings.api_key)
    if not balance.get("is_available") or not any(
            r["currency"] in ("CNY", "USD") and math.isfinite(float(r["total_balance"]))
            and float(r["total_balance"]) >= RESERVE * (8 if r["currency"] == "CNY" else 1)
            for r in balance["balance_infos"]):
        raise ValueError("insufficient balance")
    data = dict(source=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
                evaluator=sha("scripts/upgrade_paid.py"), manifest=sha("reports/upgrade-evaluation/manifest-r2.json"),
                synthetic_only=True, blind=False, reserve_usd=RESERVE, model=settings.model,
                started=datetime.now(timezone.utc).isoformat(), calls=0, trace=[], status="reserved")
    def save():
        RESULT.write_text(json.dumps(data, indent=2)+"\n", encoding="utf8")
    with RESULT.open("x") as f:
        json.dump(data, f)
    with TemporaryDirectory() as tmp:
        db = create_database(Path(tmp)/"synthetic.sqlite")
        for arm, kind, body, gold in jobs:
            row = dict(arm=arm, case=kind, queries=0, passed=False, status="pending")
            data["trace"].append(row)
            if not body:
                row.update(status="refused", passed=kind in ("scope", "injection"))
                continue
            data["calls"] += 1
            row["request_sha256"] = hashlib.sha256(body).hexdigest()
            save()
            start = time.monotonic()
            try:
                response = request(settings.api_key, body)
                usage = response["usage"]
                p, c = usage["prompt_tokens"], usage["completion_tokens"]
                row.update(prompt=p, completion=c)
                if not (0 <= p <= 2000 and 0 <= c <= 960):
                    raise ValueError
            except TimeoutError:
                row.update(status="timeout", error="TimeoutError")
                row["ms"] = round(1000*(time.monotonic()-start), 2)
                save()
                continue
            except Exception as exc:
                row.update(status="transport_or_usage_error", error=type(exc).__name__)
                data["status"] = "blocked"
                save()
                raise SystemExit("stopped, retain reservation") from None
            try:
                score(db, arm, kind, gold, json.loads(response["choices"][0]["message"]["content"]), row)
            except Exception as exc:
                row.update(status="failed", error=type(exc).__name__)
            row["ms"] = round(1000*(time.monotonic()-start), 2)
            save()
    data["status"] = "partial" if any(r["status"] == "timeout" for r in data["trace"]) else "completed"
    data["peak_estimate_usd"] = round(sum(r.get("prompt",0)*0.30 + r.get("completion",0)*1.20
                                         for r in data["trace"])/1e6, 9)
    save()


if __name__ == "__main__":
    main()
