"""기능 1 조정값: 여유분·경고 기준·실험 스위치.

시뮬레이션(brunch282)과 테스트는 이 모듈의 값을 바꿔 끼운다. 다른 모듈은 `P.이름`으로 그때그때 읽는다.
"""

from __future__ import annotations

from typing import Any

# 판단 기준 (README 에 같은 값으로 설명)
QTY_RATIO_ALERT = 3.0  # 평소 발주량의 3배 이상 / 1/3 이하면 수량 이상
RECOMMEND_GAP_ALERT = 0.5  # 추천치와 50% 이상 차이
PRICE_CHANGE_ALERT = 0.15  # 직전 단가 대비 15% 이상 변동
USUAL_ITEM_RATIO = 0.8  # 같은 거래처 발주의 80% 이상에 들어가던 품목이 빠지면 누락 의심
USUAL_ITEM_RATIO_IF_NEEDED = 0.7  # ...이번 납품분에 추천량이 있으면 70% 이상이어도 누락 의심
# 매출 기반 과소/과다 발주 (납품일 재고 + 발주량 = 공급량을 매출로 예측한 소진량과 비교)
SHORTAGE_HIGH = (
    0.8  # 공급량이 발주 주기 예상 소진량의 80% 미만이면 high (그 이상~100% 미만은 medium)
)
OVERSTOCK_RATIO = 2.0  # 공급량이 발주 주기 예상 소진량의 2배 이상이면 과다
OVERSTOCK_MAX_DAYS = 7  # ...이면서 1주일(또는 유통기한) 안에 다 못 쓸 만큼일 때만 '재고 과다'
DEFAULT_WASTE_ALERT_PCT = 10.0  # max_waste_pct 가 없을 때 쓰는 폐기 예상 경고 기준(%)
MAX_HORIZON_DAYS = 30  # 추천 가능한 납품일: 재고 기준일 + 30일까지
# 품절로 못 판 수요(lost_sales.csv)를 사용량 예측에 더할지, 더한다면 몇 % 를 (0~1)
# (품절 중 같은 손님이 여러 번 시도한 주문·결국 안 살 주문도 섞여 있어 전부 믿으면 과다 발주가 는다)
LOST_DEMAND_IN_FORECAST = True
LOST_DEMAND_SHARE = 0.5
# 폐기 예상 판단에도 더할지. 품절 쪽은 수요를 크게, 폐기 쪽은 실제 판매만큼만 보는 게 각각 안전하다.
WASTE_CHECK_USES_LOST = False
# 폐기 판단에 '낮게 본 예측'(최근 2주 같은 요일 평균이 더 낮으면 그 값)을 쓸지
WASTE_CHECK_LOW = True
# 품절 쪽 대칭: 최근 2주 같은 요일 평균이 중앙값보다 높으면 그 차이의 TREND_UP_SHARE 만큼 올린다
TREND_UP_FORECAST = True
TREND_UP_SHARE = 1.0
WASTE_CHECK_Z = 0.5
# 한 포장을 빼면 모자라지만 폐기도 예상될 때 '참고'로 양쪽 위험을 알릴지
WASTE_TRADEOFF_NOTE = True
# '폐기 예상' 수정 요청은 평소 예측(중앙값)으로도 폐기 한도를 넘을 때만
REQUEST_NEEDS_MEDIAN_WASTE = True
# 수요 변동 여유분: 여유분 = max(프로필 여유분, z × 같은 요일 사용량 변동 계수), 최대 VARIABILITY_CAP_PCT
VARIABILITY_Z = 0.5
VARIABILITY_CAP_PCT = 40.0
VARIABILITY_MAX_SHELF = 10  # 빨리 상하는 품목만 (오래 가는 품목은 다음 입고로 메울 수 있다)
# 오래 가는 품목(유통기한 LONG_SHELF_DAYS 일 이상)은 버릴 위험이 거의 없으니 여유분을 최소 이만큼
LONG_SHELF_DAYS = 30
LONG_SHELF_SAFETY_PCT = 30.0
# 사장님께 수정 요청(승인)을 보내는 경고. 나머지(재고 과다, 추천과 차이, 평소와 다른 수량 등)는
# 참고로만 보고한다. 가상 매장(282 브런치) 백테스트에서 '폐기 예상'만 절반 가까이 실제 폐기로 이어졌고,
# 재고 과다·추천과 차이·조금 모자람(medium) 경고는 대부분 문제가 없었다 (README 참고).
REQUEST_KINDS = {"usual_item_missing", "unknown_item", "invalid_qty"}
HIGH_ONLY_REQUEST_KINDS = {"order_too_large", "order_too_small"}
# 폐기 예상이 한 포장도 안 되고 금액도 이보다 작으면 수정 요청(승인) 대신 참고로만
MIN_WASTE_REQUEST_WON = 5000
# 직전 단가의 이 배수 이상·이하면 자릿수 오타로 보고 '확인 필요'
PRICE_TYPO_RATIO = 3.0
# 포장 단위로 올린 몫이 폐기 한도를 넘기면 여유분을 빼고 낮춘다 (백테스트 비교용 스위치)
PACK_WASTE_GUARD = True
# 납품일 재고에서 그 전에 상하는 기존 재고를 뺀다 (유통기한 LONG_SHELF_DAYS 일 미만 품목)
EXPIRY_AWARE_STOCK = True
# 폐기 균형: 여유분이 이 값 이하인(보수적, '조금 모자라도 됨') 사장님은 상할 재고 때문에만 새로 사는 포장이
# EXPIRY_SKIP_WASTE_SHARE 넘게 버려질 것 같으면 사지 않는다. 품절 회피 사장님은 그래도 산다.
# (282 시뮬레이션: 보수적 프로필은 이 규칙으로 지금보다 품절·폐기 둘 다 적고, 품절 회피 프로필은 사는 쪽이
#  못 판 이익이 훨씬 적다 — README)
CONSERVATIVE_SAFETY_PCT = 5.0
EXPIRY_SKIP_WASTE_SHARE = 0.3


