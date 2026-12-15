# 282브런치&샐러드 데이터 (최종본)

> 공모전용 **합성(가상) 데이터**입니다. 실제 매장의 매출·직원 정보가 아닙니다.

| 항목 | 내용 |
|---|---|
| 매장 | 브런치·샐러드 1인 운영 매장 (07:40~14:30, 월요일 휴무, 쿠팡이츠 배달) |
| 기간 | 2026-06-02 ~ 2026-12-20 (매출·재고·발주) |
| 직원 | 사장 E00 + 직원 10명(주방 6·홀 4, 정규 2·파트 7·일용 1) + 퇴사자 1명 |
| 용량 | 약 9MB, CSV는 모두 UTF-8(BOM) |

## 1. 어떤 기능이 어떤 파일을 쓰나

| 기능 | 바로 쓰는 폴더 | 원천 데이터 |
|---|---|---|
| 기능 1 매출·발주 | `agent/sales_ordering/` | `01_`~`07_`, `10_` |
| 기능 3 근무표 | `agent/shift_scheduler/` | `08_`, `09_`, `weekly_inputs/` |

기능 3 코드에 바로 물리기:

```bash
SHIFT_SCHEDULER_DATA_DIR=data/examples/282brunch/agent/shift_scheduler \
  uv run restaurant-agent replay data/examples/282brunch/agent/shift_scheduler/events.jsonl
```

## 2. 파일 목록

| 접두어 | 주제 | 대표 파일 |
|---|---|---|
| 01_ | 매출 | 주문 `01_sales_orders`, 주문상세 `01_sales_order_items`, 시간대별 `01_sales_menu_by_timeslot` |
| 02_ | 메뉴·원가 | 메뉴 `02_menu_master`, 재료 `02_ingredients`, 레시피 `02_recipe_bom`·`02_recipe_detail`·`02_sub_recipes`, 원가 `02_menu_cost_summary` |
| 03_ | 재고 | 일별 재고 `03_inventory_daily`, 폐기 `03_waste_log`, 프렙 `03_prep_log`, 직원식 등 `03_internal_use` |
| 04_ | 발주·거래처 | 발주 `04_purchase_orders`, 명세서 `04_invoice_lines`, 거래처 `04_suppliers`, 단가 이력 `04_price_history` |
| 05_ | 외부 요인 | 날씨·공휴일 `05_external_daily` |
| 06_ | 이벤트 | 단체주문·행사 `06_store_events` |
| 07_ | 사후 기록 | 품절 `07_stockout_log`, 놓친 수요 `07_lost_demand`, 발주 추천 vs 실제 `07_order_suggestion_vs_actual` |
| 08_ | 직원·실력 | 직원 `08_staff_master`, 기술 `08_staff_skills`, 가능시간 `08_staff_availability`, 근무이력 `08_shift_history`, 휴가 `08_leave_requests`, 인력기준 `08_staffing_requirement` 외 |
| 09_ | 근무표 보완 | 수요예측 `09_demand_forecast`, 운영방침 `09_scheduling_policy`, 공정성 `09_fairness_monthly`, 대타 `09_cover_call_log` 외 |
| 10_ | 발주 실수 점검 | 입력 기록 `10_order_entries`, 정답지 `10_order_check_answer_key` |

| 폴더·파일 | 내용 |
|---|---|
| `weekly_inputs/<주 시작일>/` | 주별 근무표 입력 스냅샷 (11/16 ~ 1/4, 8주) |
| `agent/sales_ordering/` | 이벤트 18건 `events.jsonl`, 사장님 프로필 2종, 저장소 형식 `repo_format/sales.csv`·`orders.csv` |
| `agent/shift_scheduler/` | 저장소 형식 직원(겸직 포함)·요청·제약(운영 방침 가중치·궁합·호출 단가)·수요, 직원 선호·최근 만족도 `staff_preferences.csv`, 지난달 주말·오픈·마감 횟수 `fairness_history.csv`, 게시된 근무표 `schedules/`, 이벤트 7건, 기대행동 정답 `expected_outcomes.csv` |
| `docs/` | 데이터 인수인계서, 레시피북, 직원 데이터 인수인계서 (PDF) |
| `quickstart.py` · `quickstart_staff.py` | 매출·직원 데이터 훑어보기 |
| `evaluate_schedule.py` | 근무표 채점: `python evaluate_schedule.py weekly_inputs/2026-12-14 내근무표.csv` |

## 3. 알아둘 점

| # | 내용 |
|---|---|
| 1 | 12/14~12/20 주에는 발주 실수 7종이 일부러 들어 있습니다. 정답은 `10_order_check_answer_key.csv` |
| 2 | `08_order_staff_map`(주문↔담당 직원)은 12/13까지만 있습니다 |
| 3 | 일부 발주는 거래처 주문마감 시각 뒤에 들어가 있습니다. 점검 기능의 소재로 쓰면 됩니다 |
| 4 | `08_staff_master.계약주당시간` = 주당 **최대** 근무시간(상한)입니다. 보장 시간이 아니라서 근무표는 이 시간을 넘지 않게만 짭니다. `agent/shift_scheduler/staff.csv` 에서는 `max_weekly_hours`, 직원 희망 최소는 `min_weekly_hours`(참고용) |
| 5 | 근무 규칙(휴게·주휴·연장)은 데모용 단순화입니다. 실제 운영 전에는 노무사 확인이 필요합니다 |
