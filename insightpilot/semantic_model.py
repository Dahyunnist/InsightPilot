"""Strict loader for the checked-in YAML 1.2 JSON-subset semantic model."""

from __future__ import annotations

import json
import re
import sqlite3
from functools import lru_cache
from pathlib import Path

import sqlglot
from sqlglot import exp

from .sql_policy import validate_sql

MODEL_PATH = Path(__file__).resolve().parents[1] / "config" / "semantic_model.yaml"
_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")
REVIEWED_QUERY_TEMPLATES = frozenset({
    "approved_refund_amount", "approved_refund_amount_contribution", "approved_refund_amount_rate",
    "approved_refund_campaign_attribution", "approved_refund_cohort_summary",
    "approved_refund_event_amount", "approved_refund_order_counts", "approved_refund_order_rate",
    "refund_amount_by_status",
})
_MODEL_FIELDS = frozenset({
    "model_version", "catalog_version", "data_contract_version", "data_contract_versions",
    "tables", "allowed_fields", "required_tables", "required_fields", "allowed_joins",
    "dimensions", "metrics", "excluded_definitions", "query_templates",
})


@lru_cache(maxsize=1)
def _load_semantic_model_payload(path: Path) -> str:
    try:
        model = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Unable to load semantic model") from exc
    validate_semantic_model(model)
    return json.dumps(model, ensure_ascii=False, sort_keys=True)


def load_semantic_model(path: Path = MODEL_PATH) -> dict:
    """Return a fresh validated copy so callers cannot mutate shared cached state."""
    return json.loads(_load_semantic_model_payload(Path(path)))


