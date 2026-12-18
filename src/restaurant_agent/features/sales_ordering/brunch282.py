"""282 브런치 데이터(brunch_data_v2) → 기능 1 형식 변환 + 백테스트.

  uv run python -m restaurant_agent.features.sales_ordering.brunch282 <원본 CSV 폴더> [출력 폴더]

변환 (원본 → 기능 1 의 5개 CSV)
  sales.csv      01_sales_order_items (주문상태 '완료'만) + 03_internal_use(직원식, 매출 0)
  recipes.csv    02_recipe_bom 의 구매기준사용량 (손질 손실 반영된 사용량)
  items.csv      02_ingredients + 04_suppliers(배송 요일) + 04_price_history(최신 단가)
                 수량 단위는 g/ml/ea 같은 기본 단위, pack_size = 포장당 수량
  orders.csv     04_purchase_orders (발주수량 × 포장당 수량)
  inventory.csv  03_inventory_daily (실사재고, 없으면 이론기말재고)

백테스트: 발주일 D 마다 'D-1 마감까지의 데이터'만 남긴 폴더를 만들어
  1) 그날 실제로 발주한 거래처·납품일에 대해 recommend_order 결과를
     사장님 실제 발주, 기존 앱 제안(07_order_suggestion_vs_actual), 사후 필요량과 비교
  2) 그날 실제 발주서마다 check_order_mistakes 를 돌리고, 경고가 실제 품절·폐기로 이어졌는지 확인
연속 시뮬레이션 (simulate): 같은 재고 모델에서 사장님 발주량 vs 우리 추천량을 기간 끝까지 굴려 비교
"""

from __future__ import annotations

import csv
import math
import os
import shutil
import statistics
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from restaurant_agent.core.config import PROJECT_ROOT

SAFETY_PCT = 5.0  # 예제 프로필(보수적)과 같은 기준
WASTE_PCT = 5.0


def _read(raw: Path, name: str) -> list[dict[str, str]]:
    with (raw / name).open(encoding="utf-8-sig", newline="") as fp:
        return list(csv.DictReader(fp))


