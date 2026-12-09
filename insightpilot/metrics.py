"""Small explicit metric catalog used as the planner's ground truth."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace

from .semantic_model import load_semantic_model

REGION_VALUES = ("华东", "华南", "华北", "西南")
REFUND_DATA_VERSIONS = ("insightpilot-s0-v1", "insightpilot-enterprise-v1", "insightpilot-multidomain-v1")


@dataclass(frozen=True)
class Metric:
    metric_id: str
    label: str
    formula: str
    time_basis: str
    refund_status: str
    definition_version: str = "1.0.0"
    effective_from: str = "2026-10-01"
    grain: str = "订单 cohort"
    source_tables: tuple[str, ...] = ("orders", "refunds", "products")
    lineage: tuple[str, ...] = ("orders.order_id", "orders.status", "orders.ordered_at", "orders.paid_amount_cents",
                                "orders.region", "orders.channel", "products.category", "refunds.refund_id",
                                "refunds.order_id", "refunds.refunded_at", "refunds.recorded_at",
                                "refunds.amount_cents", "refunds.status")
    valid_dimensions: tuple[str, ...] = ("category", "channel")
    access_scopes: tuple[str, ...] = ("refund:read",)
    definition_source: str = "docs/product-contract.md#指标字典与口径"
    example_question: str = ""
    required_data_versions: tuple[str, ...] = REFUND_DATA_VERSIONS
    business_domain: str = "退款分析"
    numerator_definition: str = ""
    denominator_definition: str = ""
    timezone: str = "UTC"
    freshness: str = "固定数据契约；无生产 freshness SLA 或实时性保证"
    result_unit: str = "ratio"


METRICS = {
    "approved_refund_order_rate": Metric(
        "approved_refund_order_rate", "批准退款订单率",
        "至少有一笔批准退款的已支付订单数 / 全部符合条件的已支付订单数",
        "下单时间（UTC）", "仅 approved", example_question="指定日期内批准退款订单占已支付订单比例？",
        lineage=("orders.order_id", "orders.status", "orders.ordered_at", "orders.region", "orders.channel",
                 "products.category", "refunds.order_id", "refunds.status"),
    ),
    "approved_refund_amount_rate": Metric(
        "approved_refund_amount_rate", "批准退款金额率",
        "批准退款金额 / 对应订单实付金额",
        "下单时间（UTC）", "仅 approved", example_question="指定日期内批准退款金额占实付金额比例？",
        lineage=("orders.order_id", "orders.status", "orders.ordered_at", "orders.paid_amount_cents",
                 "orders.region", "orders.channel", "products.category", "refunds.order_id",
                 "refunds.amount_cents", "refunds.status"),
    ),
    "approved_refund_amount_contribution": Metric(
        "approved_refund_amount_contribution", "批准退款金额贡献度",
        "分组批准退款金额 / 同切片全部批准退款金额",
        "下单时间（UTC）", "仅 approved", example_question="各品类退款金额贡献度？",
        lineage=("orders.order_id", "orders.status", "orders.ordered_at", "orders.region", "orders.channel",
                 "products.category", "refunds.order_id", "refunds.amount_cents", "refunds.status"),
    ),
    "approved_refund_amount": Metric(
        "approved_refund_amount", "批准退款金额",
        "所选时间窗口内的批准退款金额之和",
        "按计划选择下单时间或退款事件时间", "仅 approved", example_question="指定 cohort 的批准退款金额？",
        lineage=("orders.order_id", "orders.status", "orders.ordered_at", "orders.region", "orders.channel",
                 "products.category", "refunds.order_id", "refunds.refunded_at", "refunds.amount_cents",
                 "refunds.status"),
    ),
    "approved_refund_event_amount": Metric(
        "approved_refund_event_amount", "按退款事件日统计的批准退款金额",
        "退款事件日的批准退款金额之和",
        "退款发生时间（UTC）", "仅 approved", grain="退款事件日", valid_dimensions=("refund_day_utc",),
        example_question="每天发生的批准退款金额？",
        source_tables=("orders", "refunds"),
        lineage=("orders.order_id", "orders.status", "orders.region", "refunds.order_id",
                 "refunds.refunded_at", "refunds.amount_cents", "refunds.status"),
    ),
    "refund_amount_by_status": Metric(
        "refund_amount_by_status", "各处理状态退款金额",
        "按退款状态汇总退款记录金额；批准指标只计 approved",
        "退款发生时间（UTC）", "分状态展示", grain="退款记录状态", valid_dimensions=("refund_status",),
        example_question="指定时间窗内各退款状态金额？",
        source_tables=("orders", "refunds"),
        lineage=("orders.order_id", "orders.status", "orders.region", "refunds.order_id",
                 "refunds.refunded_at", "refunds.amount_cents", "refunds.status"),
    ),
    "approved_refund_order_counts": Metric(
        "approved_refund_order_counts", "已支付与批准退款订单数",
        "已支付订单数；有至少一笔批准退款的去重订单数",
        "下单时间（UTC）", "仅 approved 订单计退款订单", valid_dimensions=(),
        example_question="已支付订单数和退款订单数？",
        source_tables=("orders", "refunds"),
        lineage=("orders.order_id", "orders.status", "orders.ordered_at", "orders.region",
                 "refunds.order_id", "refunds.status"),
    ),
    "approved_refund_cohort_summary": Metric(
        "approved_refund_cohort_summary", "批准退款 cohort 汇总",
        "批准退款金额、去重退款订单数和已支付订单数",
        "下单时间（UTC）", "仅 approved", valid_dimensions=(),
        example_question="按下单日期汇总退款金额和去重订单数？",
        source_tables=("orders", "refunds"),
        lineage=("orders.order_id", "orders.status", "orders.ordered_at", "orders.region",
                 "orders.paid_amount_cents", "refunds.order_id", "refunds.amount_cents", "refunds.status"),
    ),
    "approved_refund_campaign_attribution": Metric(
        "approved_refund_campaign_attribution", "批准退款金额多触点活动归因",
        "订单批准退款金额按有效 campaign touch 权重分摊；缺失 attribution 单独列示",
        "下单时间（UTC）", "仅 approved", grain="订单 × campaign attribution",
        source_tables=("orders", "refunds", "campaign_attributions", "campaigns"),
        lineage=("orders.order_id", "orders.ordered_at", "orders.status", "orders.region",
                 "refunds.order_id", "refunds.amount_cents", "refunds.status", "refunds.refunded_at",
                 "refunds.recorded_at", "campaign_attributions.order_id",
                 "campaign_attributions.campaign_id", "campaign_attributions.weight",
                 "campaigns.campaign_id", "campaigns.campaign_name"),
        valid_dimensions=("campaign",), definition_source="docs/product-contract.md#多触点活动归因",
        example_question="比较各活动带来的批准退款金额贡献？",
        required_data_versions=("insightpilot-enterprise-v1", "insightpilot-multidomain-v1"),
    ),
    "marketing_net_roi": Metric(
        "marketing_net_roi", "营销净投资回报率",
        "(按触点权重分摊的订单净收入 - 去重后活动费用) / 去重后活动费用",
        "订单下单时间与活动费用发生时间（UTC）；退款按发生时间并以数据快照截断",
        "批准退款扣除已记录撤销；费用采用同业务事件最新修订",
        definition_version="1.0.0", effective_from="2026-01-01",
        grain="campaign × UTC 期间", source_tables=("orders", "refunds", "refund_reversals",
                                                     "campaign_attributions", "campaigns",
                                                     "campaign_spend_events", "data_meta"),
        lineage=("orders.paid_amount_cents", "refunds.amount_cents", "refunds.status", "refunds.refunded_at",
                 "refunds.recorded_at", "refund_reversals.amount_cents", "refund_reversals.recorded_at",
                 "campaign_attributions.weight", "campaign_spend_events.spend_cents",
                 "campaign_spend_events.business_event_id", "campaign_spend_events.revision",
                 "campaign_spend_events.recorded_at", "campaign_spend_events.event_status", "data_meta.snapshot_at"),
        valid_dimensions=("campaign",), access_scopes=("marketing:read",),
        definition_source="docs/product-contract.md#营销净投资回报率",
        example_question="指定日期内各营销活动的净投资回报率是多少？",
        required_data_versions=("insightpilot-multidomain-v1",), business_domain="营销 ROI",
        numerator_definition="按 campaign touch 权重分摊的 paid_amount_cents，减批准退款，再减有效 spend_cents",
        denominator_definition="spent_at 落在请求 UTC 区间、recorded_at 不晚于数据快照，按 business_event_id 取最新修订后的费用",
        timezone="UTC",
        freshness="使用 data_meta.snapshot_at；晚于快照入库的退款撤销或费用修订不计入",
    ),
    "inventory_turnover": Metric(
        "inventory_turnover", "库存周转率",
        "期间销售成本 / 期间可用库存日账面金额均值；各自然日先汇总库存，再对有效日取均值",
        "Asia/Shanghai 本地日期；库存按每日快照，销售成本按发生时间",
        "仅合成库存 fixture 的已记录销售成本",
        definition_version="1.0.0", effective_from="2026-11-01",
        grain="商品类别 × Asia/Shanghai 自然日",
        source_tables=("inventory_daily_snapshots", "inventory_cogs_events"),
        lineage=("inventory_daily_snapshots.category", "inventory_daily_snapshots.local_date",
                 "inventory_daily_snapshots.snapshot_at",
                 "inventory_daily_snapshots.inventory_value_cents", "inventory_cogs_events.sold_at",
                 "inventory_cogs_events.cogs_cents"),
        valid_dimensions=("inventory_category",), access_scopes=("inventory:read",),
        definition_source="docs/product-contract.md#库存周转率ip-2-离线切片",
        example_question="2026-11-01 至 2026-11-03 库存周转率按商品类别是多少？",
        required_data_versions=("insightpilot-inventory-v1",), business_domain="库存分析",
        numerator_definition="本地日期区间左闭右开内已记录销售成本之和",
        denominator_definition="区间内每个本地日先汇总有效库存快照，再对有效日均值；NULL 日不计，零值计入",
        timezone="Asia/Shanghai",
        freshness="只使用所选本地日期区间内记录的合成日快照；不代表实时库存",
    ),
}


def register_metric_version(metric: Metric) -> None:
    key = (metric.metric_id, metric.definition_version)
    if key in METRIC_VERSIONS:
        raise ValueError(f"metric version already registered: {key[0]}@{key[1]}")
    METRIC_VERSIONS[key] = metric


def get_metric(metric_id: str, version: str | None = None) -> Metric:
    current = METRICS.get(metric_id)
    if current is None:
        raise KeyError(f"unknown metric: {metric_id}")
    selected = version if version is not None else current.definition_version
    try:
        return METRIC_VERSIONS[(metric_id, selected)]
    except KeyError as exc:
        raise KeyError(f"unknown metric version: {metric_id}@{selected}") from exc

_COHORT_DIMS = ("category", "channel", "region", "month_utc")
for _key in ("approved_refund_order_rate", "approved_refund_amount_rate",
             "approved_refund_amount_contribution", "approved_refund_amount"):
    METRICS[_key] = replace(METRICS[_key], valid_dimensions=_COHORT_DIMS)

# YAML model is source of truth for catalog metadata. SQL remains reviewed Python templates.
_SEMANTIC_MODEL = load_semantic_model()
_METRIC_FIELDS = set(Metric.__dataclass_fields__)


def metrics_from_semantic_model(model: dict) -> dict[str, Metric]:
    """Build validated planner metadata from any already-validated semantic model."""
    result: dict[str, Metric] = {}
    for definition in model["metrics"]:
        values = {key: value for key, value in definition.items() if key in _METRIC_FIELDS}
        for field in ("source_tables", "lineage", "valid_dimensions", "access_scopes", "required_data_versions"):
            values[field] = tuple(values[field])
        metric = Metric(**values)
        result[metric.metric_id] = metric
    return result


METRICS = metrics_from_semantic_model(_SEMANTIC_MODEL)


# Append-only version index. Existing catalog entries seed the initial versions.
METRIC_VERSIONS = {(metric.metric_id, metric.definition_version): metric for metric in METRICS.values()}

def retrieve_metrics(question: str, *, semantic_model: dict | None = None) -> list[Metric]:
    """Rank metrics by explicit business-language cues; never pick vague refund rate."""
    q = question.lower()
    catalog = metrics_from_semantic_model(semantic_model) if semantic_model is not None else METRICS
    scores = {key: 0 for key in catalog}
    if any(term in q for term in ("roi", "投资回报", "投资回报率", "广告回报率", "净回报率")):
        scores["marketing_net_roi"] = 20
    if any(term in q for term in ("库存周转率", "库存周转", "存货周转率", "存货周转")):
        scores["inventory_turnover"] = 20
    if any(term in q for term in ("按下单日期", "按订单创建日期", "订单创建日期按日")) and "退款订单数" in q:
        scores["approved_refund_cohort_summary"] = 10
    if any(term in q for term in ("campaign", "活动归因", "营销活动", "投放活动", "广告活动")):
        scores["approved_refund_campaign_attribution"] = 12
    if any(term in q for term in ("每天", "逐日", "按退款日期", "退款日期", "退款事件日", "退款事件日期",
                                  "退款发生日", "退款发生时间", "退款实际发生", "实际发生的批准退款",
                                  "退款入账日", "退款入账日期")):
        scores["approved_refund_event_amount"] = 10
    if any(term in q for term in ("退款状态", "退款处理状态", "退款处理结果", "处理状态",
                                  "待处理金额", "批准和待处理", "按状态")):
        scores["refund_amount_by_status"] = 20
    if any(term in q for term in ("已支付订单和批准退款订单", "已付款订单和发生批准退款的订单",
                                  "订单数和批准退款", "退款订单数量")):
        scores["approved_refund_order_counts"] = 10
    elif "订单数" in q and "退款" in q and any(term in q for term in ("已支付", "已付款", "付款成功")):
        scores["approved_refund_order_counts"] = 10
    if any(term in q for term in ("贡献", "贡献度", "份额")) or (
        "占比" in q and not any(term in q for term in ("订单占比", "订单比例", "订单率", "订单数"))
    ):
        scores["approved_refund_amount_contribution"] += 5
    if any(term in q for term in ("金额率", "金额退款率", "实付", "实收金额", "销售额", "金额之比", "比值")) or ("金额" in q and "退款率" in q):
        scores["approved_refund_amount_rate"] += 4
    if any(term in q for term in ("订单率", "订单比例", "订单占比", "订单数", "多少单")):
        scores["approved_refund_order_rate"] += 4
    elif "订单" in q and any(term in q for term in ("比例", "占比", "比率")):
        scores["approved_refund_order_rate"] += 4
    if any(term in q for term in ("退款日期", "退款发生日期", "实际退款日期")):
        scores["approved_refund_event_amount"] += 8
    if "批准退款金额" in q and not any(term in q for term in
                                         ("退款率", "金额率", "占实付", "实付金额", "比例", "比率", "比值", "之比")) and not any(
                                             term in q for term in ("贡献", "占比")):
        scores["approved_refund_amount"] += 6
    if "退款率" in q or "退款比例" in q:
        scores["approved_refund_order_rate"] += 1
        scores["approved_refund_amount_rate"] += 1
    # New YAML-only metrics use their reviewed label, formula and example as
    # deterministic vocabulary. The model still chooses only ranked IDs.
    for key, metric in catalog.items():
        if key in METRICS:
            continue
        phrases = (metric.label, metric.example_question, metric.metric_id.replace("_", " "))
        if any(phrase and phrase.casefold() in q for phrase in phrases):
            scores[key] = max(scores[key], 10)
        else:
            words = [word for word in re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,}",
                    " ".join((metric.label, metric.example_question, metric.formula)).casefold())]
            overlap = sum(1 for word in set(words) if word in q)
            scores[key] = max(scores[key], min(overlap, 8))
    best = max(scores.values(), default=0)
    ordered = sorted(key for key, score in scores.items() if score == best and score > 0)
    return [catalog[key] for key in ordered]


def required_access_scopes(question: str, *, semantic_model: dict | None = None) -> set[str]:
    candidates = retrieve_metrics(question, semantic_model=semantic_model)
    if not candidates:
        return {"refund:read"}
    return {scope for metric in candidates for scope in metric.access_scopes}


def catalog_document(semantic_model: dict | None = None) -> dict:
    """Return a deterministic, versioned semantic catalog for clients and audit."""
    model = semantic_model or _SEMANTIC_MODEL
    catalog = metrics_from_semantic_model(model)
    return {
        "catalog_version": model["catalog_version"],
        "data_contract_version": model["data_contract_version"],
        "data_contract_versions": list(model["data_contract_versions"]),
        "metrics": [
            {
                **asdict(catalog[key]),
                "numerator_definition": catalog[key].numerator_definition or catalog[key].formula.split("/")[0].strip(),
                "denominator_definition": catalog[key].denominator_definition or (
                    catalog[key].formula.split("/", 1)[1].strip()
                    if "/" in catalog[key].formula else "不适用；该指标为金额或计数聚合"
                ),
            }
            for key in sorted(catalog)
        ],
        "dimensions": model["dimensions"],
        "excluded_definitions": model.get("excluded_definitions", []),
    }
