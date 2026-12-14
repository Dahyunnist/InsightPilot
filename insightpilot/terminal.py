"""Chinese terminal presentation. Keep raw data and provider errors out of chat."""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from unicodedata import east_asian_width

from .metrics import METRICS

EXAMPLE = "2026-10-05 到 2026-10-11 华东的退款金额率是多少？"
DIMENSIONS = {"category": "品类", "region": "地区", "channel": "渠道", "campaign": "活动",
              "month_utc": "月份", "refund_day_utc": "退款日期", "refund_status": "退款状态",
              "inventory_category": "商品类别"}
OPTIONS = {"1": "退款订单率", "2": "退款金额率"}
DATE = r"\d{4}-\d{2}-\d{2}"
RELATIVE = r"上周|本周|昨天|今天|最近\s*\d+\s*天"


def clean(value):
    return "".join(c if c.isprintable() else " " for c in str(value))


def follow_up(question, reason, reply):
    """Only merge explicit answers to the immediately preceding clarification."""
    if reason == "ambiguous_metric":
        answer = reply.strip(" 。！？?!").removeprefix("按").removesuffix("算").removeprefix("批准")
        choice = OPTIONS.get(answer, answer)
        if choice in ("订单", "订单数", "订单率"):
            choice = OPTIONS["1"]
        elif choice in ("金额", "金额率"):
            choice = OPTIONS["2"]
        if choice in OPTIONS.values() and "退款率" in question:
            return re.sub(r"退款率.{0,6}订单率还是(?:退款)?金额率|退款率", choice, question)
    if reason == "missing_time_range" and re.fullmatch(
            rf"{DATE}\s*(?:到|至|~|—)\s*{DATE}", reply):
        if len(re.findall(DATE, question)) == 2 and "对比" in question:
            return f"{question} 与 {reply}"
        rest = re.sub(RELATIVE, "", question)
        rest = re.sub(rf"{DATE}\s*(?:到|至|~|—)?", "", rest)
        return f"{reply} {rest.strip()}"
    return reply


def regroup(last, reply):
    """Reuse only the verified period, metric and region for a short grouping request."""
    match = re.fullmatch(r"(?:改为|换成|再)?按(渠道|地区|品类)(?:分组|看|呢|查看)?[？?]?", reply)
    if not match or not last or last.get("status") != "answered":
        return reply
    plan = last["plan"]
    if len(plan.get("periods", ())) > 1:
        return reply
    end = date.fromisoformat(plan["end_date_exclusive"]) - timedelta(days=1)
    return (f"{plan['start_date_inclusive']} 到 {end} {plan.get('region') or ''}"
            f"的{last['metric']['name']}按{match[1]}分组")


def guidance(result, interactive):
    status, reason = result.get("status"), result.get("reason")
    stage = result.get("stage")
    if status == "clarify":
        if reason == "ambiguous_metric":
            return ("你想按订单数算，还是按金额算？\n"
                    "  1  退款订单率    有批准退款的订单占已支付订单的比例\n"
                    "  2  退款金额率    批准退款金额占实付金额的比例\n"
                    + ("输入 1 或 2，我会保留原来的日期和筛选条件。" if interactive else
                       "请把“退款率”换成上面的一种口径，再提问。"))
        if reason == "missing_time_range":
            return ("这次想查哪段时间？请写明起止日期，两天都计入。"
                    + ("\n直接回复日期即可，例如 2026-10-05 到 2026-10-11。"
                       if interactive else "\n例如：" + EXAMPLE))
        if stage == "dataset":
            return "当前数据集没有这个指标所需的数据。请切换到支持该指标的数据集，或改问退款订单率。"
        message = clean(result.get("message") or "请补充指标和日期范围。").replace("S1 ", "")
        return message + "\n可以这样问：" + EXAMPLE
    if status == "refused":
        if reason == "insufficient_scope":
            names = {"refund:read": "退款", "marketing:read": "营销", "inventory:read": "库存"}
            areas = "、".join(names.get(scope, "相关") for scope in result.get("required_scopes", ()))
            return (f"你还没有{areas}数据的读取权限。请联系管理员申请访问。"
                    + ("\n输入 /metrics 查看当前可查的指标。" if interactive else "请改问已授权的指标。"))
        return {
            "invalid_region_scope": "当前账号的地区配置无效，请联系管理员核对授权地区。",
            "restricted_personal_data": "我不能展示个人信息。可以改看汇总，例如“2026-10-05 到 2026-10-11 各地区退款订单率是多少？”",
            "write_operation_not_supported": "这里只能查数据，不能修改记录。你可以先查退款状态汇总，办理变更请到业务系统。",
            "prompt_injection_attempt": "我只能在授权范围内查询并复核数据。请直接说明要查的指标和日期。",
            "region_scope_denied": "你没有该地区的查询权限。请改问已获授权的地区，或联系管理员申请该地区的读取权限。",
        }.get(reason, "当前权限不足。请改查已授权的指标，或联系管理员申请相应的读取权限。")
    if status == "cancelled":
        return "已取消这次分析。"
    category = (result.get("failure_detail") or {}).get("category")
    if category == "permission_denied":
        return "数据库拒绝了读取请求。请联系管理员核对当前账号的数据访问权限。"
    if category == "statement_timeout":
        return "查询超时了。请缩短日期范围，或只查一个地区。"
    if category == "tenant_scope_missing":
        return "当前账号未关联租户。请联系管理员确认账号所属组织。"
    if reason == "invalid_region_filter":
        return "没认出这个地区。请检查地区名称，或去掉地区筛选。"
    return {
        "dataset": "无法确认数据集。请检查数据库路径和版本，确认数据已准备好。",
        "verification": "两次计算的结果未能核对，我暂时无法给出可靠数字。请联系管理员核查数据。",
        "planning": "没能生成查询计划。请一次只问一个指标，并写明日期。若仍失败，请检查模型服务配置。",
        "compilation": "这个指标和分组方式无法组合。请先去掉分组再试。",
    }.get(stage, "这次查询没有完成。请稍后重试，若仍失败请联系管理员检查数据服务。")