def validate_semantic_model(model: object) -> dict:
    """Validate an in-memory model before any component accepts it."""
    if not isinstance(model, dict) or model.get("model_version") != "insightpilot-semantic-model-v1":
        raise ValueError("Unsupported semantic model version")
    if set(model) - _MODEL_FIELDS:
        raise ValueError("Unknown semantic model fields")
    tables, allowed = model.get("tables"), model.get("allowed_fields")
    required_tables, required_fields = model.get("required_tables"), model.get("required_fields")
    allowed_joins = model.get("allowed_joins")
    metrics, dimensions, templates = model.get("metrics"), model.get("dimensions"), model.get("query_templates")
    if not isinstance(tables, dict) or not isinstance(allowed, dict) or not isinstance(metrics, list) \
            or not isinstance(dimensions, dict) or not isinstance(templates, dict) \
            or not isinstance(required_tables, list) or not isinstance(required_fields, dict) \
            or not isinstance(allowed_joins, list):
        raise ValueError("Semantic model is missing required sections")
    for field in ("catalog_version", "data_contract_version"):
        if not isinstance(model.get(field), str) or not model[field].strip():
            raise ValueError(f"Missing semantic model metadata: {field}")
    if not isinstance(model.get("data_contract_versions"), list) or not all(
        isinstance(version, str) and version.strip() for version in model["data_contract_versions"]
    ):
        raise ValueError("Invalid semantic data contract versions")
    for table, columns in tables.items():
        if not _IDENTIFIER.fullmatch(table) or not isinstance(columns, list) or not columns:
            raise ValueError(f"Invalid semantic table: {table}")
        if any(not isinstance(column, str) or not _IDENTIFIER.fullmatch(column) for column in columns):
            raise ValueError(f"Invalid semantic columns for table: {table}")
        if len(columns) != len(set(columns)):
            raise ValueError(f"Duplicate semantic column: {table}")
    if set(allowed) != set(tables) or any(
        not isinstance(columns, list) or not set(columns).issubset(tables[table])
        for table, columns in allowed.items()
    ):
        raise ValueError("Semantic field allowlist exceeds declared tables")
    if not set(required_tables).issubset(tables) or set(required_fields) != set(tables):
        raise ValueError("Semantic required-field registry must match declared tables")
    for table, columns in required_fields.items():
        if (not isinstance(columns, list)
                or any(not isinstance(column, str) or not _IDENTIFIER.fullmatch(column) for column in columns)
                or not set(columns).issubset(tables[table])):
            raise ValueError(f"Invalid required fields for semantic table: {table}")
    approved_joins = set()
    for join in allowed_joins:
        if not isinstance(join, dict) or set(join) != {"left", "right", "type"}:
            raise ValueError("Invalid semantic join declaration")
        left_table, left_dot, left_column = str(join["left"]).partition(".")
        right_table, right_dot, right_column = str(join["right"]).partition(".")
        if (not left_dot or not right_dot or left_table not in allowed or right_table not in allowed
                or left_column not in allowed[left_table] or right_column not in allowed[right_table]
                or join["type"] not in ("inner", "left")):
            raise ValueError("Semantic join uses unknown fields or type")
        approved_joins.add((join["left"], join["right"], join["type"]))
    metric_ids = set()
    metric_fields = {
        "metric_id", "label", "formula", "time_basis", "refund_status", "result_unit", "definition_version",
        "effective_from", "grain", "source_tables", "lineage", "valid_dimensions", "access_scopes",
        "definition_source", "example_question", "required_data_versions", "business_domain",
        "numerator_definition", "denominator_definition", "timezone", "freshness",
    }
    for metric in metrics:
        if not isinstance(metric, dict):
            raise ValueError("Invalid semantic metric")
        metric_id = metric.get("metric_id")
        if not isinstance(metric_id, str) or not _IDENTIFIER.fullmatch(metric_id) or metric_id in metric_ids:
            raise ValueError("Invalid or duplicate semantic metric id")
        metric_ids.add(metric_id)
        if metric_fields != set(metric):
            raise ValueError(f"Semantic metric fields do not match schema: {metric_id}")
        if not all(isinstance(metric.get(field), str) and metric[field].strip()
                   for field in ("label", "formula", "time_basis", "refund_status", "result_unit")):
            raise ValueError(f"Invalid semantic formula or metadata: {metric_id}")
        if metric["result_unit"] not in {"ratio", "cents", "count", "mixed"}:
            raise ValueError(f"Invalid semantic result unit: {metric_id}")
        for field in ("source_tables", "lineage", "valid_dimensions", "access_scopes", "required_data_versions"):
            if not isinstance(metric.get(field), list) or not all(isinstance(value, str) for value in metric[field]):
                raise ValueError(f"Invalid semantic metric fields: {metric_id}")
        for field in metric.get("lineage", []):
            table, separator, column = field.partition(".")
            if not separator or table not in tables or column not in tables[table]:
                raise ValueError(f"Unknown semantic lineage field: {field}")
            if column not in allowed[table]:
                raise ValueError(f"Semantic lineage exceeds field allowlist: {field}")
        if not set(metric.get("source_tables", [])).issubset(tables):
            raise ValueError(f"Unknown semantic source table: {metric_id}")
        if not set(metric.get("valid_dimensions", [])).issubset(dimensions):
            raise ValueError(f"Unknown semantic dimension for metric: {metric_id}")
        template = templates.get(metric_id)
        if isinstance(template, str):
            if template not in REVIEWED_QUERY_TEMPLATES:
                raise ValueError(f"Missing reviewed query template: {metric_id}")
        elif isinstance(template, dict):
            if template.get("kind") == "aggregate":
                _validate_declarative_template(template, metric, model, approved_joins)
            elif template.get("kind") == "reviewed_sql":
                _validate_reviewed_sql_template(template, metric)
            else:
                raise ValueError(f"Unknown semantic query template kind: {metric_id}")
        else:
            raise ValueError(f"Missing reviewed query template: {metric_id}")
    for name, dimension in dimensions.items():
        source = dimension.get("source") if isinstance(dimension, dict) else None
        table, separator, column = str(source).partition(".")
        dimension_fields = {"source", "grain", "sensitivity"}
        if isinstance(dimension, dict) and "expression" in dimension:
            dimension_fields.add("expression")
        if name == "region":
            dimension_fields.update({"values", "aliases"})
        if (not isinstance(name, str) or not _IDENTIFIER.fullmatch(name) or not separator
                or not isinstance(dimension, dict) or set(dimension) != dimension_fields
                or not isinstance(dimension.get("grain"), str) or not dimension["grain"].strip()
                or not isinstance(dimension.get("sensitivity"), str) or not dimension["sensitivity"].strip()
                or ("expression" in dimension and dimension["expression"] not in {"utc_day", "utc_month"})
                or table not in allowed or column not in allowed[table]):
            raise ValueError(f"Invalid semantic dimension source: {name}")
        if name == "region":
            values = dimension.get("values")
            aliases = dimension.get("aliases", {})
            if (not isinstance(values, list) or not values
                    or not all(isinstance(value, str) and value.strip() for value in values)
                    or not isinstance(aliases, dict)
                    or any(not isinstance(alias, str) or not alias.strip() or target not in values
                           for alias, target in aliases.items())):
                raise ValueError("Invalid semantic region values or aliases")
    if set(templates) != metric_ids:
        raise ValueError("Query template registry must match semantic metric IDs")
    return model


