"""사장님·거래처가 읽는 수량·단위·조사 표기 (#8)."""

import csv
from pathlib import Path

import pytest

from restaurant_agent.core.wording import amount, josa, with_unit

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("qty", "unit", "text"),
    [
        (160, "30구 판", "160판(30구)"),
        (81.94, "30구 판", "81.9판(30구)"),
        (87.98, "30구 판", "88판(30구)"),
        (3, "1kg 박스", "3박스(1kg)"),
        (2, "4kg 박스(8통)", "2박스(4kg·8통)"),
        (40, "1개", "40개"),
        (2, "1kg", "2kg"),
        (2, "1box", "2box"),
        (2, "3kg", "2개(3kg)"),  # 세는 말 없는 포장: 숫자끼리 붙지 않게
        (2, "1.5kg", "2개(1.5kg)"),
        (2, "500ml×20", "2개(500ml×20)"),
        (0.004, "10kg 포대", "0.004포대(10kg)"),  # 반올림으로 0 이 되지 않게
        (0.00001, "1kg 팩", "0.00001팩(1kg)"),  # 지수 표기 없이
        (0, "30구 판", "0판(30구)"),
        (-1, "마리", "-1마리"),
        (136.28, "마리", "136.3마리"),  # 세는 단위도 소수 한 자리
        (1500.25, "g", "1,500.25g"),  # 무게·부피는 둘째 자리까지
        (2.5, "", "2.5"),
        (10**12, "마리", "1,000,000,000,000마리"),
    ],
)
def test_amount(qty, unit, text):
    assert amount(qty, unit) == text


def test_with_unit_keeps_number_text():
    assert with_unit("1조", "마리") == "1조마리"
    assert with_unit("11", "30구 판") == "11판(30구)"
    assert with_unit("3", None) == "3"


def test_every_unit_in_data_reads_cleanly():
    """저장소 데이터의 모든 단위: 숫자 뒤에 숫자가 바로 붙거나 괄호가 겹치지 않는다."""
    units = set()
    for p in ROOT.glob("data/**/items.csv"):
        with p.open(encoding="utf-8-sig") as f:
            units |= {r["unit"] for r in csv.DictReader(f) if r.get("unit")}
    assert units
    for u in units:
        text = amount(2, u)
        assert text.startswith("2") and not text[1:2].isdigit(), (u, text)
        assert ")(" not in text and "((" not in text, (u, text)
        assert " " not in text, (u, text)


@pytest.mark.parametrize(
    ("word", "particle", "text"),
    [
        ("11판(30구)", "로", "11판(30구)으로"),
        ("3박스(1kg)", "로", "3박스(1kg)로"),
        ("70마리", "으로", "70마리로"),
        ("1L", "으로", "1L로"),
        ("5m", "으로", "5m로"),  # 미터
        ("2KG", "이", "2KG이"),
        ("88판(30구)", "가", "88판(30구)이"),
        ("2kg", "이", "2kg이"),
        ("11판(30구)", "라", "11판(30구)이라"),
        ("70마리", "이라", "70마리라"),
        ("공급량 10", "는", "공급량 10은"),  # 십
        ("100", "가", "100이"),  # 백
        ("1,000", "가", "1,000이"),  # 천
        ("10000", "가", "10000이"),  # 만
        ("100000000", "가", "100000000이"),  # 억
        ("1000000000000", "가", "1000000000000가"),  # 조
        ("2", "을", "2를"),
        ("1.5", "을", "1.5를"),
        ("PO-20261213-01", "로", "PO-20261213-01로"),  # 일 (ㄹ 받침 + 로)
        ("'닭(10호)'", "을", "'닭(10호)'을"),
        ("치킨무", "이", "치킨무가"),
        ("이천계란농장", "은", "이천계란농장은"),
        ("100%", "에서", None),
        ("'nan'", "을", "'nan'을(를)"),  # 읽는 법을 모르면 둘 다
        ("'abc'", "으로", "'abc'(으)로"),
        ("", "이", "이(가)"),
    ],
)
def test_josa(word, particle, text):
    if text is None:
        with pytest.raises(KeyError):
            josa(word, particle)
        return
    assert josa(word, particle) == text
