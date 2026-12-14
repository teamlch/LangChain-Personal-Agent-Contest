"""발주 자동화 출발점 예제 (pandas만 필요).
실행: python3 quickstart.py 2026-11-20
지정한 날짜 마감 후, 거래처별로 '다음 입고일에 받을 발주 초안'을 계산해 출력한다.
아주 단순한 기준선(baseline)이니, 여기서부터 예측·제약을 개선하면 된다.
"""

import math
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent
TODAY = pd.Timestamp(sys.argv[1] if len(sys.argv) > 1 else "2026-11-20")


def load(name):
    return pd.read_csv(HERE / name, encoding="utf-8-sig")


items = load("01_sales_order_items.csv")
lost = load("07_lost_demand.csv")
bom = load("02_recipe_bom.csv")
ing = load("02_ingredients.csv")
sup = load("04_suppliers.csv")
inv = load("03_inventory_daily.csv")
po = load("04_purchase_orders.csv")
ext = load("05_external_daily.csv")
for df, col in [
    (items, "날짜"),
    (lost, "날짜"),
    (inv, "날짜"),
    (po, "입고예정일"),
    (po, "발주일"),
    (ext, "날짜"),
]:
    df[col] = pd.to_datetime(df[col])
# 미래 정보 차단: TODAY 이후 데이터는 모르는 상태로 계산 (오늘 마감 시점 기준)
items, lost = items[items["날짜"] <= TODAY], lost[lost["날짜"] <= TODAY]
po = po[po["발주일"] < TODAY]  # 오늘 사장님이 넣은 실제 발주는 '정답'이므로 제외

# 1) 메뉴 수요 = 실제 판매 + 품절로 놓친 수요(대체되지 않은 것). 판매량만 쓰면 수요를 과소추정함
sold = items.groupby(["날짜", "메뉴ID"])["수량"].sum()
missed = lost[lost["처리"] == "유실"].groupby(["날짜", "메뉴ID"])["수량"].sum()
demand = sold.add(missed, fill_value=0).rename("수요").reset_index()

# 2) 메뉴 수요 × 레시피(구매기준사용량) = 식재료 수요. 포장·배달 용기는 생략(I33·I34는 별도 계산 필요)
need = demand.merge(bom[["메뉴ID", "식재료ID", "구매기준사용량"]], on="메뉴ID")
need["사용량"] = need["수요"] * need["구매기준사용량"]
daily = need.groupby(["날짜", "식재료ID"])["사용량"].sum().unstack(fill_value=0)

# 3) 예측(기준선): 최근 4주 같은 요일 평균 × 비 오는 날 보정 없음 → 여기를 개선 포인트로
open_days = ext.loc[ext["영업여부"], "날짜"]


def forecast(day):
    same = [d for d in daily.index if d < TODAY and d.weekday() == day.weekday()][-4:]
    return daily.loc[same].mean() if same else daily[daily.index < TODAY].mean()


# 4) 거래처별 다음 입고일과 그 다음 입고일 계산 (영업일 + 배송요일 + 리드타임)
WD = "월화수목금토일"


def next_delivery(row, after):
    days = [WD.index(c) for c in row["배송요일"].split(",")]
    d = after + pd.Timedelta(days=int(row["리드타임_일"]))
    for _ in range(21):
        if d.weekday() in days and d in set(open_days):
            return d
        d += pd.Timedelta(days=1)
    return None


stock = inv[inv["날짜"] == TODAY].set_index("식재료ID")
if stock.empty:
    sys.exit(f"{TODAY.date()}은 휴무일이라 재고 기록이 없습니다. 영업일을 넣어 주세요.")
# 실사 안 한 품목은 이론기말재고로 대체
cur = stock["실사재고"].fillna(stock["이론기말재고"])

for _, s in sup.iterrows():
    d1 = next_delivery(s, TODAY)
    d2 = next_delivery(s, d1)
    until = [d for d in open_days if TODAY < d < d1]  # 입고 전까지 쓸 날
    cover = [d for d in open_days if d1 <= d < d2]  # 이번 입고로 버텨야 할 날
    lines = []
    for _, i in ing[ing["거래처ID"] == s["거래처ID"]].iterrows():
        iid = i["식재료ID"]
        if iid not in daily.columns:
            continue
        on_order = (
            po[(po["식재료ID"] == iid) & (po["입고예정일"] > TODAY) & (po["입고예정일"] <= d1)][
                "발주수량"
            ].sum()
            * i["포장당수량"]
        )
        use_until = sum(forecast(d).get(iid, 0) for d in until)
        use_cover = sum(forecast(d).get(iid, 0) for d in cover)
        safety = 1.2 if i["입고후유통기한_일"] <= 6 else 1.4
        gap = use_cover * safety - (cur.get(iid, 0) + on_order - use_until)
        packs = max(0, math.ceil(gap / i["포장당수량"])) if gap > 0 else 0
        if packs:
            lines.append((i["품목"], packs, i["포장단위"], packs * i["기본단가"]))
    total = sum(line[3] for line in lines)
    print(
        f"\n[{s['거래처']}] 입고 {d1.date()} (마감 {s['주문마감']}, 최소주문 {s['최소주문액']:,}원) 합계 약 {total:,}원"
    )
    for name, p, unit, amt in lines:
        print(f"  - {name}: {p} × {unit}  ≈ {amt:,}원")
    if 0 < total < s["최소주문액"]:
        print("  ! 최소주문액 미달: 묶어서 다음에 주문할지, 배송비를 낼지 판단 필요")
