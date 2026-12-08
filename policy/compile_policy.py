# -*- coding: utf-8 -*-
"""规则原文 → policy_params 的模型编译（build 期），带静态校验与双轨对拍。

现在 62 份 policy_params 是人读规则手写的：规则一改，就得重读重写。
本模块把「解释权」提到 build 期——模型读规则原文 + SOP 结构，产出
decision_type 与 policy_params，然后必须过三道闸门才允许替换手写版：

  1. 结构闸：键集、判定器类型、DSL 算子、$facts 引用必须合法；
  2. 阈值闸：候选里出现的每个数字都要能在规则原文/SOP 里找到，禁止自补；
  3. 行为闸：给了 facts fixture 就用同一批事实把候选与手写版各判一遍，
     逐条比 label/applicability；没给 fixture 就标 unverified，不假装验过。

默认 build 不进入本模块（mode=off），产物逐字节不变；shadow 只出报告，
apply 才替换 policy_params，且只在闸门全过时替换单条规则。
"""
import hashlib
import json
import os
import re
import time
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 现行引擎只认这四种判定器；B001 走专用 decide（结构不同，不参与编译）
DECISION_TYPES = ("fact_checks", "material_presence", "size_carrier", "required_text")

REQUIRED_KEYS = {
    "fact_checks": {"decision_type", "scope", "applies_when", "facts", "checks"},
    "material_presence": {"decision_type", "applicability"},
    "size_carrier": {"decision_type", "applicability", "size_threshold_mm", "threshold_op"},
    "required_text": {"decision_type", "applicability", "required_text"},
}
OPTIONAL_KEYS = {"fact_checks": {"priority"}, "material_presence": set(),
                 "size_carrier": set(), "required_text": set()}

OPS = {"eq", "text_eq", "model_eq", "model_in", "model_set_eq", "in", "subset", "match",
       "batch_date", "url", "nonempty", "contains_all", "date_valid", "date_le", "date_lt",
       "interval", "elapsed", "prefix", "strict_pos_int", "num_eq", "num_le", "num_lt",
       "unit", "ratio", "relative_difference", "sum_eq", "length", "steps_eq", "pages",
       "serials_unique", "source_photo", "component_eq", "specification_matches", "map"}
CONTROL_OPS = {"and", "or", "not", "if", "known", "fallback", "absent", "valid_unit",
               "literal", "flag"}
ALL_OPS = OPS | CONTROL_OPS

PROMPT_VERSION = "compile-v1"
CACHE_ENV = "O2_COMPILE_CACHE"


# ------------------------------------------------------------------ 提示词
def _rule_corpus(entry, general=None, supplement=None):
    """把规则原文与 SOP 说明拼成唯一可引用语料（阈值闸也用它）。"""
    parts = list(entry.get("source_quotes") or [])
    sop = entry.get("sop") or {}
    parts.append(json.dumps(sop, ensure_ascii=False))
    for extra in (general, supplement):
        if extra:
            parts.append(json.dumps(extra, ensure_ascii=False))
    return "\n".join(str(p) for p in parts)


def build_prompt(entry, general=None, supplement=None):
    corpus = _rule_corpus(entry, general, supplement)
    schema_block = """允许的判定器与参数骨架（只按其中一种输出）：
A. fact_checks（大多数规则）：
   {"decision_type":"fact_checks","scope":"<本规则的适用范围一句话>","applies_when":<布尔表达式>,
    "facts":{ "<字段名>": "<这个字段要观察什么、什么时候填 null>", ... },
    "checks":[{"name":"<检查项中文短名>","test":<布尔表达式>}, ...],
    "priority":[{"when":<表达式>,"code":"<原因码>","reason":"<为什么优先判 ambiguous>"}]（可选）}
B. material_presence：{"decision_type":"material_presence","applicability":{"fields":[...],"values":{...}}}
C. size_carrier：{"decision_type":"size_carrier","applicability":{"fields":[...],"values":{...}},
    "size_threshold_mm":<数字>,"threshold_op":"lt_allows_tag"}
D. required_text：{"decision_type":"required_text","applicability":{"fields":[...],"values":{...}},
    "required_text":"<规则原文里逐字给出的文案>"}

表达式语法：{"eq":["$facts.字段", true]}、{"and":[...]}、{"or":[...]}、{"not":[...]}、
{"if":[条件,真值,假值]}、{"known":[...]}、{"in":["$task.metadata.x",[...]]}、
{"source_photo":["$task"]} 等；变量只能引用 $facts.<字段名>、$facts.absent、$task。
可用算子仅限：%s

硬性要求：
1. 不改写规则原文，不改变判定顺序：适用性 → 特别规则/冲突 → 已证实不满足 → 影响结论的未知 → 通过。
2. 禁止自补：候选里出现的每个数字（阈值、天数、页数、比例）都必须能在下面语料里逐字找到；
   规则没给阈值就不要编一个，把缺口写进 unsupported。
3. 只有"完整清晰范围内确认缺失"才允许用 $facts.absent；读不清一律 null，不能用 false 代替。
4. 无业务关联证据（档案号、运输记录等）不得当作同一字段/同一型号的关联。
5. 字段名用英文 snake_case，facts 的说明用中文，和现有口径风格一致。
6. 只输出一个 JSON 对象，不要代码围栏，不要解释性前后文：
   {"decision_type":"...","policy_params":{...},"rationale":"<一句话说明你凭什么这样编译>",
    "unsupported":["<原文未定义、你拒绝自补的点>", ...]}

规则：%s v%s
规则原文与 SOP 语料：
%s
""" % (", ".join(sorted(ALL_OPS)), entry["rule_id"], entry["rule_version"], corpus)
    return schema_block