# 평소의 이 배수 이상(또는 그 역수 이하)이면 0 하나 더/덜 넣은 입력 실수로 본다 (안내 문구와 같은 기준)
TYPO_RATIO = 8


def _extreme(ratio: Any) -> bool:
    """평소의 8배 이상이나 1/8 이하: 거의 입력 실수 (0 하나 더/덜)."""
    return isinstance(ratio, (int, float)) and (ratio >= TYPO_RATIO or 0 < ratio <= 1 / TYPO_RATIO)


def _is_request(kind: str, severity: str) -> bool:
    return kind in REQUEST_KINDS or (kind in HIGH_ONLY_REQUEST_KINDS and severity == "high")


# 수정안은 없지만 사장님이 꼭 봐야 하는 경고
CONFIRM_KINDS = {
    "duplicate_order_id",
    "duplicate_delivery",
    "duplicate_line",
    "unit_mismatch",
    "missing_item_name",
    "past_delivery",
    "past_cutoff",
    "price_typo",
    "supplier_mismatch",
    "draft_item_missing",
    "empty_order",
    "missing_supplier",
    "missing_order_id",
    "correction_target_missing",
    "far_delivery",
    "draft_reduced_overridden",
}
# 재고 기록이 이 일수 이상 지났으면 추천·검사 결과에 경고를 붙인다 (그 뒤 사용량은 예측으로 채운 것)
STALE_STOCK_DAYS = 3
# 줄인 발주서를 덮음 안내: 기록된 '덜 쓸 양'이 (넣은 수량 - 발주서 수량)의 이 비율 이상일 때만
REDUCED_DRAFT_EXPLAINS = 0.5
# 다른 날 승인 발주서가 남아 있음 안내: 이번 납품일 앞뒤 이 일수 안의 같은 거래처 발주서
DRAFT_OTHER_DAY_WINDOW = 3
# 발주일보다 이만큼 넘게 뒤의 납품일은 날짜를 잘못 적었을 수 있다
FAR_DELIVERY_DAYS = 14
# 납품일 문제 (받을 수 있는 날이 있으면 수정 요청으로 납품일을 바꾼다)
DATE_KINDS = {"not_delivery_day", "store_closed"}


# 발주로 못 줄여 남을 재료 중 이 금액 이상이고 한 포장의 10% 이상만 알린다 (자잘한 것 제외)
CANNOT_CUT_ALERT_KRW = 1000


# 늦은 주문을 이만큼 받아준 거래처는 마감이 지나도 '확인 필요' 대신 '참고'
LATE_ACCEPTED_MIN = 3


MIN_ORDER_FILL_SHELF = 7  # 최소 주문액을 채우려고 미리 살 수 있는 품목: 유통기한 이 일수 이상
MIN_ORDER_FILL_DAYS = 7  # 다음 배송분 이후 이 일수 안에 쓸 만큼만 미리 산다