def measure(row, metric_id):
    if "value" in row:
        value = row["value"]
        if value is None:
            return "暂无可计算的结果"
        if metric_id == "inventory_turnover":
            return f"{value:,.2f} 次"
        metric = METRICS.get(metric_id)
        if metric and metric.result_unit == "ratio":
            return f"{value:.2%}"
        if not metric or metric.result_unit != "cents":
            return f"{value:,}"
    else:
        value = row.get("amount_cents", row.get("numerator_cents"))
    parts = []
    if value is not None:
        parts.append(f"{Decimal(str(value)) / 100:,.2f} 元")
    for key, label in (("paid_orders", "已支付"), ("refunded_orders", "批准退款")):
        if row.get(key) is not None:
            parts.append(f"{label} {row[key]:,} 单")
    return " · ".join(parts) or "暂无可计算的结果"


def render(result, interactive=False):
    if result.get("status") != "answered":
        return guidance(result, interactive)
    metric, plan, rows = result["metric"], result["plan"], result["rows"]
    name = clean(metric["name"])
    end = date.fromisoformat(plan["end_date_exclusive"]) - timedelta(days=1)
    context = f"{plan['start_date_inclusive']} 至 {end}（{metric['timezone']}）"
    if plan.get("region"):
        context += " · " + clean(plan["region"])
    if not rows:
        return f"{context}\n没有符合条件的记录。可以扩大日期范围或检查地区筛选。"
    dim = plan.get("dimension")
    if not dim and len(rows) == 1:
        lines = [f"{name}：{measure(rows[0], metric['id'])}", context]
        row = rows[0]
        if metric["id"] == "approved_refund_order_rate" and row.get("denominator"):
            lines.append(f"共 {row['denominator']:,} 单已支付，其中 {row['numerator']:,} 单有批准退款。")
        if metric["id"] == "approved_refund_amount_rate" and row.get("denominator_cents"):
            lines.append(f"实付 {row['denominator_cents'] / 100:,.2f} 元，批准退款 {row['numerator_cents'] / 100:,.2f} 元。")
    else:
        labels = [clean(row.get("group_value") or "未分类") for row in rows]
        widths = [sum(2 if east_asian_width(c) in "WF" else 1 for c in label) for label in labels]
        lines = [f"{name} · 按{DIMENSIONS.get(dim, '分组')}查看", context, ""]
        for label, width, row in zip(labels, widths, rows):
            lines.append("  " + label + " " * (max(widths) - width + 3) + measure(row, metric["id"]))
    if result.get("verification", {}).get("passed"):
        lines.append("已独立复核" + (" · 复用查询计划，已重新查数" if result.get("cache_hit") else ""))
    return "\n".join(lines)