# ------------------------------------------------------------------ 解析
def parse_output(text):
    """从模型输出取 JSON 对象，容忍围栏与前后文字。"""
    body = (text or "").strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else body
        body = body.rsplit("```", 1)[0].strip()
    try:
        obj = json.loads(body)
    except ValueError:
        start, end = body.find("{"), body.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("响应里没有 JSON 对象")
        obj = json.loads(body[start:end + 1])
    if not isinstance(obj, dict):
        raise ValueError("响应不是 JSON 对象")
    return obj


# ------------------------------------------------------------------ 闸门
def _norm(text):
    return unicodedata.normalize("NFKC", str(text))


def numbers_in(text):
    return {m.group(0) for m in re.finditer(r"\d+(?:\.\d+)?", _norm(text))}


def _collect_numbers(value, out):
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        out.add(str(value).rstrip("0").rstrip(".") if isinstance(value, float) else str(value))
        out.add(str(value))
    elif isinstance(value, dict):
        for item in value.values():
            _collect_numbers(item, out)
    elif isinstance(value, list):
        for item in value:
            _collect_numbers(item, out)


def _walk(expr, facts_keys, errors, where):
    if isinstance(expr, list):
        for i, item in enumerate(expr):
            _walk(item, facts_keys, errors, f"{where}[{i}]")
        return
    if isinstance(expr, dict):
        for op, args in expr.items():
            if op not in ALL_OPS:
                errors.append(f"{where}: 未知算子 {op}")
                continue
            _walk(args, facts_keys, errors, f"{where}.{op}")
        return
    if isinstance(expr, str) and expr.startswith("$"):
        path = expr[1:].split(".")
        if path[0] == "facts":
            if len(path) >= 3 and path[1] == "absent":
                return
            if len(path) < 2:
                errors.append(f"{where}: $facts 必须带字段名")
            elif path[1] not in facts_keys:
                errors.append(f"{where}: 引用了未声明的事实字段 {path[1]}")
        elif path[0] != "task":
            errors.append(f"{where}: 变量只能用 $facts 或 $task，收到 {expr}")