def _validate_declarative_template(template: dict, metric: dict, model: dict, approved_joins: set) -> None:
    expected = {"kind", "source_table", "value_field", "aggregation", "time_field", "joins", "filters", "dimensions"}
    optional = {"region_field", "join_filters", "empty_value", "aggregates", "derived",
                "grain_field", "dimension_defaults", "vm_step_budget"}
    if (set(template) - expected - optional or not expected.issubset(template)
            or template.get("kind") != "aggregate"):
        raise ValueError("Invalid declarative query template structure")

    def check_field(reference: object) -> tuple[str, str]:
        if not isinstance(reference, str) or reference.count(".") != 1:
            raise ValueError("Declarative template field must be table.column")
        table, column = reference.split(".")
        if table not in model["allowed_fields"] or column not in model["allowed_fields"][table]:
            raise ValueError("Declarative template field is outside semantic allowlist")
        if reference not in metric["lineage"]:
            raise ValueError("Declarative template field is outside metric lineage")
        return table, column

    source = template.get("source_table")
    if not isinstance(source, str) or source not in model["tables"] or source not in metric["source_tables"]:
        raise ValueError("Declarative template source table is not declared by metric")
    if not isinstance(template.get("aggregation"), str) or template["aggregation"] not in {"sum", "count", "avg", "min", "max"}:
        raise ValueError("Unsupported declarative aggregation")
    value_table, _ = check_field(template.get("value_field"))
    time_table, _ = check_field(template.get("time_field"))
    if time_table not in metric["source_tables"] or value_table not in metric["source_tables"]:
        raise ValueError("Declarative time field is outside metric sources")

    available_tables = {source}
    joins = template.get("joins")
    if not isinstance(joins, list):
        raise ValueError("Declarative joins must be a list")
    for join in joins:
        if not isinstance(join, dict) or set(join) != {"left", "right", "type"}:
            raise ValueError("Invalid declarative join structure")
        if not all(isinstance(join[key], str) for key in ("left", "right", "type")):
            raise ValueError("Invalid declarative join values")
        left_table, _ = check_field(join["left"])
        right_table, _ = check_field(join["right"])
        key = (join["left"], join["right"], join["type"])
        if (left_table not in available_tables or right_table in available_tables
                or right_table not in metric["source_tables"] or key not in approved_joins):
            raise ValueError("Declarative join is not approved")
        available_tables.add(right_table)
    if "join_filters" in template:
        join_filters = template["join_filters"]
        if not isinstance(join_filters, list):
            raise ValueError("Declarative join filters must be a list")
        for item in join_filters:
            if (not isinstance(item, dict) or set(item) != {"join_index", "field", "operator", "value"}
                    or not isinstance(item["join_index"], int) or isinstance(item["join_index"], bool)
                    or not 0 <= item["join_index"] < len(joins)
                    or item["operator"] != "eq"):
                raise ValueError("Invalid declarative join filter")
            table, _ = check_field(item["field"])
            joined_table = joins[item["join_index"]]["right"].split(".", 1)[0]
            if table != joined_table or not isinstance(item["value"], (str, int, float)):
                raise ValueError("Declarative join filter must constrain its joined table")
    if "empty_value" in template and (
            not isinstance(template["empty_value"], (int, float))
            or isinstance(template["empty_value"], bool)):
        raise ValueError("Declarative empty aggregate value must be numeric")
    if "vm_step_budget" in template and (
            not isinstance(template["vm_step_budget"], int)
            or isinstance(template["vm_step_budget"], bool)
            or not 1 <= template["vm_step_budget"] <= 10_000_000):
        raise ValueError("Invalid declarative VM step budget")
    if "aggregates" in template:
        aggregates = template["aggregates"]
        if not isinstance(aggregates, list) or not aggregates:
            raise ValueError("Declarative aggregates must be a non-empty list")
        aliases = set()
        aggregate_operations = {}
        for aggregate in aggregates:
            if (not isinstance(aggregate, dict)
                    or set(aggregate) - {"field", "aggregation", "alias", "distinct", "rollup",
                                         "weight_field", "null_weight"}
                    or not {"field", "aggregation", "alias"}.issubset(aggregate)
                    or aggregate["aggregation"] not in {"sum", "count", "avg", "min", "max"}
                    or not isinstance(aggregate["alias"], str)
                    or not _IDENTIFIER.fullmatch(aggregate["alias"])
                    or aggregate["alias"] in aliases
                    or ("distinct" in aggregate and not isinstance(aggregate["distinct"], bool))
                    or (aggregate.get("distinct", False) and aggregate["aggregation"] != "count")):
                raise ValueError("Invalid declarative aggregate specification")
            if "rollup" in aggregate and aggregate["rollup"] != "sum":
                raise ValueError("Unsupported declarative aggregate rollup")
            field_table, _ = check_field(aggregate["field"])
            if field_table not in available_tables:
                raise ValueError("Declarative aggregate references an unjoined table")
            if "weight_field" in aggregate:
                weight_table, _ = check_field(aggregate["weight_field"])
                if (weight_table not in available_tables or aggregate["aggregation"] != "sum"
                        or "null_weight" not in aggregate
                        or not isinstance(aggregate["null_weight"], (int, float))
                        or isinstance(aggregate["null_weight"], bool)):
                    raise ValueError("Weighted declarative SUM requires an allowed weight and numeric null weight")
            elif "null_weight" in aggregate:
                raise ValueError("Declarative null weight requires a weight field")
            aliases.add(aggregate["alias"])
            aggregate_operations[aggregate["alias"]] = aggregate["aggregation"]
        if "grain_field" in template:
            grain_table, _ = check_field(template["grain_field"])
            if grain_table not in available_tables or any("rollup" not in item for item in aggregates):
                raise ValueError("Grain-aware aggregates require joined grain field and rollups")
        elif any("rollup" in item for item in aggregates):
            raise ValueError("Aggregate rollups require a grain field")
    if "derived" in template:
        derived_fields = template["derived"]
        if not isinstance(derived_fields, list) or not derived_fields or "aggregates" not in template:
            raise ValueError("Declarative derived fields require aggregate outputs")
        for item in derived_fields:
            is_ratio = isinstance(item, dict) and set(item) == {
                "alias", "numerator", "denominator", "operation"
            } and item.get("operation") == "ratio"
            is_share = isinstance(item, dict) and set(item) == {
                "alias", "numerator", "operation"
            } and item.get("operation") == "share"
            is_total = isinstance(item, dict) and set(item) == {
                "alias", "numerator", "operation"
            } and item.get("operation") == "total"
            references = ("alias", "numerator", "denominator") if is_ratio else ("alias", "numerator")
            if (not (is_ratio or is_share or is_total)
                    or not all(isinstance(item[field], str) and _IDENTIFIER.fullmatch(item[field])
                               for field in references)
                    or item["numerator"] not in aliases
                    or (is_ratio and item["denominator"] not in aliases)
                    or item["alias"] in aliases):
                raise ValueError("Invalid declarative derived field")
            if (is_share or is_total) and (aggregate_operations.get(item["numerator"]) != "sum"
                             or "grain_field" in template):
                raise ValueError("Share and total derived fields require a non-grain SUM aggregate")
            aliases.add(item["alias"])
    if value_table not in available_tables or time_table not in available_tables:
        raise ValueError("Declarative fields reference an unjoined table")

    filters = template.get("filters")
    if not isinstance(filters, list):
        raise ValueError("Declarative filters must be a list")
    for item in filters:
        if not isinstance(item, dict) or set(item) != {"field", "operator", "value"}:
            raise ValueError("Invalid declarative filter structure")
        if not isinstance(item["operator"], str):
            raise ValueError("Unsupported declarative filter")
        field_table, _ = check_field(item["field"])
        value = item["value"]
        if (field_table not in available_tables or item["operator"] not in {"eq", "in"}
                or (item["operator"] == "eq" and not isinstance(value, (str, int, float)))
                or (item["operator"] == "in" and (not isinstance(value, list) or not value
                    or any(not isinstance(entry, (str, int, float)) for entry in value)))):
            raise ValueError("Unsupported declarative filter")

    dimensions = template.get("dimensions")
    if not isinstance(dimensions, dict) or not set(dimensions).issubset(metric["valid_dimensions"]):
        raise ValueError("Declarative dimensions exceed metric contract")
    for name, reference in dimensions.items():
        field_table, _ = check_field(reference)
        if field_table not in available_tables:
            raise ValueError("Declarative dimension references an unjoined table")
        if reference != model["dimensions"].get(name, {}).get("source"):
            raise ValueError("Declarative dimension source differs from semantic model")

    if "dimension_defaults" in template:
        defaults = template["dimension_defaults"]
        if (not isinstance(defaults, dict) or not set(defaults).issubset(dimensions)
                or any(not isinstance(value, str) or not value.strip() for value in defaults.values())):
            raise ValueError("Invalid declarative dimension defaults")

    if "region_field" in template:
        region_table, _ = check_field(template["region_field"])
        if (region_table not in available_tables
                or template["region_field"] != model["dimensions"].get("region", {}).get("source")):
            raise ValueError("Declarative region filter differs from semantic model")


