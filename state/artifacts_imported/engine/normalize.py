# -*- coding: utf-8 -*-
"""型号归一化与字段校验。口径来自 B001 原文 + 规则总则。"""
import re
import unicodedata


def norm_model(s):
    """型号归一化：NFKC + 去首尾空白。不合并 O/0、I/1（总则明令禁止）。"""
    if s is None:
        return None
    return unicodedata.normalize("NFKC", str(s)).strip()


def model_key(value):
    text = norm_model(value)
    return "".join(c.lower() if "LATIN" in unicodedata.name(c, "") else c for c in text if c not in " -")


def model_equal(a, b):
    return a is not None and b is not None and model_key(a) == model_key(b)


def material_id_ok(s, pattern=r"^QLAB-[0-9]{6}$"):
    """QLAB- 前缀必须大写，后接恰好 6 位十进制数字。"""
    return bool(s) and re.fullmatch(pattern, norm_model(s)) is not None


def parse_date(s):
    """真实日历日期；非法返回 None。"""
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(s).strip())
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        import datetime
        return datetime.date(y, mo, d)
    except ValueError:
        return None


def date_in_window(valid_from, valid_to, review_date, inclusive=True):
    a, b, r = parse_date(valid_from), parse_date(valid_to), parse_date(review_date)
    if not a or not b or not r:
        return None  # 非法/缺失 -> 未知，由上层按 ambiguous 处理
    if a > b:
        return None
    if inclusive:
        return a <= r <= b
    return a < r < b