def validate(candidate, reference, corpus):
    """结构闸 + 阈值闸。返回 (errors, warnings)。"""
    errors, warnings = [], []
    if not isinstance(candidate, dict):
        return ["候选不是 JSON 对象"], warnings
    dtype = candidate.get("decision_type")
    ref_dtype = (reference or {}).get("decision_type")
    if dtype not in DECISION_TYPES:
        errors.append(f"decision_type 不合法：{dtype}")
        return errors, warnings
    if ref_dtype and dtype != ref_dtype:
        warnings.append(f"判定器类型与手写版不同：{ref_dtype} → {dtype}（会改变识图契约）")
    params = candidate.get("policy_params")
    if not isinstance(params, dict):
        return errors + ["缺少 policy_params 对象"], warnings
    required = REQUIRED_KEYS[dtype]
    missing = required - set(params)
    extra = {k for k in set(params) - required - OPTIONAL_KEYS[dtype] if not k.startswith("_")}
    if missing:
        errors.append("缺少必需键：" + ",".join(sorted(missing)))
    if extra:
        errors.append("出现未声明键：" + ",".join(sorted(extra)))
    if params.get("decision_type") not in (None, dtype):
        errors.append("policy_params.decision_type 与外层不一致")

    facts = params.get("facts") or {}
    if dtype == "fact_checks" and not isinstance(facts, dict):
        errors.append("facts 必须是对象")
        facts = {}
    facts_keys = set(facts) if isinstance(facts, dict) else set()
    if dtype == "fact_checks":
        for field, desc in facts.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]*", field):
                warnings.append(f"事实字段不是 snake_case：{field}")
            if not isinstance(desc, str) or len(desc.strip()) < 4:
                errors.append(f"事实字段缺少可读说明：{field}")
        for key in ("applies_when",):
            if key in params:
                _walk(params[key], facts_keys, errors, key)
        for i, check in enumerate(params.get("checks") or []):
            if not isinstance(check, dict) or "name" not in check or "test" not in check:
                errors.append(f"checks[{i}] 必须含 name 与 test")
                continue
            _walk(check["test"], facts_keys, errors, f"checks[{i}].test")
        for i, item in enumerate(params.get("priority") or []):
            if not isinstance(item, dict) or not {"when", "code", "reason"} <= set(item):
                errors.append(f"priority[{i}] 必须含 when/code/reason")
                continue
            _walk(item["when"], facts_keys, errors, f"priority[{i}].when")
    if dtype in ("material_presence", "size_carrier", "required_text"):
        app = params.get("applicability") or {}
        if not isinstance(app, dict) or "fields" not in app or "values" not in app:
            errors.append("applicability 必须含 fields 与 values")
        else:
            got, want = set(app["fields"]), set(app["values"])
            if got != want:
                errors.append("applicability.fields 与 values 键不一致")
        if dtype == "required_text" and not str(params.get("required_text") or "").strip():
            errors.append("required_text 为空")
        if dtype == "size_carrier" and params.get("threshold_op") != "lt_allows_tag":
            errors.append("threshold_op 只支持 lt_allows_tag")

    allowed_numbers = numbers_in(corpus)
    found = set()
    _collect_numbers(candidate, found)
    invented = sorted(n for n in found
                      if n not in allowed_numbers and n.rstrip("0").rstrip(".") not in allowed_numbers)
    for n in invented:
        errors.append(f"阈值闸：数字 {n} 在规则原文/SOP 里找不到（禁止自补）")
    return errors, warnings


def static_diff(reference, candidate, limit=12):
    """列出候选与手写版的键级差异，供人复核（不判对错）。"""
    diffs = []

    def walk(a, b, path):
        if len(diffs) >= limit:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                if key not in b:
                    diffs.append({"at": f"{path}.{key}", "kind": "removed", "reference": a[key]})
                elif key not in a:
                    diffs.append({"at": f"{path}.{key}", "kind": "added", "candidate": b[key]})
                else:
                    walk(a[key], b[key], f"{path}.{key}")
            return
        if a != b:
            diffs.append({"at": path, "kind": "changed", "reference": a, "candidate": b})

    walk(reference or {}, candidate or {}, "$")
    return diffs


def contract_impact(reference, candidate):
    """候选会不会动到识图契约（facts 字段表是观察缓存指纹的一部分）。"""
    ref_facts = (reference or {}).get("facts") or {}
    new_facts = (candidate or {}).get("facts") or {}
    ref_keys, new_keys = set(ref_facts), set(new_facts)
    dtype_changed = (reference or {}).get("decision_type") != (candidate or {}).get("decision_type")
    changed = dtype_changed or bool(ref_keys - new_keys) or bool(new_keys - ref_keys)
    return {
        "observe_contract_changed": changed,
        "keys_added": sorted(new_keys - ref_keys),
        "keys_removed": sorted(ref_keys - new_keys),
        "observe_cache_reusable": not changed,
    }


def replay(reference, candidate, fixture_rows, decide):
    """同一批事实，手写版与候选各判一遍，逐条比 label/applicability。"""
    diffs = []
    for row in fixture_rows:
        task, facts = row["task"], row["facts"]
        ref = decide(task, facts, {"policy_params": reference})
        cand = decide(task, facts, {"policy_params": candidate})
        if ref["execution_status"] != "completed":
            continue
        if cand["execution_status"] != "completed":
            diffs.append({"audit_unit_id": row.get("audit_unit_id"),
                          "why": "候选执行失败", "candidate": cand.get("reason_code")})
        elif (cand["label"], cand["applicability"]) != (ref["label"], ref["applicability"]):
            diffs.append({"audit_unit_id": row.get("audit_unit_id"),
                          "why": "结论不同",
                          "reference": [ref["label"], ref["applicability"]],
                          "candidate": [cand["label"], cand["applicability"]]})
    return diffs


# ------------------------------------------------------------------ 调用
def _cache_path(key):
    raw = os.environ.get(CACHE_ENV)
    if raw is not None and raw.strip().lower() in {"off", "0", "false", "no"}:
        return None
    root = Path(raw) if raw and raw.strip() else HERE / ".compile_cache"
    return root / f"{key.replace('@', '__')}.json"