def _validate_reviewed_sql_template(template: dict, metric: dict) -> None:
    expected = {"kind", "variants", "bindings", "date_timezone", "allow_region"}
    if set(template) != expected or template.get("kind") != "reviewed_sql":
        raise ValueError("Invalid reviewed SQL template structure")
    variants = template.get("variants")
    bindings = template.get("bindings")
    if (not isinstance(variants, dict) or set(variants) != {"all", *metric["valid_dimensions"]}
            or not isinstance(bindings, list)
            or bindings != ["start_boundary_utc", "end_boundary_utc",
                            "start_boundary_utc", "end_boundary_utc"]):
        raise ValueError("Reviewed SQL variants or parameter bindings differ from metric contract")
    if template.get("date_timezone") not in {"UTC", "Asia/Shanghai"} or template.get("allow_region") is not False:
        raise ValueError("Unsupported reviewed SQL date or region contract")
    for sql in variants.values():
        if not isinstance(sql, str) or not sql.strip() or len(sql) > 20_000 or sql.count("?") != len(bindings):
            raise ValueError("Invalid reviewed SQL text or parameter bindings")
        validate_sql(sql, max_ast_nodes=600)
        tree = sqlglot.parse_one(sql, read="sqlite")
        cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
        tables = {table.name.lower() for table in tree.find_all(exp.Table)} - cte_names
        if not tables or not tables.issubset(set(metric["source_tables"])):
            raise ValueError("Reviewed SQL reads tables outside metric lineage")


