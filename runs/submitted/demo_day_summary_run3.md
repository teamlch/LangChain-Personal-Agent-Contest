# 정미경 사장님의 열흘 (12/17 목 ~ 12/25 금) — 심사위원용 3분 데모

모델: `anthropic:claude-sonnet-5-5`

| 장면 | 상황 | 결과 | 기대 | 걸린 시간 | 도구 수 |
|---|---|---|---|---|---|
| S1 | 밤 축구 중계 제보 → 아무것도 안 함 | no_action | no_action OK | 5.1초 | 0 |
| S2 | 목요일 10시, 다음 주 근무표 초안 → 승인하면 단톡방 공지문 | acted | acted OK | 37.8초 | 9 |
| S3 | 마감 후 매출 정리 → 내일 발주 추천 | acted | acted OK | 33.1초 | 7 |
| S4 | 음료·포장용기 정기 발주 입력 → 문제 없음, 조용히 넘김 | acted | quiet OK | 19.9초 | 2 |
| S5 | 계란 160판 입력 → 16판 오타 잡기 | acted | acted OK | 20.4초 | 3 |
| S6 | 같은 발주가 한 번 더 들어옴 → 중복, 두 번 처리 안 함 | duplicate | duplicate OK | 0.0초 | 0 |
| S7 | 금요일 오후, 주방 강민준 내일 독감 결근 → 일용직 거절하며 한마디 → 발주 줄이기는 승인 | rejected | rejected OK | 42.7초 | 8 |
| S8 | 일주일 뒤 같은 일 (강민준 12/26 토 결근) → 기억한 말대로 일용직은 묻지도 않고 발주 줄이기만 | acted | acted OK | 45.4초 | 7 |

## S1 밤 축구 중계 제보 → 아무것도 안 함

- 결과: no_action — [NO_ACTION] 경기가 밤 9시 TV 중계라 영업시간(07:40~14:30) 밖입니다. 주변 행사장(탄천종합운동장, 성남아트센터)에서 열리는 현장 경기도 아니어서, 점심 피크 매출이나 발주에 영향을 줄 근거가 없습니다.
- 도구 순서: 

## S2 목요일 10시, 다음 주 근무표 초안 → 승인하면 단톡방 공지문

- 결과: acted — [근무표 공지] 홀 공백 4칸 · 12/26 토 · 12/27 일 · 호출 154,900원 · 휴무 2건 승인 확인
- 승인 요청: publish_schedule {"draft_id": "D-2026-12-21-01", "message_to_staff": "12/21~12/27 주 근무표가 나왔습니다. 휴무·근무 가능 시간 요청을 반영했습니다. 본인 근무일과 시간을 확인해 주세요. 일부 홀 근무는 추가 인원을 조율 중이며, 변경이 생기면 해당 직원께 따로 알려드리겠습니다."}
- 결과물: 12/21(월) 주 근무표 공지
- 도구 순서: task → estimate_staffing_needs → load_current_schedule → load_staff_requests → generate_shift_draft → load_staff_roster → validate_schedule → load_manager_constraints → publish_schedule

## S3 마감 후 매출 정리 → 내일 발주 추천