def compile_rule(entry, reference, model, general=None, supplement=None, call=None,
                 client=None, timeout=300):
    """编译单条规则。返回 report item（不含 applied 决策）。"""
    key = f"{entry['rule_id']}@{entry['rule_version']}"
    prompt = build_prompt(entry, general, supplement)
    prompt_sha = hashlib.sha256((PROMPT_VERSION + prompt).encode("utf-8")).hexdigest()
    item = {
        "rule_id": entry["rule_id"], "rule_version": entry["rule_version"],
        "reference_decision_type": (reference or {}).get("decision_type"),
        "prompt_sha256": prompt_sha, "model": model,
        "source": "error", "static_errors": [], "warnings": [],
        "diff": [], "contract": {}, "behaviour": {"status": "unverified_behaviour"},
        "candidate": None, "rationale": "", "unsupported": [],
    }
    raw = None
    cache = _cache_path(key)
    if cache is not None and cache.is_file():
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            if saved.get("prompt_sha256") == prompt_sha and saved.get("model") == model:
                raw, item["source"] = saved.get("response"), "cache"
        except (OSError, ValueError):
            raw = None
    if raw is None:
        started = time.monotonic()
        try:
            raw = (call or _default_call)(prompt, model, timeout)
            item["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
            item["source"] = "model"
            if cache is not None:
                try:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(json.dumps({
                        "prompt_sha256": prompt_sha, "model": model,
                        "response": raw, "ts": time.time(),
                    }, ensure_ascii=False, indent=1), encoding="utf-8")
                except OSError:
                    pass
        except RuntimeError as err:
            item["static_errors"] = [f"模型不可用：{err}"]
            return item
        except (OSError, ValueError, KeyError) as err:
            item["static_errors"] = [f"模型调用失败：{type(err).__name__}: {err}"]
            return item

    try:
        parsed = parse_output(raw)
    except ValueError as err:
        item["static_errors"] = [f"输出不是合法 JSON：{err}"]
        return item
    params = parsed.get("policy_params")
    if not isinstance(params, dict):
        item["static_errors"] = ["缺少 policy_params"]
        return item
    candidate = dict(params)
    candidate["decision_type"] = parsed.get("decision_type")
    item["candidate"] = candidate
    item["reference_params"] = reference
    item["rationale"] = parsed.get("rationale") or ""
    item["unsupported"] = parsed.get("unsupported") or []
    errors, warnings = validate({"decision_type": parsed.get("decision_type"),
                                 "policy_params": candidate},
                                reference,
                                _rule_corpus(entry, general, supplement))
    item["static_errors"] = errors
    item["warnings"] = warnings
    item["diff"] = static_diff(reference, candidate)
    item["contract"] = contract_impact(reference, candidate)
    return item


def _default_call(prompt, model, timeout=300):
    import model_api
    return model_api.call(prompt, model=model, timeout=timeout)


def loads_fixture(path):
    """facts fixture：每行 {audit_unit_id, rule_id, rule_version, metadata, facts}。"""
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        rows.append({"audit_unit_id": row.get("audit_unit_id"),
                     "task": {"audit_unit_id": row.get("audit_unit_id"),
                              "rule_id": row["rule_id"],
                              "rule_version": row.get("rule_version", "3.0"),
                              "metadata": row.get("metadata") or {},
                              "materials": row.get("materials") or []},
                     "facts": row["facts"]})
    return rows


def gate_decisions(item, fixture_rows=None, decide=None, allow_contract_change=False):
    """三道闸门后的结论。返回 (applied, reason)。"""
    if item.get("static_errors"):
        return False, "结构闸未过： " + item["static_errors"][0]
    contract = item.get("contract") or {}
    if contract.get("observe_contract_changed") and not allow_contract_change:
        return False, "识图契约变化（facts 字段表不同），apply 会撞死观察缓存"
    behaviour = item.get("behaviour") or {}
    if fixture_rows is not None and decide is not None:
        diffs = replay(dict(item.get("reference_params") or {}), item["candidate"],
                       [r for r in fixture_rows
                        if (r["task"]["rule_id"], r["task"]["rule_version"])
                        == (item["rule_id"], item["rule_version"])], decide)
        item["behaviour"] = {"status": "verified", "passed": not diffs, "diffs": diffs[:20]}
        if diffs:
            return False, f"行为闸未过：{len(diffs)} 条与手写版结论不同"
        return True, "结构闸/阈值闸/行为闸全过"
    if behaviour.get("status") == "verified" and not behaviour.get("passed"):
        return False, "行为闸未过"
    return True, "结构闸/阈值闸通过；行为未验（无 facts fixture），仅按契约一致放行"
