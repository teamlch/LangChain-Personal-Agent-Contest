"""사장님·거래처가 읽는 글: 수량+단위 표기와 받침에 맞는 조사.

    amount(160, "30구 판")      → "160판(30구)"
    amount(81.94, "30구 판")    → "81.9판(30구)"
    with_unit("11", "1kg 박스") → "11박스(1kg)"
    josa("11판(30구)", "로")    → "11판(30구)으로"

도구 메시지(features/*/tools.py), 알림, 결과물(거래처에 보낼 문장)이 같은 규칙을 쓴다.
웹 화면(web/src/components/tiles.tsx)의 withUnit 도 같은 규칙이다.
"""

from __future__ import annotations

import re

_PACK_UNIT = re.compile(r"(\d[\d.,]*\s*[^\d\s]*)\s+(\S+)")  # '30구 판', '1kg 박스', '1L 팩'
_SINGLE_UNIT = re.compile(r"1\s*([^\d\s()×*]+)")  # '1개', '1kg' (1개짜리 포장 = 그 단위 그대로)
_COUNTER_NOTE = re.compile(r"([^()]+)\((.+)\)")  # '박스(8통)' → 세는 말 '박스' + 설명 '8통'
_MEASURE_UNITS = {"g", "kg", "mg", "ml", "mL", "l", "L", "", "ea"}  # 소수 둘째 자리까지 두는 단위


def pack_parts(unit: str | None) -> tuple[str, str] | None:
    """포장 단위를 (세는 말, 규격) 으로 나눈다.

    '30구 판' → ('판', '30구'), '4kg 박스(8통)' → ('박스', '4kg·8통'), '1개' → ('개', ''),
    세는 말이 없는 '3kg'·'30캔'·'500ml×20' → ('개', '3kg') …
    숫자로 시작하지 않는 기본 단위(g, ml, 마리 …)는 None.
    """
    unit = (unit or "").strip()
    if not unit[:1].isdigit():
        return None
    if m := _PACK_UNIT.fullmatch(unit):
        spec, counter = m.group(1), m.group(2)
        if n := _COUNTER_NOTE.fullmatch(counter):
            counter, spec = n.group(1), f"{spec}·{n.group(2)}"
        return counter, spec
    if m := _SINGLE_UNIT.fullmatch(unit):
        return m.group(1), ""
    return "개", unit


def with_unit(num: str, unit: str | None) -> str:
    """숫자 글자와 단위를 사람이 읽는 순서로: '160'+'30구 판' → '160판(30구)', '500'+'g' → '500g'."""
    unit = (unit or "").strip()
    parts = pack_parts(unit)
    if parts is None:
        return f"{num}{unit}"
    counter, spec = parts
    return f"{num}{counter}" + (f"({spec})" if spec else "")


def amount(qty: float, unit: str | None) -> str:
    """수량+단위. 포장 단위(판·박스·팩)·세는 단위(개·마리)는 소수 한 자리까지, 무게·부피(g·kg·ml·L)는
    둘째 자리까지, 천 단위 쉼표. 줄이면 0 이 되는 작은 양은 유효숫자 하나를 남긴다 (0.004포대)."""
    counted = pack_parts(unit) is not None or (unit or "").strip() not in _MEASURE_UNITS
    digits = 1 if counted else 2
    r = round(qty, digits)
    if r == 0 and qty:  # 지수 표기(1e-05) 없이
        return with_unit(f"{float(f'{qty:.1g}'):.12f}".rstrip("0"), unit)
    text = f"{int(r):,}" if r == int(r) else f"{r:,.{digits}f}".rstrip("0")
    return with_unit(text, unit)


# 숫자를 읽을 때 마지막 소리의 받침: 0 영, 1 일, 3 삼, 6 육, 7 칠, 8 팔 (2 이, 4 사, 5 오, 9 구 는 없음)
_DIGIT_FINAL = {"0": "ㅇ", "1": "ㄹ", "3": "ㅁ", "6": "ㄱ", "7": "ㄹ", "8": "ㄹ"}
_TENS_FINAL = {1: "ㅂ", 2: "ㄱ", 3: "ㄴ"}  # 끝이 0 한 개 십, 두 개 백, 세 개 천
_MYRIAD_FINAL = {1: "ㄴ", 2: "ㄱ", 3: ""}  # 끝 0 이 4개 이상이면 만, 8개 이상 억, 12개 이상 조
# 단위 기호를 읽는 소리: 그램(kg·mg 포함) / 리터·미터(cm·km)·퍼센트는 받침 없음
_LATIN_FINAL = {"g": "ㅁ", "G": "ㅁ", "l": "", "L": "", "m": "", "M": "", "%": ""}
_JONG = "_ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
_JOSA = {  # 받침 있을 때 / 없을 때
    "은": ("은", "는"),
    "는": ("은", "는"),
    "이": ("이", "가"),
    "가": ("이", "가"),
    "을": ("을", "를"),
    "를": ("을", "를"),
    "과": ("과", "와"),
    "와": ("과", "와"),
    "이라": ("이라", "라"),
    "라": ("이라", "라"),
    "으로": ("으로", "로"),
    "로": ("으로", "로"),
}


def final_sound(text: str) -> str | None:
    """마지막 소리의 받침 ('' = 받침 없음, None = 읽는 법을 모름). 끝의 괄호 설명·따옴표는 건너뛴다."""
    t, prev = str(text), None
    while t != prev:  # "'닭(10호)'" → 닭: 따옴표와 끝 괄호를 번갈아 벗긴다
        prev, t = t, re.sub(r"\([^()]*\)$", "", t.strip().strip("'\""))
    if not t:
        return None
    c = t[-1]
    if "가" <= c <= "힣":
        return _JONG[(ord(c) - 0xAC00) % 28].replace("_", "")
    if c.isdigit():
        number = re.search(r"[\d,.]*$", t).group().replace(",", "")
        whole, _, frac = number.partition(".")
        zeros = len(whole) - len(whole.rstrip("0"))
        if frac or zeros == 0 or not whole.strip("0"):
            return _DIGIT_FINAL.get(c, "")
        if zeros < 4:
            return _TENS_FINAL[zeros]
        return _MYRIAD_FINAL.get(min(zeros // 4, 3), "")
    return _LATIN_FINAL.get(c)


def josa(text: str, particle: str) -> str:
    """받침에 맞춰 조사를 붙인다: josa('11판(30구)', '로') → '11판(30구)으로'.
    읽는 법을 모르면 둘 다 적는다: josa("'nan'", '을') → "'nan'을(를)"."""
    with_final, without = _JOSA[particle]
    final = final_sound(text)
    if final is None:
        if len(with_final) == 1:
            return f"{text}{with_final}({without})"
        return f"{text}({with_final[0]}){without}"
    if particle in ("으로", "로") and final == "ㄹ":
        return f"{text}로"
    return f"{text}{with_final if final else without}"