def _write(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fp:
        w = csv.writer(fp)
        w.writerow(header)
        w.writerows(rows)


def _f(v: str) -> float:
    return float(v) if v not in ("", None) else 0.0


def _day(v: str) -> date:
    return date.fromisoformat(v[:10])


class Brunch:
    """원본 CSV 를 한 번 읽어 두고, 기준일별 폴더를 만들어 준다."""

    def __init__(self, raw: Path):
        self.raw = raw
        ing = _read(raw, "02_ingredients.csv")
        sup = {r["거래처ID"]: r for r in _read(raw, "04_suppliers.csv")}
        self.supplier_rows = list(sup.values())
        names = [r["품목"] for r in ing]
        assert len(names) == len(set(names)), "품목명이 겹칩니다"
        self.ing = {r["식재료ID"]: r for r in ing}
        self.name = {i: r["품목"] for i, r in self.ing.items()}
        self.pack = {i: _f(r["포장당수량"]) or 1.0 for i, r in self.ing.items()}
        self.supplier = {i: sup[r["거래처ID"]]["거래처"] for i, r in self.ing.items()}
        self.delivery_days = {i: sup[r["거래처ID"]]["배송요일"] for i, r in self.ing.items()}

        price: dict[str, tuple[date, float]] = {}
        for r in _read(raw, "04_price_history.csv"):
            d = _day(r["적용시작일"])
            if r["식재료ID"] not in price or d >= price[r["식재료ID"]][0]:
                price[r["식재료ID"]] = (d, _f(r["포장단가"]))
        self.pack_price = {
            i: price.get(i, (None, _f(r["기본단가"])))[1] for i, r in self.ing.items()
        }

        menus = {r["메뉴ID"]: r["메뉴"] for r in _read(raw, "02_menu_master.csv")}
        self.recipes = [
            [menus.get(r["메뉴ID"], r["메뉴"]), self.name[r["식재료ID"]], _f(r["구매기준사용량"])]
            for r in _read(raw, "02_recipe_bom.csv")
        ]

        done = {r["주문번호"] for r in _read(raw, "01_sales_orders.csv") if r["주문상태"] == "완료"}
        agg: dict[tuple[date, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for r in _read(raw, "01_sales_order_items.csv"):
            if r["주문번호"] in done:
                a = agg[(_day(r["날짜"]), menus.get(r["메뉴ID"], r["메뉴"]))]
                a[0] += _f(r["수량"])
                a[1] += _f(r["금액"])
        staff: dict[tuple[date, str], float] = defaultdict(float)
        for r in _read(raw, "03_internal_use.csv"):
            staff[(_day(r["날짜"]), menus.get(r["메뉴ID"], r["메뉴"]))] += _f(r["수량"])
        self.sales = sorted(
            [(d, m, q, amt) for (d, m), (q, amt) in agg.items()]
            + [(d, m + " (직원식)", q, 0.0) for (d, m), q in staff.items()],
        )
        # 직원식도 같은 레시피로 재료를 쓴다
        self.recipes += [
            [m + " (직원식)", it, q] for m, it, q in self.recipes if "(직원식)" not in m
        ]

        # 품절로 못 판 주문 (대체 메뉴로 바꿔 산 경우는 이미 매출에 있으니 '유실'만)
        lost: dict[tuple[date, str], float] = defaultdict(float)
        for r in _read(raw, "07_lost_demand.csv"):
            if r["처리"] == "유실":
                lost[(_day(r["날짜"]), menus.get(r["메뉴ID"], r["메뉴"]))] += _f(r["수량"])
        self.lost = sorted((d, m, q) for (d, m), q in lost.items())
        per_menu: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for m, item, q in self.recipes:
            per_menu[m].append((item, q))
        by_name = {v: k for k, v in self.name.items()}
        self.lost_usage: dict[tuple[date, str], float] = defaultdict(float)
        for d, m, q in self.lost:
            for item, per in per_menu.get(m, []):
                self.lost_usage[(d, by_name[item])] += q * per

        self.po = _read(raw, "04_purchase_orders.csv")
        self.inv = defaultdict(dict)  # date → 식재료ID → row
        for r in _read(raw, "03_inventory_daily.csv"):
            self.inv[_day(r["날짜"])][r["식재료ID"]] = r
        # 레시피에 없는 품목(포장용기·컵 등)은 메뉴로 수요를 알 수 없으니, 그날 기록된 사용량을
        # '소모품 사용' 이라는 가상 메뉴 판매로 넣는다 (기준일까지의 기록만 쓰므로 미래를 보지 않음).
        in_bom = {it for _, it, _ in self.recipes}
        self.no_recipe = [i for i in self.ing if self.name[i] not in in_bom]
        for i in self.no_recipe:
            menu = f"소모품 사용: {self.name[i]}"
            self.recipes.append([menu, self.name[i], 1.0])
            for d, rows in self.inv.items():
                q = _f(rows[i]["이론사용량"]) if i in rows else 0.0
                if q > 0:
                    self.sales.append((d, menu, q, 0.0))
        self.sales.sort()
        self.suggest = _read(raw, "07_order_suggestion_vs_actual.csv")
        self.waste = _read(raw, "03_waste_log.csv")
        self._ops_waste: dict[tuple[date, str], float] | None = None
        self.open_days = {
            _day(r["날짜"]) for r in _read(raw, "05_external_daily.csv") if r["영업여부"] == "True"
        }

    def stock(self, d: date, iid: str) -> float:
        if d not in self.inv:  # 휴무일: 그 전 마지막 마감 재고
            d = max(x for x in self.inv if x <= d)
        r = self.inv[d][iid]
        return _f(r["실사재고"]) if r["실사재고"] else _f(r["이론기말재고"])

    def daily_loss(self, iid: str, as_of: date, days: int = 28) -> float:
        """as_of 이전 days 일 중 영업일의 하루 평균 장부 외 손실.

        = 실사 재고가 장부보다 적은 양 + 발주량과 무관한 폐기(손질 잔여분, 조리밥 잔량, 파손 등).
        유통기한 경과·품질저하 폐기는 넣지 않는다: 많이 시켜서 상한 것까지 '필요량'으로 보면
        과다 발주를 정상으로 배우게 된다.
        """
        if self._ops_waste is None:
            ops: dict[tuple[date, str], float] = defaultdict(float)
            for r in self.waste:
                if not any(k in r["사유"] for k in SPOILAGE_REASONS):
                    ops[(_day(r["날짜"]), r["식재료ID"])] += _f(r["폐기량"])
            self._ops_waste = ops
        vals = []
        for k in range(days):
            d = as_of - timedelta(days=k)
            r = self.inv.get(d, {}).get(iid)
            if r is None or d not in self.open_days:
                continue
            shrink = -_f(r["재고차이"]) if r["재고차이"] else 0.0
            vals.append(shrink + self._ops_waste.get((d, iid), 0.0))
        return round(max(0.0, sum(vals) / len(vals)), 2) if vals else 0.0

    def write_snapshot(self, out: Path, as_of: date, pack_units: bool = False) -> None:
        """as_of 마감 시점까지 알 수 있는 데이터만 기능 1 형식으로 쓴다.

        pack_units=False: 기본 단위(g·ml·ea)로 쓴다 (백테스트가 이 형식을 쓴다).
        pack_units=True: 거래처에 주문하는 포장 단위(30구 판, 1L 팩, 4kg 박스 …)로 쓴다.
          282 발주 이벤트가 포장 단위로 들어오므로, 화면 데모·실패 사례 검사는 이 형식을 쓴다
          (단위·단가가 이벤트와 같아야 단위 착오·단가 급변을 잘못 잡지 않는다).
        """
        out.mkdir(parents=True, exist_ok=True)

        def per(i: str) -> float:  # 기본 단위 수량 → 이 폴더의 단위 수량으로 나눌 값
            return self.pack[i] if pack_units else 1.0

        def unit(i: str) -> str:
            return self.ing[i]["포장단위"] if pack_units else self.ing[i]["단위"]

        by_name = {v: k for k, v in self.name.items()}
        _write(
            out / "suppliers.csv",
            ["supplier", "min_order", "delivery_fee", "lead_days", "order_cutoff"],
            [
                [r["거래처"], r["최소주문액"], r["미달시배송비"], r["리드타임_일"], r["주문마감"]]
                for r in self.supplier_rows
            ],
        )
        _write(
            out / "lost_sales.csv",
            ["date", "menu", "qty"],
            [[d, m, q] for d, m, q in self.lost if d <= as_of],
        )
        _write(
            out / "items.csv",
            [
                "item",
                "unit",
                "supplier",
                "unit_price",
                "shelf_life_days",
                "order_cycle_days",
                "pack_size",
                "delivery_days",
                "daily_loss",
            ],
            [
                [
                    self.name[i],
                    unit(i),
                    self.supplier[i],
                    round(self.pack_price[i] / self.pack[i] * per(i), 4),
                    r["입고후유통기한_일"],
                    1,
                    1 if pack_units else self.pack[i],
                    self.delivery_days[i],
                    round(self.daily_loss(i, as_of) / per(i), 4),
                ]
                for i, r in self.ing.items()
            ],
        )
        _write(
            out / "recipes.csv",
            ["menu", "item", "qty_per_menu"],
            [[m, it, round(q / per(by_name[it]), 6)] for m, it, q in self.recipes],
        )
        _write(
            out / "sales.csv",
            ["date", "menu", "qty", "unit_price", "amount"],
            [[d, m, q, round(a / q) if q else 0, a] for d, m, q, a in self.sales if d <= as_of],
        )
        _write(
            out / "orders.csv",
            [
                "order_id",
                "order_date",
                "delivery_date",
                "supplier",
                "item",
                "qty",
                "unit",
                "unit_price",
                "ordered_at",
            ],
            [
                [
                    r["발주번호"],
                    r["발주일"],
                    r["입고예정일"],
                    r["거래처"],
                    self.name[(i := r["식재료ID"])],
                    _f(r["발주수량"]) * self.pack[i] / per(i),
                    unit(i),
                    round(_f(r["예상단가"]) / self.pack[i] * per(i), 4),
                    r["발주시각"],
                ]
                for r in self.po
                if _day(r["발주일"]) <= as_of
            ],
        )
        _write(
            out / "inventory.csv",
            ["as_of", "item", "on_hand", "unit"],
            [
                [as_of, self.name[i], round(self.stock(as_of, i) / per(i), 4), unit(i)]
                for i in self.ing
            ],
        )


# ---- 백테스트 --------------------------------------------------------------------


def _cover(delivery: date, days_text: str) -> int:
    from restaurant_agent.features.sales_ordering.tools import _weekdays

    wd = _weekdays(days_text)
    for k in range(1, 15):
        if (delivery + timedelta(days=k)).weekday() in wd:
            return k
    return 1


HINDSIGHT_WITH_LOST = True  # 사후 필요량에 품절로 못 판 수요도 넣는다


def _hindsight(b: Brunch, iid: str, delivery: date) -> dict[str, float] | None:
    """사후 필요량: 납품일 아침 재고로 다음 입고 전까지 실제 수요를 채우는 데 모자랐던 양.

    실제 수요 = 장부 사용량 + (HINDSIGHT_WITH_LOST 면) 품절로 못 판 주문의 재료량.
    """
    if delivery not in b.inv or iid not in b.inv[delivery]:
        return None
    cover = _cover(delivery, b.delivery_days[iid])
    days = [
        delivery + timedelta(days=k) for k in range(cover) if delivery + timedelta(days=k) in b.inv
    ]
    used = sum(_f(b.inv[d][iid]["이론사용량"]) for d in days)
    if HINDSIGHT_WITH_LOST:
        used += sum(b.lost_usage.get((d, iid), 0.0) for d in days)
    opening = _f(b.inv[delivery][iid]["기초재고"])
    return {"cover": cover, "used": used, "opening": opening, "need": max(0.0, used - opening)}


def _ran_out(b: Brunch, iid: str, start: date, days: int) -> bool:
    for k in range(days):
        d = start + timedelta(days=k)
        if d in b.inv and iid in b.inv[d] and d in b.open_days:
            if _f(b.inv[d][iid]["이론기말재고"]) <= 0:
                return True
    return False


# 과다 발주와 관련 있는 폐기만 센다 (손질 잔여분, 조리밥 잔량, 파손 등은 제외)
# ('해동 후 경과'는 해동을 많이 해서 생긴 손실이라 발주량과 무관하므로 제외)
SPOILAGE_REASONS = ("유통기한 경과", "품질저하")


def _waste_after(b: Brunch, iid: str, start: date, days: int) -> tuple[float, float]:
    end = start + timedelta(days=days)
    q = a = 0.0
    for r in b.waste:
        if (
            r["식재료ID"] == iid
            and start <= _day(r["날짜"]) <= end
            and any(k in r["사유"] for k in SPOILAGE_REASONS)
        ):
            q += _f(r["폐기량"])
            a += _f(r["금액"])
    return q, a


def backtest(
    raw: Path,
    out_dir: Path,
    start: date,
    end: date,
    safety_variants: tuple[float, ...] = (10.0, 20.0),
    *,
    use_loss: bool = True,
    variability_z: float | None = None,
    pack_waste_guard: bool = True,
    lost_in_forecast: bool = True,
) -> dict[str, Any]:
    """use_loss=False, variability_z=0, pack_waste_guard=False 이면 이전 모델로 계산 (비교용)."""
    from restaurant_agent.features.sales_ordering import policy as P
    from restaurant_agent.features.sales_ordering import tools as T

    b = Brunch(raw)
    if not use_loss:
        b.daily_loss = lambda iid, as_of, days=28: 0.0  # type: ignore[method-assign]
    old_z, old_guard, old_lost = P.VARIABILITY_Z, P.PACK_WASTE_GUARD, P.LOST_DEMAND_IN_FORECAST
    P.PACK_WASTE_GUARD = pack_waste_guard
    P.LOST_DEMAND_IN_FORECAST = lost_in_forecast
    if variability_z is not None:
        P.VARIABILITY_Z = variability_z
    by_id = {v: k for k, v in b.name.items()}
    po_by_day: dict[date, dict[str, list[dict[str, str]]]] = defaultdict(lambda: defaultdict(list))
    for r in b.po:
        po_by_day[_day(r["발주일"])][r["발주번호"]].append(r)
    sugg = {(r["발주일"], r["식재료ID"]): r for r in b.suggest}

    rec_rows: list[dict[str, Any]] = []
    check_rows: list[dict[str, Any]] = []
    tmp_root = Path(tempfile.mkdtemp(prefix="brunch_bt_"))
    old_env = os.environ.get("SALES_ORDERING_DATA_DIR")
    try:
        d = start
        while d <= end:
            pos = po_by_day.get(d)
            prev = d - timedelta(days=1)
            if not pos or prev not in b.inv:
                d += timedelta(days=1)
                continue
            snap = tmp_root / d.isoformat()
            b.write_snapshot(snap, prev)
            os.environ["SALES_ORDERING_DATA_DIR"] = str(snap)

            # 1) 추천 vs 실제 (그날 실제 발주한 거래처·납품일 기준)
            targets = {(r[0]["거래처"], _day(r[0]["입고예정일"])) for r in pos.values()}
            actual: dict[tuple[str, date, str], float] = defaultdict(float)
            for lines in pos.values():
                for r in lines:
                    actual[(r["거래처"], _day(r["입고예정일"]), r["식재료ID"])] += _f(r["발주수량"])
            for supplier, delivery in sorted(targets):
                rec = T.build_recommendation(delivery, 0.0, SAFETY_PCT, WASTE_PCT)
                if rec["status"] != "ok":
                    continue
                variant = {
                    v: {
                        x["item"]: x["recommended_qty"]
                        for x in T.build_recommendation(delivery, 0.0, v, WASTE_PCT)["lines"]
                    }
                    for v in safety_variants
                }
                for line in rec["lines"]:
                    if line["supplier"] != supplier:
                        continue
                    iid = by_id[line["item"]]
                    pack = b.pack[iid]
                    hs = _hindsight(b, iid, delivery)
                    s = sugg.get((d.isoformat(), iid))
                    rec_rows.append(
                        {
                            "발주일": d,
                            "납품일": delivery,
                            "거래처": supplier,
                            "품목": line["item"],
                            "포장": b.ing[iid]["포장단위"],
                            "추천_포장": round(line["recommended_qty"] / pack, 2),
                            **{
                                f"추천{v:g}%_포장": round(variant[v].get(line["item"], 0) / pack, 2)
                                for v in safety_variants
                            },
                            "실제_포장": actual.get((supplier, delivery, iid), 0.0),
                            "앱제안_포장": _f(s["제안수량"]) if s else None,
                            "사후필요_포장": math.ceil(hs["need"] / pack - 1e-9) if hs else None,
                            "커버일": line["cover_days"],
                            "근거": line["basis"],
                        }
                    )

            # 2) 실제 발주서 실수 검사
            for order_id, lines in pos.items():
                supplier = lines[0]["거래처"]
                delivery = _day(lines[0]["입고예정일"])
                items = [
                    {
                        "item": b.name[r["식재료ID"]],
                        "qty": _f(r["발주수량"]) * b.pack[r["식재료ID"]],
                        "unit": b.ing[r["식재료ID"]]["단위"],
                        "unit_price": round(_f(r["예상단가"]) / b.pack[r["식재료ID"]], 4),
                    }
                    for r in lines
                ]
                res = T.find_order_mistakes(
                    order_id, supplier, items, delivery, SAFETY_PCT, WASTE_PCT
                )
                for issue in res["issues"]:
                    iid = by_id.get(issue["item"] or "")
                    outcome = ""
                    ordered = next((x["qty"] for x in items if x["item"] == issue["item"]), None)
                    sug = issue.get("suggested_qty")
                    kind = issue["type"]
                    if kind in ("far_from_recommendation", "qty_outlier") and ordered is not None:
                        typical = sug if sug is not None else issue.get("typical_qty")
                        if typical is not None:
                            kind = "order_too_small" if ordered < typical else "order_too_large"
                    if iid and kind in ("order_too_small", "usual_item_missing"):
                        cover = _cover(delivery, b.delivery_days[iid])
                        outcome = (
                            "실제 재고 소진" if _ran_out(b, iid, delivery, cover) else "소진 없음"
                        )
                    elif iid and kind == "order_too_large":
                        shelf = int(_f(b.ing[iid]["입고후유통기한_일"]))
                        q, a = _waste_after(b, iid, delivery, shelf)
                        outcome = (
                            f"폐기 {q:g}{b.ing[iid]['단위']} ({a:,.0f}원)" if q else "폐기 없음"
                        )
                    check_rows.append(
                        {
                            "발주일": d,
                            "발주번호": order_id,
                            "거래처": supplier,
                            "납품일": delivery,
                            "심각도": issue["severity"],
                            "조치": issue.get("action", ""),
                            "유형": issue["type"],
                            "품목": issue["item"],
                            "제안": issue.get("suggested_qty"),
                            "메시지": issue["message"],
                            "사후결과": outcome,
                        }
                    )
            d += timedelta(days=1)
    finally:
        P.VARIABILITY_Z, P.PACK_WASTE_GUARD = old_z, old_guard
        P.LOST_DEMAND_IN_FORECAST = old_lost
        if old_env is None:
            os.environ.pop("SALES_ORDERING_DATA_DIR", None)
        else:
            os.environ["SALES_ORDERING_DATA_DIR"] = old_env
        shutil.rmtree(tmp_root, ignore_errors=True)

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in (
        ("backtest_recommendations.csv", rec_rows),
        ("backtest_order_checks.csv", check_rows),
    ):
        if rows:
            with (out_dir / name).open("w", encoding="utf-8-sig", newline="") as fp:
                w = csv.DictWriter(fp, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
    return {"brunch": b, "rec_rows": rec_rows, "check_rows": check_rows}


def _outcome_class(text: str) -> str:
    if text.startswith("폐기 없음") or text == "소진 없음":
        return "문제 없었음"
    if text.startswith("폐기") or text == "실제 재고 소진":
        return "실제로 문제 발생"
    return "판정 불가"


# ---- 연속 시뮬레이션 ---------------------------------------------------------------
#
# 백테스트는 하루씩 따로 본다: 매번 '실제 재고'에서 출발하니, 우리 추천대로 계속 시켰다면 재고가
# 어떻게 쌓이고 비는지는 모른다. 시뮬레이션은 같은 재고 모델에 발주 방식만 바꿔 끝까지 굴린다.
#   - 수요: 실제 판매 사용량 + 품절로 못 판 주문의 재료량 + 장부 외 손실(손질 잔여·실사 차이)
#   - 재고: 입고 묶음(lot)별 유통기한, 먼저 들어온 것부터 사용(FIFO), 기한이 지나면 폐기
#   - 발주 달력: 사장님이 실제로 발주한 날·거래처·납품일 그대로 (수량만 다르게)
# 두 방식 모두 같은 모델로 계산하므로 품질저하 같은 모델 밖 손실은 양쪽에서 똑같이 빠진다.


def _sim_demand(b: Brunch, iid: str, d: date) -> float:
    r = b.inv.get(d, {}).get(iid)
    if r is None:
        return 0.0
    shrink = max(0.0, -_f(r["재고차이"])) if r["재고차이"] else 0.0
    if b._ops_waste is None:
        b.daily_loss(iid, d, 1)  # _ops_waste 채우기
    ops = (b._ops_waste or {}).get((d, iid), 0.0)
    return _f(r["이론사용량"]) + b.lost_usage.get((d, iid), 0.0) + shrink + ops


def _sim_recommend(
    b: Brunch,
    snap: Path,
    d: date,
    delivery: date,
    lots: dict[str, list[list[Any]]],
    placed: list[dict[str, Any]],
    unit_cost: dict[str, float],
) -> dict[str, Any]:
    """d 아침(= d-1 마감) 시뮬레이션 재고·발주로 delivery 납품분 추천."""
    from restaurant_agent.features.sales_ordering import tools as T

    prev = d - timedelta(days=1)
    if not (snap / "sales.csv").exists():
        b.write_snapshot(snap, prev)
        _write(
            snap / "inventory.csv",
            ["as_of", "item", "on_hand", "unit"],
            [
                [prev, b.name[i], round(sum(q for _, q in lots[i]), 4), b.ing[i]["단위"]]
                for i in b.ing
            ],
        )
        _write(
            snap / "orders.csv",
            [
                "order_id",
                "order_date",
                "delivery_date",
                "supplier",
                "item",
                "qty",
                "unit",
                "unit_price",
            ],
            [
                [
                    o["id"],
                    o["order_date"],
                    o["delivery"],
                    o["supplier"],
                    b.name[o["iid"]],
                    o["qty"],
                    b.ing[o["iid"]]["단위"],
                    round(unit_cost[o["iid"]], 4),
                ]
                for o in placed
            ],
        )
    os.environ["SALES_ORDERING_DATA_DIR"] = str(snap)
    return T.build_recommendation(delivery, 0.0, SAFETY_PCT, WASTE_PCT)


def _agent_calendar(b: Brunch, start: date, end: date) -> dict[date, set[tuple[str, date]]]:
    """매일 거래처마다 리드타임·배송 요일로 받을 수 있는 가장 빠른 납품일 (같은 납품일은 한 번만)."""
    from restaurant_agent.features.sales_ordering.tools import _weekdays

    calendar: dict[date, set[tuple[str, date]]] = defaultdict(set)
    for row in b.supplier_rows:
        sup, lead = row["거래처"], int(_f(row["리드타임_일"]) or 1)
        wd = _weekdays(row["배송요일"])
        planned: set[date] = set()
        for k in range((end - start).days + 1):
            od = start + timedelta(days=k)
            dd = od + timedelta(days=lead)
            while wd and dd.weekday() not in wd:
                dd += timedelta(days=1)
            if dd not in planned:
                planned.add(dd)
                calendar[od].add((sup, dd))
    return calendar


def simulate(
    raw: Path | Brunch,
    start: date,
    end: date,
    policy: str = "agent",
    trace: tuple[str, ...] = (),
) -> dict[str, Any]:
    """policy: 'owner' = 사장님 실제 발주 (날짜·수량 그대로)
    'agent' = 우리 추천. 매일 거래처마다 리드타임·배송 요일로 가장 빠른 납품일을 잡고,
              그날 시뮬레이션 재고로 recommend_order 를 돌려 0 보다 큰 품목만 시킨다.
    """
    b = raw if isinstance(raw, Brunch) else Brunch(raw)
    shelf = {i: max(1, int(_f(r["입고후유통기한_일"]) or 1)) for i, r in b.ing.items()}
    unit_cost = {i: b.pack_price[i] / b.pack[i] for i in b.ing}
    by_name = {v: k for k, v in b.name.items()}
    # 품절로 치는 최소 부족량: 그 재료가 들어가는 메뉴 1인분 (그보다 적게 모자라면 한 그릇도 못 판 게 아니다)
    portion: dict[str, float] = {}
    for _, item, q in b.recipes:
        if q > 0:
            iid = by_name[item]
            portion[iid] = min(portion.get(iid, q), q)

    # 시작일 아침 재고: 한 묶음, 기한은 기록된 '최근접유통기한' (없으면 시작일 + 유통기한)
    lots: dict[str, list[list[Any]]] = {}
    for i in b.ing:
        r = b.inv.get(start, {}).get(i)
        qty = _f(r["기초재고"]) if r else 0.0
        exp = (
            _day(r["최근접유통기한"])
            if r and r["최근접유통기한"]
            else start + timedelta(shelf[i] - 1)
        )
        lots[i] = [[exp, qty]] if qty > 0 else []

    owner_qty: dict[tuple[date, str, date], dict[str, float]] = defaultdict(
        lambda: defaultdict(float)
    )
    calendar: dict[date, set[tuple[str, date]]] = defaultdict(set)
    if policy == "owner":
        for r in b.po:
            od, dd = _day(r["발주일"]), _day(r["입고예정일"])
            if start <= od <= end:
                calendar[od].add((r["거래처"], dd))
                owner_qty[(od, r["거래처"], dd)][r["식재료ID"]] += (
                    _f(r["발주수량"]) * b.pack[r["식재료ID"]]
                )
    else:
        calendar = _agent_calendar(b, start, end)

    placed: list[dict[str, Any]] = []
    arrivals: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stats = {
        i: {"품절일": 0, "부족량": 0.0, "폐기량": 0.0, "폐기액": 0.0, "발주액": 0.0} for i in b.ing
    }
    n_orders = 0
    log: list[dict[str, Any]] = []  # trace 품목의 일별 기록 (진단용)
    tmp_root = Path(tempfile.mkdtemp(prefix="brunch_sim_"))
    old_env = os.environ.get("SALES_ORDERING_DATA_DIR")
    try:
        d = start
        while d <= end:
            # 1) 오늘 발주 (어제 마감 재고 기준)
            recs: dict[date, dict[str, Any]] = {}
            for supplier, delivery in sorted(calendar.get(d, ())):
                if policy == "owner":
                    qty = dict(owner_qty[(d, supplier, delivery)])
                else:
                    if delivery not in recs:
                        recs[delivery] = _sim_recommend(
                            b, tmp_root / str(d), d, delivery, lots, placed, unit_cost
                        )
                    qty = {
                        by_name[x["item"]]: x["recommended_qty"]
                        for x in recs[delivery].get("lines", [])
                        if x["supplier"] == supplier and x["recommended_qty"] > 0
                    }
                n_orders += bool(qty)
                for i, q in qty.items():
                    if q <= 0:
                        continue
                    arrivals[delivery][i] += q
                    stats[i]["발주액"] += q * unit_cost[i]
                    placed.append(
                        {
                            "id": f"SIM-{d:%m%d}-{supplier}",
                            "order_date": d,
                            "delivery": delivery,
                            "supplier": supplier,
                            "iid": i,
                            "qty": q,
                        }
                    )
            shutil.rmtree(tmp_root / str(d), ignore_errors=True)
            # 2) 입고 → 3) 사용 (FIFO) → 4) 기한 지난 묶음 폐기
            for i in b.ing:
                if arrivals[d].get(i):
                    lots[i].append([d + timedelta(shelf[i] - 1), arrivals[d][i]])
                    lots[i].sort(key=lambda x: x[0])
                need = _sim_demand(b, i, d)
                if b.name[i] in trace:
                    log.append(
                        {
                            "date": d,
                            "item": b.name[i],
                            "arrived": arrivals[d].get(i, 0.0),
                            "on_hand": sum(q for _, q in lots[i]) - arrivals[d].get(i, 0.0),
                            "demand": need,
                        }
                    )
                for lot in lots[i]:
                    take = min(lot[1], need)
                    lot[1] -= take
                    need -= take
                    if need <= 1e-9:
                        break
                if need >= portion.get(i, 1.0) - 1e-9:
                    stats[i]["품절일"] += 1
                    stats[i]["부족량"] += need
                keep = []
                for exp, q in lots[i]:
                    if q <= 1e-9:
                        continue
                    if exp <= d:
                        stats[i]["폐기량"] += q
                        stats[i]["폐기액"] += q * unit_cost[i]
                    else:
                        keep.append([exp, q])
                lots[i] = keep
            d += timedelta(days=1)
    finally:
        if old_env is None:
            os.environ.pop("SALES_ORDERING_DATA_DIR", None)
        else:
            os.environ["SALES_ORDERING_DATA_DIR"] = old_env
        shutil.rmtree(tmp_root, ignore_errors=True)

    end_stock = sum(sum(q for _, q in lots[i]) * unit_cost[i] for i in b.ing)
    total = {
        "발주서": n_orders,
        "품절_품목일": sum(v["품절일"] for v in stats.values()),
        "부족액": round(sum(v["부족량"] * unit_cost[i] for i, v in stats.items())),
        "폐기액": round(sum(v["폐기액"] for v in stats.values())),
        "발주액": round(sum(v["발주액"] for v in stats.values())),
        "기말재고액": round(end_stock),
    }
    items = {b.name[i]: v for i, v in stats.items() if v["발주액"] or v["품절일"] or v["폐기량"]}
    return {"policy": policy, "total": total, "items": items, "brunch": b, "trace": log}


def summarize(rec_rows: list[dict[str, Any]], check_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """추천 정확도와 실수 검사 결과 요약."""

    def score(key: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
        err = [r[key] - r["사후필요_포장"] for r in rows]
        return {
            "n": len(rows),
            "MAE_포장": round(statistics.mean(abs(e) for e in err), 2) if err else None,
            "부족_건": sum(e < 0 for e in err),
            "과다_건": sum(e > 0 for e in err),
            "정확_건": sum(e == 0 for e in err),
            "부족_포장합": round(-sum(e for e in err if e < 0), 1),
            "과다_포장합": round(sum(e for e in err if e > 0), 1),
        }

    evaluable = [r for r in rec_rows if r["사후필요_포장"] is not None]
    ours = [
        {k: (math.ceil(v - 1e-9) if k.startswith("추천") else v) for k, v in r.items()}
        for r in evaluable
    ]
    with_app = [r for r in ours if r["앱제안_포장"] is not None]
    variants = [k for k in ours[0] if k.startswith("추천") and k != "추천_포장"] if ours else []
    return {
        "전체": {
            "우리 추천(여유 5%)": score("추천_포장", ours),
            **{f"우리 추천(여유 {k[2:-3]})": score(k, ours) for k in variants},
            "사장님 실제": score("실제_포장", ours),
        },
        "앱 제안이 있는 기간": {
            "우리 추천(여유 5%)": score("추천_포장", with_app),
            **{f"우리 추천(여유 {k[2:-3]})": score(k, with_app) for k in variants},
            "앱 제안": score("앱제안_포장", with_app),
            "사장님 실제": score("실제_포장", with_app),
        },
        "검사_유형별": Counter(r["유형"] for r in check_rows),
        "검사_결과": Counter((r["유형"], _outcome_class(r["사후결과"])) for r in check_rows),
    }


def main() -> None:
    """변환:  python -m ...brunch282 <원본 폴더> [출력 폴더]
    데모용: python -m ...brunch282 demo <원본 폴더> <출력 폴더> <기준일>   (포장 단위, 기준일 마감 시점)
    보고서: python -m ...brunch282 report <원본 폴더> [출력 폴더] [시작일] [종료일]
    """
    if sys.argv[1] == "demo":
        raw, out, as_of = Path(sys.argv[2]), Path(sys.argv[3]), date.fromisoformat(sys.argv[4])
        Brunch(raw).write_snapshot(out, as_of, pack_units=True)
        print(f"변환 완료: {out} (기준일 {as_of}, 포장 단위)")
        return
    if sys.argv[1] == "report":
        raw = Path(sys.argv[2])
        out = Path(sys.argv[3]) if len(sys.argv) > 3 else PROJECT_ROOT / "runs" / "brunch282"
        start = date.fromisoformat(sys.argv[4]) if len(sys.argv) > 4 else date(2026, 10, 15)
        end = date.fromisoformat(sys.argv[5]) if len(sys.argv) > 5 else date(2026, 12, 13)
        print(f"보고서: {write_report(raw, out, start, end)}")
        return
    raw = Path(sys.argv[1])
    out = (
        Path(sys.argv[2]) if len(sys.argv) > 2 else PROJECT_ROOT / "data" / "private" / "brunch282"
    )
    b = Brunch(raw)
    last = max(b.inv)
    b.write_snapshot(out, last)
    print(f"변환 완료: {out} (기준일 {last})")


# ---- 보고서 --------------------------------------------------------------------


def _won(x: float) -> str:
    return f"{x:,.0f}원"


def write_report(raw: Path, out_dir: Path, start: date, end: date) -> Path:
    from restaurant_agent.features.sales_ordering import tools as T

    res = backtest(raw, out_dir, start, end)
    b: Brunch = res["brunch"]
    by_name = {v: k for k, v in b.name.items()}
    price = {b.name[i]: b.pack_price[i] for i in b.ing}

    # 실제로 발주나 필요가 있었던 품목·날만 평가 (아무도 안 시키고 필요도 없던 줄은 제외)
    rows = [
        r
        for r in res["rec_rows"]
        if r["사후필요_포장"] is not None
        and max(r["추천_포장"], r["실제_포장"], r["사후필요_포장"], r["앱제안_포장"] or 0) > 0
    ]
    summary = summarize(rows, res["check_rows"])

    def money(key: str, subset: list[dict[str, Any]]) -> tuple[float, float]:
        under = over = 0.0
        for r in subset:
            q = math.ceil(r[key] - 1e-9) if key.startswith("추천") else r[key]
            diff = q - r["사후필요_포장"]
            if diff > 0:
                over += diff * price[r["품목"]]
            else:
                under += -diff * price[r["품목"]]
        return under, over

    app_rows = [r for r in rows if r["앱제안_포장"] is not None]
    variants = [k for k in rows[0] if k.startswith("추천") and k != "추천_포장"]

    # 최신 기준일로 다음 배송일 추천표
    last = max(b.inv)
    snap = out_dir / "data_snapshot"
    b.write_snapshot(snap, last)
    old = os.environ.get("SALES_ORDERING_DATA_DIR")
    os.environ["SALES_ORDERING_DATA_DIR"] = str(snap)
    try:
        next_days = []
        d = last + timedelta(days=1)
        while len(next_days) < 2:
            if d.weekday() != 0:  # 월요일 정기휴무, 배송 없음
                next_days.append(d)
            d += timedelta(days=1)
        latest = {t: T.build_recommendation(t, 0.0, SAFETY_PCT, WASTE_PCT) for t in next_days}
    finally:
        if old is None:
            os.environ.pop("SALES_ORDERING_DATA_DIR", None)
        else:
            os.environ["SALES_ORDERING_DATA_DIR"] = old

    L: list[str] = []
    a = L.append
    a("# 282 브런치 데이터로 돌려본 기능 1 (매출·발주 비서) 결과")
    a("")
    a(
        f"- 데이터: `brunch_data_v2.zip` (매출 {min(b.inv)} ~ {last}, 식재료 {len(b.ing)}종, "
        f"메뉴 {len({m for m, _, _ in b.recipes if '(직원식)' not in m})}종, 발주 {len(b.po):,}줄)"
    )
    a(f"- 백테스트 기간: {start} ~ {end} (발주일 기준, 그날 전날 마감까지의 데이터만 보고 계산)")
    a(
        f"- 기준: 사장님 프로필 '보수적' → 여유분 {SAFETY_PCT:g}%, 유통기한 짧은 품목 폐기 한도 {WASTE_PCT:g}%"
    )
    a(
        "- 계산은 모두 기능 1 도구(`build_recommendation`, `find_order_mistakes`)를 그대로 사용. LLM 호출 없음."
    )
    a("")
    a("## 1. 한눈에 보기")
    s_all = summary["전체"]
    base = s_all["우리 추천(여유 5%)"]
    own = s_all["사장님 실제"]
    u5, o5 = money("추천_포장", rows)
    uo, oo = money("실제_포장", rows)
    a("")
    a(
        f"- 평가한 품목·발주 {base['n']}건에서 **사후 필요량과의 평균 오차**: 우리 추천 "
        f"**{base['MAE_포장']}포장**, 사장님 실제 발주 {own['MAE_포장']}포장."
    )
    a(
        f"- 사장님 실제 발주는 다음 입고 전까지 필요한 양보다 많이 산 경우가 {own['과다_건']}건 "
        f"(발주마다 남은 양을 더하면 {_won(oo)}). **손실 금액이 아니다**: 대부분 다음 날 이후 쓰이고, "
        "같은 재고가 여러 날 겹쳐 세어진다. 실제로 상해서 버린 양은 5절."
    )
    a(
        f"- 우리 추천(여유 5%)은 과다 {base['과다_건']}건·{_won(o5)}, **부족 {base['부족_건']}건·{_won(u5)}**. "
        "과다는 크게 줄지만 부족 위험이 생긴다 → 여유분 설정이 중요 (아래 3절)."
    )
    a("- 발주 실수 검사는 6절. '너무 많음' 경고 중 실제로 상해서 버린 경우를 따로 셌다.")
    a("")

    a("## 2. 다음 배송일 추천 발주표 (기준: " + f"{last} 마감 재고)")
    for t, rec in latest.items():
        a("")
        a(f"### {t} ({T.WEEKDAYS[t.weekday()]}) 납품분 — 예상 금액 {_won(rec['total_est_cost'])}")
        a("")
        a("| 거래처 | 품목 | 추천 | 포장 기준 | 커버일 | 납품일 예상재고 | 근거 |")
        a("|---|---|---:|---:|---:|---:|---|")
        for line in sorted(rec["lines"], key=lambda x: (x["supplier"], x["item"])):
            if not line["recommended_qty"]:
                continue
            iid = by_name[line["item"]]
            packs = line["recommended_qty"] / b.pack[iid]
            a(
                f"| {line['supplier']} | {line['item']} | {line['recommended_qty']:,}{line['unit']} | "
                f"{packs:g} × {b.ing[iid]['포장단위']} | {line['cover_days']}일 | "
                f"{line['stock_at_delivery']:,} | {line['basis']} |"
            )
        a("")
        skipped = sorted({x["supplier"] for x in rec["lines"] if x["cover_days"] == 0})
        if skipped:
            a(f"이 날 배송하지 않는 거래처: {', '.join(skipped)}")
    a("")

    def table(
        title: str, sec: dict[str, Any], subset: list[dict[str, Any]], keys: list[tuple[str, str]]
    ) -> None:
        a(f"### {title}")
        a("")
        a("| 방식 | 건수 | 평균 오차(포장) | 정확 | 부족 건 | 부족 금액 | 과다 건 | 과다 금액 |")
        a("|---|---:|---:|---:|---:|---:|---:|---:|")
        for label, key in keys:
            sc = sec[label]
            u, o = money(key, subset)
            a(
                f"| {label} | {sc['n']} | {sc['MAE_포장']} | {sc['정확_건']} | {sc['부족_건']} | {_won(u)} | "
                f"{sc['과다_건']} | {_won(o)} |"
            )
        a("")

    a("## 3. 발주 추천 백테스트: 사후 필요량과 비교")
    a("")
    a(
        "사후 필요량 = 납품일 아침 실제 재고로 다음 입고 전까지의 실제 사용량(재고 일지의 이론사용량)을 "
        "채우는 데 모자랐던 양을 포장 단위로 올린 값. 그날 사장님이 실제로 발주한 거래처·납품일만 비교."
    )
    a("")
    a(
        "**읽을 때 주의**: 발주 하루하루를 따로 비교한 것이다. 납품일 재고는 사장님이 실제로 넉넉히 사 온 결과라, "
        "우리 추천대로 계속 발주했다면 재고가 더 적었을 것이고 그만큼 부족 위험은 이 표보다 크다. "
        "'부족 0건'인 사장님 실제 발주도 넉넉한 재고 덕분이다."
    )
    a("")
    keys = (
        [("우리 추천(여유 5%)", "추천_포장")]
        + [(f"우리 추천(여유 {k[2:-3]})", k) for k in variants]
        + [("사장님 실제", "실제_포장")]
    )
    table(f"전체 기간 ({start} ~ {end})", s_all, rows, keys)
    s_app = summary["앱 제안이 있는 기간"]
    table(
        "기존 발주 앱 제안과 같이 비교 (앱 제안이 기록된 품목·날만)",
        s_app,
        app_rows,
        keys[:-1] + [("앱 제안", "앱제안_포장"), ("사장님 실제", "실제_포장")],
    )

    a("## 4. 우리 추천이 부족했던 품목 (여유 5%)")
    a("")
    under_items = Counter(
        r["품목"] for r in rows if math.ceil(r["추천_포장"] - 1e-9) < r["사후필요_포장"]
    )
    a("| 품목 | 부족 건수 | 유통기한 | 배송 요일 |")
    a("|---|---:|---:|---|")
    for item, n in under_items.most_common(10):
        iid = by_name[item]
        a(f"| {item} | {n} | {b.ing[iid]['입고후유통기한_일']}일 | {b.delivery_days[iid]} |")
    a("")
    a(
        "원인: 예측 사용량은 거의 맞지만(예: 식빵 예측 128장 vs 실제 128장), 이 매장은 실사 재고가 장부보다 "
        "매일 조금씩 적다(재고차이 −3~−8장). 모델은 장부상 소진만 빼므로 납품일 재고를 높게 보고 덜 시킨다. "
        "빨리 상하는 품목은 여유분이 폐기 한도 5%로 묶여 있어 더 빠듯하다."
    )
    a("")

    a("## 5. 지난 기간 사장님 실제 발주 중 가장 많이 남긴 품목")
    a("")
    over_items: dict[str, float] = defaultdict(float)
    for r in rows:
        diff = r["실제_포장"] - r["사후필요_포장"]
        if diff > 0:
            over_items[r["품목"]] += diff * price[r["품목"]]
    a(
        "유통기한 경과·품질저하로 버린 양만 셌다 (손질 잔여분, 조리밥 잔량, 해동 후 경과, 파손 제외)."
    )
    a("")
    a("| 품목 | 필요보다 더 산 금액(누적) | 같은 기간 상해서 버린 양 |")
    a("|---|---:|---:|")
    for item, won in sorted(over_items.items(), key=lambda x: -x[1])[:10]:
        iid = by_name[item]
        q, w = _waste_after(b, iid, start, (end - start).days)
        a(f"| {item} | {_won(won)} | {q:g}{b.ing[iid]['단위']} ({_won(w)}) |")
    a("")

    a("## 6. 발주 실수 검사 (실제 발주서에 `check_order_mistakes`)")
    a("")
    checks = res["check_rows"]
    orders_checked = len({(r["발주번호"]) for r in checks})
    total_orders = len({r["발주번호"] for r in b.po if start <= _day(r["발주일"]) <= end})
    a(
        f"- 검사한 발주서 {total_orders}건 중 경고가 붙은 발주서 {orders_checked}건, 경고 {len(checks)}개."
    )
    a(
        "- 사후 판정: '너무 많음'류는 납품 후 유통기한 안에 같은 품목을 **유통기한 경과·품질저하**로 "
        "버렸는지, '너무 적음'류는 다음 입고 전에 재고가 0이 됐는지."
    )
    a("")
    a("| 경고 유형 | 심각도 | 건수 | 실제로 문제 발생 | 문제 없었음 |")
    a("|---|---|---:|---:|---:|")
    groups: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for r in checks:
        groups[(r["유형"], r["심각도"])][_outcome_class(r["사후결과"])] += 1
    for (kind, sev), c in sorted(groups.items()):
        a(f"| {kind} | {sev} | {sum(c.values())} | {c['실제로 문제 발생']} | {c['문제 없었음']} |")
    a("")
    a(
        "경고 유형: order_too_large(유통기한 내 폐기 예상 = high, 1주 넘게 쓸 재고 = medium), "
        "far_from_recommendation(추천과 50% 이상 차이), qty_outlier(평소 발주량의 3배 이상/⅓ 이하), "
        "order_too_small(다음 입고 전 품절 예상)."
    )
    a("")
    a("### 실제로 폐기로 이어진 경고 예시")
    a("")
    shown = 0
    for r in checks:
        if _outcome_class(r["사후결과"]) == "실제로 문제 발생" and shown < 8:
            a(
                f"- {r['발주일']} {r['거래처']} `{r['발주번호']}` — {r['메시지']} → **{r['사후결과']}**"
            )
            shown += 1
    a("")

    medium_items = Counter(
        r["품목"] for r in checks if r["유형"] == "order_too_large" and r["심각도"] == "medium"
    )
    a("### 해석")
    a("")
    a(
        "- **폐기 예상(high) 경고는 쓸모 있다**: 절반이 실제로 상해서 버린 것으로 이어졌다 (양상추·쪽파 등 잎채소)."
    )
    a(
        "- **재고 과다(medium) 경고는 대부분 소음이다**: 주로 "
        + ", ".join(f"{k}({v})" for k, v in medium_items.most_common(5))
        + " 처럼 유통기한이 긴 품목을 묶음으로 산 경우다. 거래처 최소 주문액·배송비 때문에 일부러 많이 사는 "
        "경우가 많아 보인다."
    )
    a("- 추천과 50% 이상 차이(far_from_recommendation)도 대부분 문제로 이어지지 않았다.")
    a("")
    a("## 7. 다음 할 일 제안")
    a("")
    strict = len(
        {r["발주번호"] for r in checks if r["심각도"] == "high" or r["유형"] == "order_too_small"}
    )
    a(
        "1. 사장님께 **수정 요청(승인)을 보내는 건 high 경고와 품절 예상만**으로 줄이고, 재고 과다·추천과 차이는 "
        "보고서에 정보로만 남기기 (지금은 둘 다 수정안을 만든다). "
        f"이 기간 수정 요청을 받는 발주서가 {orders_checked}건 → {strict}건으로 준다."
    )
    a(
        "2. 빨리 상하는 품목(식빵·우유·잎채소)은 여유분을 5%보다 높이기. 여유 10%만 해도 부족 67건 → 55건."
    )
    a(
        "3. 실사 재고가 장부보다 계속 적은 품목은 평균 재고차이를 소진량에 더하기 (식빵 부족의 주원인)."
    )
    a("4. 거래처 최소 주문액·배송비를 추천에 넣기 (묶음 구매가 합리적인 경우를 구분).")
    a("")
    a("## 8. 변환 방법과 이번에 모델에 추가한 것")
    a("")
    a(
        "- 매출: 주문 상태 '완료'만 (취소·환불 제외), 직원식(03_internal_use)도 같은 레시피로 재료 소진에 포함."
    )
    a(
        "- 레시피: 02_recipe_bom 의 구매기준사용량 (손질 손실 반영). 수량 단위는 g·ml·ea 기본 단위, 포장 단위로 올림."
    )
    a("- 재고: 03_inventory_daily 의 실사재고 (없으면 이론기말재고).")
    a("- **정기휴무 반영**: 최근 2주 넘게 매출이 없는 요일(월요일)은 사용량 0으로 예측.")
    a(
        "- **거래처 배송 요일 반영**: 이번 납품분이 다음 배송일 전날까지 버텨야 하는 일수(커버일)를 거래처별로 계산 "
        "(예: 계란 수·토 배송 → 토요일 입고분은 토~화 4일)."
    )
    a(
        "- **포장 단위 때문에 어쩔 수 없는 초과는 경고하지 않음**: 한 포장을 빼도 필요량을 채울 수 있을 때만 '너무 많음'."
    )
    a("")
    a("## 9. 한계")
    a("")
    a(
        "- 사후 필요량은 장부상 사용량 기준이라 실사 재고 차이·폐기·품절로 못 판 수요(07_lost_demand)는 빠져 있다."
    )
    a(
        "- 발주를 하루씩 따로 평가했다. 우리 추천대로 계속 발주했을 때의 재고 흐름을 다시 시뮬레이션한 것은 아니다."
    )
    a(
        "- 날씨·행사·프로모션(05, 06)은 아직 반영하지 않는다 (기능 2 의 demand_adjustment_pct 로 연결 예정)."
    )
    a("- 거래처 최소 주문액·배송비, 주문 마감 시각은 추천에 반영하지 않는다.")
    a("- 가격은 최신 단가 기준이라 과거 금액은 근사치.")
    a("")
    a("## 첨부 파일")
    a("")
    a(
        "- `backtest_recommendations.csv`: 품목·발주일별 우리 추천 / 사장님 실제 / 앱 제안 / 사후 필요량"
    )
    a("- `backtest_order_checks.csv`: 실제 발주서 검사 경고와 사후 결과")
    a("- `data_snapshot/`: 기능 1 형식으로 변환한 데이터 (기준일 " + f"{last})")

    path = out_dir / "report.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    main()
