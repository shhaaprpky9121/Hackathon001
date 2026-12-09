"""Evaluate policy expressions over task metadata and observed facts.

null means unreadable/unknown. A visual field confirmed absent in a complete,
clear inspection scope is listed in facts.absent. Booleans are observations.
"""
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, DecimalException
from urllib.parse import urlsplit

from normalize import model_key


ABSENT = object()


def text(value):
    if not isinstance(value, str):
        raise TypeError("expected text")
    return unicodedata.normalize("NFKC", value).strip()


def model(value):
    return model_key(text(value))


def number(value):
    if type(value) not in (int, float, str, Decimal):
        raise TypeError("expected number")
    result = Decimal(text(value) if isinstance(value, str) else str(value))
    if not result.is_finite():
        raise ValueError("expected finite number")
    return result


def calendar(value):
    value = text(value)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("expected YYYY-MM-DD")
    return date.fromisoformat(value)


def is_valid(convert, value):
    try:
        convert(value)
        return True
    except (ValueError, TypeError, DecimalException):
        return False


def model_set(values):
    if not isinstance(values, list):
        raise TypeError("expected model list")
    return {model(x) for x in values}


def components_match(observed, declared):
    if not isinstance(observed, list) or not isinstance(declared, list):
        raise TypeError("expected component list")
    expected = {text(row["component_id"]): model(row["model"]) for row in declared}
    if "" in expected or len(expected) != len(declared):
        raise ValueError("invalid declared component_id")
    seen = set()
    unknown_ids = 0
    unknown_model = False
    for row in observed:
        if row is None or row.get("component_id") is None:
            unknown_ids += 1
            continue
        key = text(row["component_id"])
        if key in seen or key not in expected:
            return False
        seen.add(key)
        value = row.get("model")
        if value is None:
            unknown_model = True
        elif model(value) != expected[key]:
            return False
    if len(expected) - len(seen) != unknown_ids:
        return False
    return None if unknown_ids or unknown_model else True


def page_range(pages, expected):
    if type(expected) is not int or expected < 1:
        return None
    known = [x for x in pages if x is not None]
    if any(type(x) is not int or not 1 <= x <= expected for x in known):
        return False
    if expected - len(set(known)) > pages.count(None):
        return False
    return None if None in pages else True


def serials_unique(serials):
    known = [text(x) for x in serials if x is not None]
    if "" in known or len(known) != len(set(known)):
        return False
    return None if None in serials else True


def normalize_unit(pair, units):
    """Quantity in a declared unit, normalised through the shared unit table.

    识图模型两种写法都见过：``["0.75", "kg"]`` 与 ``{"value": "0.75", "unit": "kg"}``。
    两种都接受，避免同一原子能力在不同规则里各写一份解析。
    """
    if isinstance(pair, dict):
        value, unit = pair.get("value"), pair.get("unit")
    elif isinstance(pair, list) and len(pair) == 2:
        value, unit = pair
    else:
        raise TypeError("expected [value, unit] or {value, unit}")
    if value is None or unit is None:
        return None
    return number(value) * number(units[text(unit)])


def specification_matches(rows, target, package_spec):
    """Check all visible mappings, including the requested model's specification."""
    if not isinstance(rows, list):
        raise TypeError("expected specification rows")
    wanted = model(target)
    specs = {}
    unknown = False
    for row in rows:
        if row is None or row.get("model") is None or row.get("spec") is None:
            unknown = True
            continue
        key = model(row["model"])
        spec = text(row["spec"])
        if not key or not spec or (key in specs and specs[key] != spec):
            return False
        specs[key] = spec
    if package_spec is ABSENT or (wanted not in specs and not unknown):
        return False
    if package_spec is not None and wanted in specs and specs[wanted] != text(package_spec):
        return False
    return None if unknown or package_spec is None else True


def sources(task):
    contexts = task.get("metadata", {}).get("material_context", {})
    values = [contexts.get(m["material_id"], {}).get("source_type")
              for m in task.get("materials", [])]
    if "photo" in values:
        return True
    if values and all(v in ("render", "design") for v in values):
        return False
    return None


def url_ok(value):
    value = text(value)
    return value.startswith("https://") and bool(urlsplit(value).hostname) and not re.search(r"\s", value)


def contains_all(content, required, strip_linebreaks=False):
    content = text(content)
    if strip_linebreaks:
        content = re.sub(r"\r?\n|\r", "", content)
    return all(phrase in content for phrase in required)


def comparable(a, b, compare):
    if a is ABSENT or b is ABSENT:
        return False
    if a is None or b is None:
        return None
    return compare(a, b)


def is_equal(a, b):
    return type(a) is type(b) and a == b


def valid_interval(start, end, review):
    return calendar(start) <= calendar(review) <= calendar(end)