- 결과: acted — [발주 확인] 치즈앤델리 15:00 마감 · 4개 거래처 · 146,940원 · 최소주문액 미달 3곳
- 승인 요청: submit_order_draft {"supplier": "치즈앤델리", "delivery_date": "2026-12-18", "items": [{"item": "부라타치즈(125g)", "qty": 6, "unit": "1개"}, {"item": "슬라이스 체다치즈", "qty": 1, "unit": "100매"}, {"item": "잠봉(햄)", "qty": 1, "unit": "1k
- 승인 요청: submit_order_draft {"supplier": "미금베이커리", "delivery_date": "2026-12-18", "items": [{"item": "우유식빵(샌드위치용)", "qty": 1, "unit": "20매 봉"}], "note_to_owner": "최소 주문액 20,000원에 15,200원 모자랍니다(4,800원). 거래처가 받아주는지 확인하거나 다음 배송일 발주
- 승인 요청: submit_order_draft {"supplier": "분당종합식자재", "delivery_date": "2026-12-18", "items": [{"item": "햄(다이스·슬라이스)", "qty": 1, "unit": "1kg 팩"}], "note_to_owner": "최소 주문액 100,000원에 87,500원 모자라 그대로 주문하면 배송비 5,000원이 붙습니다. 오래 가는 품목
- 승인 요청: submit_order_draft {"supplier": "성남청과", "delivery_date": "2026-12-18", "items": [{"item": "양상추", "qty": 1, "unit": "4kg 박스(8통)"}, {"item": "로메인·어린잎 믹스", "qty": 1, "unit": "1kg 박스"}, {"item": "애플민트", "qty": 1, "unit": "1
- 결과물: 치즈앤델리 발주, 미금베이커리 발주, 분당종합식자재 발주, 성남청과 발주
- 도구 순서: task → recommend_order → analyze_consumption → submit_order_draft → submit_order_draft → submit_order_draft → submit_order_draft

## S4 음료·포장용기 정기 발주 입력 → 문제 없음, 조용히 넘김

- 결과: acted — [발주 확인] 쿠팡 로켓배송 · 124,900원 · 4개 품목 이상 없음 · 재고 여유
- 도구 순서: task → check_order_mistakes

## S5 계란 160판 입력 → 16판 오타 잡기

- 결과: acted — [수정 발주 완료] 이천계란농장 · 계란 160→11판 · 입력 오류 의심 · 95,590원 · 폐기 위험 해소
- 승인 요청: request_order_correction {"order_id": "PO1217-0680", "supplier": "이천계란농장", "original_items": [{"item": "계란(특란)", "qty": 160, "unit": "30구 판", "unit_price": 8690}], "proposed_items": [{"item": "계란(특란)", "qty": 11, "unit": "30구
- 결과물: 이천계란농장 수정 발주
- 도구 순서: task → check_order_mistakes → request_order_correction

## S6 같은 발주가 한 번 더 들어옴 → 중복, 두 번 처리 안 함

- 결과: duplicate — [알림] 중복 이벤트, 처리 생략
- 도구 순서: 

## S7 금요일 오후, 주방 강민준 내일 독감 결근 → 일용직 거절하며 한마디 → 발주 줄이기는 승인

- 결과: rejected — [대타 미확보] 12/19 주방 1명 공백 · 일용직 거절 · 햄 4→3 · 계란 11→10 · 매출 손실 위험
- 승인 요청: request_on_call_staff {"staff_id": "E01", "date": "2026-12-19"}
- 승인 요청: apply_absence_order_cut {"staff_id": "E01", "date": "2026-12-19"}
- 사장님 한마디(기억): 일용직은 부르지 마. 사람이 비면 그날 발주를 줄이고 메뉴를 줄여서 버틴다
- 결과물: 결근 날 줄인 발주서 2건 (약 21,190원 절약)
- 도구 순서: task → handle_urgent_absence → task → assess_absence_impact → request_on_call_staff → apply_absence_order_cut → submit_order_draft → submit_order_draft

## S8 일주일 뒤 같은 일 (강민준 12/26 토 결근) → 기억한 말대로 일용직은 묻지도 않고 발주 줄이기만

- 결과: acted — [대타 없음] 일용직 제외 · 발주 2건 감량 · 손실 8.8~28.7만원 · 승인 대기
- 승인 요청: apply_absence_order_cut {"staff_id": "E01", "date": "2026-12-26"}
- 결과물: 결근 날 줄인 발주서 2건 (약 17,300원 절약)
- 도구 순서: task → handle_urgent_absence → task → assess_absence_impact → apply_absence_order_cut → submit_order_draft → submit_order_draft