def _required_schema_for_version(model: dict, data_version: str | None) -> tuple[set[str], dict[str, set[str]]]:
    required_tables = set(model["required_tables"])
    required_fields = {table: set(columns) for table, columns in model["required_fields"].items()
                       if table in required_tables}
    for metric in model["metrics"]:
        versions = metric["required_data_versions"]
        if data_version is not None and versions and data_version not in versions:
            continue
        for table in metric["source_tables"]:
            required_tables.add(table)
            required_fields.setdefault(table, set()).update(model["required_fields"].get(table, ()))
        for reference in metric["lineage"]:
            table, column = reference.split(".", 1)
            required_fields.setdefault(table, set()).add(column)
    return required_tables, required_fields


def validate_database_schema(connection) -> None:
    """Check active metric fields; unmodeled extra columns remain inaccessible to SQL."""
    model = load_semantic_model()
    cursor = connection.cursor()
    try:
        actual_by_table = {}
        for table in model["tables"]:
            cursor.execute(f'PRAGMA table_info("{table}")')
            actual_by_table[table] = {row[1] for row in cursor.fetchall()}
        for table in model["required_tables"]:
            if not set(model["required_fields"][table]).issubset(actual_by_table.get(table, set())):
                raise ValueError(f"Database schema is missing required fields: {table}")
        cursor.execute("SELECT value FROM data_meta WHERE key = ?", ("data_version",))
        version_row = cursor.fetchone()
        data_version = (version_row[0] if version_row and isinstance(version_row[0], str)
                        else model["data_contract_version"])
        required_tables, required_fields = _required_schema_for_version(model, data_version)
        for table, actual in actual_by_table.items():
            if not actual and table not in required_tables:
                continue
            if not actual or not required_fields.get(table, set()).issubset(actual):
                raise ValueError(f"Database schema is missing required fields: {table}")
    finally:
        cursor.close()