OPS = {
    "eq": is_equal,
    "text_eq": lambda a, b: text(a) == text(b),
    "model_eq": lambda a, b: model(a) == model(b),
    "model_in": lambda a, b: model(a) in model_set(b),
    "model_set_eq": lambda a, b: model_set(a) == model_set(b),
    "in": lambda a, b: a in b,
    "subset": lambda a, b: set(a) <= set(b),
    "match": lambda value, pattern: bool(re.fullmatch(pattern, text(value))),
    "batch_date": lambda value, pattern: bool(re.fullmatch(pattern, text(value)))
    and is_valid(lambda x: datetime.strptime(x, "%Y%m%d"), text(value)[:8]),
    "url": url_ok,
    "nonempty": lambda value: bool(text(value)),
    "contains_all": contains_all,
    "date_valid": lambda value: is_valid(calendar, value),
    "date_le": lambda a, b: calendar(a) <= calendar(b),
    "date_lt": lambda a, b: calendar(a) < calendar(b),
    "interval": valid_interval,
    "elapsed": lambda start, review, days: 0 <= (calendar(review) - calendar(start)).days <= days,
    "prefix": lambda value, prefix: text(value).startswith(prefix),
    "strict_pos_int": lambda value: type(value) is int and value > 0,
    "num_eq": lambda a, b: number(a) == number(b),
    "num_le": lambda a, b: number(a) <= number(b),
    "num_lt": lambda a, b: number(a) < number(b),
    "unit": normalize_unit,
    "ratio": lambda a, b, factor: number(b) > 0 and number(a) >= number(b) * number(factor),
    "relative_difference": lambda a, b, tolerance: abs(a - b) <= max(a, b) * number(tolerance),
    "sum_eq": lambda a, b, c, total: number(a) + number(b) + number(c) == number(total),
    "length": len,
    "steps_eq": lambda observed, required: [text(step) for step in observed] == required,
    "pages": page_range,
    "serials_unique": serials_unique,
    "source_photo": sources,
    "component_eq": components_match,
    "specification_matches": specification_matches,
    "map": lambda key, table: table.get(text(key)),
}


CONTROL_OPS = {"and", "or", "not", "if", "known", "fallback", "absent", "valid_unit", "literal", "flag"}


def evaluate(expression, data):
    if isinstance(expression, str) and expression.startswith("$"):
        keys = expression[1:].split(".")
        if keys[0] == "facts" and keys[1] in (data["facts"].get("absent") or []):
            return ABSENT
        value = data
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value
    if not isinstance(expression, dict):
        return expression
    if len(expression) != 1:
        return expression
    op, args = next(iter(expression.items()))
    if op == "literal":
        return args
    if op not in OPS and op not in CONTROL_OPS:
        raise ValueError(f"unknown policy operator: {op}")
    values = [evaluate(arg, data) for arg in args]
    if op == "and":
        return False if any(v is False for v in values) else (True if all(v is True for v in values) else None)
    if op == "or":
        return True if any(v is True for v in values) else (False if all(v is False for v in values) else None)
    if op == "not":
        return not values[0] if isinstance(values[0], bool) else None
    if op == "if":
        condition, yes, no = values
        return yes if condition is True else no if condition is False else None
    if op == "known":
        return values[0] is not None and values[0] is not ABSENT
    if op == "fallback":
        return values[1] if values[0] is None else values[0]
    if op == "absent":
        return values[0] is ABSENT
    if op == "flag":
        # 事实的布尔语义：direct bool 直接用；{exists: bool} 这类对象取 exists。
        # 同一条事实可能写成 bool 或带定位信息的对象，判定层统一收口，
        # 不必每份 policy 各写一次 .exists 路径。
        value = values[0]
        if value is ABSENT:
            return False
        if isinstance(value, bool):
            return value
        if isinstance(value, dict):
            flag = value.get("exists")
            return flag if isinstance(flag, bool) else None
        return None
    if op == "valid_unit":
        quantity, units = values
        if quantity is None:
            return None
        if quantity is ABSENT:
            return False
        try:
            return True if normalize_unit(quantity, units) is not None else None
        except (KeyError, ValueError, TypeError, DecimalException):
            return False
    if op == "specification_matches" and values[0] is not None and values[0] is not ABSENT:
        try:
            return specification_matches(*values)
        except (TypeError, ValueError, KeyError):
            return None
    if op in ("text_eq", "model_eq", "num_eq"):
        try:
            return comparable(*values, OPS[op])
        except (TypeError, ValueError, DecimalException):
            return None
    if any(value is ABSENT for value in values):
        return False
    if any(value is None for value in values):
        return None
    try:
        return OPS[op](*values)
    except (TypeError, ValueError, KeyError, DecimalException):
        return None


def run(task, facts, params):
    """Return the stage, result and specific checks used for the decision."""
    data = {"task": task, "facts": facts}
    gate = evaluate(params["applies_when"], data)
    if gate is False:
        return "S02", "pass", "not_applicable", "rule_not_applicable", [params["scope"]]
    if gate is not True:
        return "S02", "ambiguous", "unknown", "applicability_unknown", [params["scope"]]
    for item in params.get("priority", []):
        if evaluate(item["when"], data) is True:
            return "S03", "ambiguous", "applicable", item["code"], [item["reason"]]
    results = [(evaluate(check["test"], data), check["name"]) for check in params["checks"]]
    failed = [name for value, name in results if value is False]
    unknown = [name for value, name in results if value is not True and value is not False]
    if failed:
        return "S04", "reject", "applicable", "requirement_not_met", failed
    if unknown:
        return "S05", "ambiguous", "applicable", "insufficient_evidence", unknown
    return "S06", "pass", "applicable", "all_requirements_met", [name for _, name in results]