def validate_postgres_schema(connection) -> None:
    """Check visible PostgreSQL columns without reading table rows."""
    model = load_semantic_model()
    cursor = connection.execute(
        "SELECT relation.relname, attribute.attname "
        "FROM pg_catalog.pg_attribute AS attribute "
        "JOIN pg_catalog.pg_class AS relation ON relation.oid = attribute.attrelid "
        "JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace "
        "WHERE namespace.nspname = ANY(current_schemas(false)) "
        "AND relation.relkind IN ('r', 'p') AND attribute.attnum > 0 AND NOT attribute.attisdropped"
    )
    actual: dict[str, set[str]] = {}
    for table, column in cursor.fetchall():
        actual.setdefault(table, set()).add(column)
    for table in model["required_tables"]:
        if not set(model["required_fields"][table]).issubset(actual.get(table, set())):
            raise ValueError(f"Database schema is missing required fields: {table}")
    version_row = connection.execute(
        "SELECT value FROM data_meta WHERE key = %s", ("data_version",)
    ).fetchone()
    data_version = (version_row[0] if version_row and isinstance(version_row[0], str)
                    else model["data_contract_version"])
    required_tables, required_fields = _required_schema_for_version(model, data_version)
    for table in model["tables"]:
        columns = actual.get(table, set())
        if not columns and table not in required_tables:
            continue
        if not columns or not required_fields.get(table, set()).issubset(columns):
            raise ValueError(f"Database schema is missing required fields: {table}")


def validate_sqlite_database(path: Path) -> None:
    """Validate an existing SQLite file without creating or modifying it."""
    if path is None:
        return
    path = Path(path)
    if not path.is_file():
        return
    uri = f"{path.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        validate_database_schema(connection)
    finally:
        connection.close()
