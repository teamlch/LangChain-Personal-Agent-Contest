# 매장 트윈: 근무표 ↔ 발주 연결 (`store_twin`)

담당: 경찬 · 기능 1(발주)·기능 3(근무표)을 잇는 연결부. **기능 1 코드는 고치지 않고** 공개 함수만 부른다.

## 한 장면으로 보면
> 금요일 15:10, 주방 숙련자 강민준 님이 "내일 독감이라 못 나가요".
> 기능 3이 대타를 찾았지만 없음 → 매장 트윈이 토요일을 30분 단위로 돌려 봄
> → 11:00~13:00 주방 3→2명, 메인 메뉴가 밀려 **예상 매출 손실 4만~24만원**
> → 일용직 호출 7.2만원 < 호출로 지킬 이익 약 17만원 → **"호출할까요?"** (발주는 그대로)
> → 일용직을 안 부르는 사장님이면 → **"놓칠 매출만큼 줄인 발주서 만들까요?"**

| 대타 결과 | 트윈 판단 | 사장님께 묻는 것 |
|---|---|---|
| 대타 구함 (`covered`) | 인원 그대로 → 발주 그대로 | 없음 |
| 빈 칸 있음, 손실 작음 | 발주 그대로 (`no_change`) | 없음 |
| 빈 칸 있음, 호출 이득 | 호출 권장, 발주 그대로 (`call`) | 일용직 호출 요청 승인 (`request_on_call_staff`) |
| 빈 칸 있음, 호출 손해·불가·안 부름 | 발주 줄이기 (`cut_order`) | 줄인 발주서 승인 (`apply_absence_order_cut`) |

모델이 트윈을 깜빡해도 `Feature.followups` 가 실행 끝에 위 승인을 **꼭** 묻는다 (`pending_absence_followups`).
설명도 빠지지 않게, 기능 3 `handle_urgent_absence` 가 빈 칸이 남으면 결과에 `sales_impact`(손실 범위·시간대·판단·다음 단계)를
코드로 붙인다 → 기능 3 보고에 "매출·발주 영향" 줄이 항상 들어간다.

**결근 취소** (`shift_scheduler.absence_cancelled` → `cancel_urgent_absence`): 대타 공지 전이면 근무표 원래대로(`restored`),
이미 대타를 공지했으면 그대로 두고 사장님 판단(`cover_kept`). 결근 때문에 줄였던 발주가 있으면 실행 끝에
"되돌릴까요?"(`revert_absence_order_cut`)를 묻고, 승인하면 기능 1 소진 보정을 지우고 줄였던 수량만큼 추가 발주 메모를 만든다.
호출을 요청했었다면 "일용직에게 취소 연락"을 보고한다 (자동 전송 안 함).
같은 결근은 한 번만 적용하고, 같은 실행에서 거절한 도구는 다시 묻지 않는다 (core).
단, 일용직 호출을 거절하면 놓칠 매출은 그대로이므로 코드가 줄인 발주서를 이어서 묻는다 (`Followup.fallback`, 모델이 깜빡해도 보장).

## 계산 (`twin.py`, 모델 없음)
1. **손님**: 그날 30분 칸마다 최근 4주 같은 요일 평균 주문수·메인메뉴·메뉴별 수량 × (1 + 근무표 수요 예측 %)
   - 연락받은 날 이후 기록은 쓰지 않는다 (미래 데이터 누출 방지)
2. **일손**: 근무표 칸 → 30분 칸별 주방·홀 인원. 결근 반영 전(원래)과 후(대타 포함)를 각각 센다.
   같은 날 여러 명이 빠지면 앞선 결근이 반영된 근무표 위에서 이번 결근만의 영향을 잰다.
3. **한 사람이 30분에 처리하는 양**: 지난 6개월 `09_slot_staffing_outcome.csv` 에서
   (메인메뉴 ÷ 주방 인원), (주문 ÷ 홀 인원)의 상위 90%(보통)·95%(잘 버팀) 값. 282 기준 주방 3.75·4.67접시, 홀 4·5주문
4. **줄 서기**: 처리 못 한 손님은 30분 기다려 주고, 그래도 못 받으면 놓친다. 주방·홀 중 하나라도 막히면 못 받는다.
5. **돈**: 놓친 메뉴 × 판매가 = 매출 손실, 놓친 메뉴 × 레시피 × 재료 단가 = 덜 쓰는 재료비, 차이 = 놓친 이익
6. **판단**: 호출 가능한 칸(시작 2시간 전 이상)만 호출 비용에 넣고, 호출했을 때 지키는 이익과 비교
7. **발주 (계산은 기능 1)**: 덜 쓰는 재료(품목별 양)를 기능 1 `plan_usage_change` 에 넘긴다. 트윈은 발주 수량을 직접
   계산하지 않는다. 기능 1 이 매출 마감 추천과 **같은 계산**(소진 보정을 넣은 `build_recommendation`)으로 품목마다
   아직 주문 마감 전인 첫 납품분(결근일을 덮으면 예상 소진이 줄고, 뒤 납품이면 납품일 재고가 는다)을 정한다.
   그래서 줄인 뒤 다음 매출 마감 추천이 다시 채우거나, 품절 위험이 있을 만큼 더 줄이는 어긋남이 없다.
   **기능 1 추천(또는 이미 넣은 수량)보다 늘리지 않는다.**
   - 그 거래처·납품일에 이미 넣은 발주(매출 마감 때 승인한 발주서·실제 발주)가 있으면 그 발주를 고친 **수정 발주서**
     (`correction_of`, 기능 1 `request_order_correction`). 데모 시간표(매출 마감 15:00 → 결근 15:10)가 이 경우다.
   - 없으면 보정을 반영한 추천으로 거래처별 새 발주서 (`submit_order_draft`).
   - 마감이 지났고 다음 납품 전에 상하는 재료는 줄일 수 없다(`cannot_cut`, 1,000원 미만·한 포장의 10% 미만 제외).
8. **적용 (승인 뒤)**: 수정·새 발주서를 만들고, 같은 key(`store_twin|직원ID|날짜`)로 기능 1 `record_usage_adjustment` 에
   그날 덜 쓸 양을 기록한다 (미리보기와 같은 key 라 두 번 빼지 않음). 근거는 '12/19(토) 직원 결근으로 일손 부족 → 덜 쓸 양 … 반영'.
   `cannot_cut` 이 있으면 사장님 알림(`runs/alerts.jsonl`, '[발주 조정 못 함] …')으로 품목·양·이유를 남긴다.

## 개인화 (프로필 → 판단)
| 프로필 | 효과 |
|---|---|
| `risk_tolerance`·`goal` 에 "품절" (기본 282 프로필) | 발주는 손실이 작은 쪽(보통은 '잘 버팀') 기준으로 **적게** 줄인다 |
| `preferences.on_call_staff: "안 부름"` ([예시](../../../../data/examples/282brunch/agent/store_twin/owner_profile_no_call.json)) | 호출을 고려하지 않고 발주 줄이기 |
| `safety_stock_pct`·`max_waste_pct` | 기능 1과 같은 규칙(`sales_ordering.prompts.ordering_policy`)으로 추천 계산 |

## 데이터
- `STORE_TWIN_DATA_DIR` (기본 `data/examples/282brunch`): `09_slot_staffing_outcome.csv`, `01_sales_menu_by_timeslot.csv`, `02_menu_master.csv`
- 근무표·결근 기록: 기능 3 (`SHIFT_SCHEDULER_DATA_DIR`, `SHIFT_SCHEDULER_STATE_DIR/urgent_absences.json` — 이 PR 에서 `gaps`·`name` 을 함께 저장)
- 재료·레시피·추천: 기능 1 (`SALES_ORDERING_DATA_DIR`) — 282 데모는 `data/examples/282brunch/agent/sales_ordering/demo_1216`
- 적용 기록: `STORE_TWIN_STATE_DIR` (기본 `<기능 3 상태 폴더>/store_twin/applied.json`)
- 시간대별 데이터가 없는 매장(치킨집 예제)은 `no_data` 로 조용히 넘어간다.

## 예제·채점
- 이벤트: [`data/examples/282brunch/agent/store_twin/events.jsonl`](../../../../data/examples/282brunch/agent/store_twin/events.jsonl)
  (st282-004 결근 취소 → 근무표 원래대로·호출 취소 연락, st282-001 주방 결근 → 호출 승인, st282-002 같은 날 홀 결근 → 마감조 대타 공지 승인만, 주방이 병목이라 추가 손실 0원·발주 그대로, 재전송 → 중복)
- 정답지: [`data/examples/282brunch/eval/twin/answer_key.csv`](../../../../data/examples/282brunch/eval/twin/answer_key.csv) — `score_runs.py --set eval` 이 자동으로 읽는다
- 화면 데모 카드: `absence-to-order` (실행·승인 화면 '근무표' 묶음)

```bash
uv run restaurant-agent replay data/examples/282brunch/agent/store_twin/events.jsonl --auto-approve y
uv run restaurant-agent replay data/examples/282brunch/agent/store_twin/events.jsonl --auto-approve y \
  --profile data/examples/282brunch/agent/store_twin/owner_profile_no_call.json   # 개인화 비교 (아래 한계 참고)
uv run pytest tests/store_twin
```

## 알려진 한계
- 손님 수는 4주 평균, 처리량은 과거 상위값이라 **추정**이다. 그래서 손실을 범위(작은 쪽~큰 쪽)로 보여 준다. 같은 날 두 번째 결근은 이번 결근으로 늘어난 몫만 세므로, 첫 결근에서 덜 잃은 '잘 버팀'이 오히려 클 수 있어 순서를 가정하지 않는다.
- 직원 숙련도(senior/junior)는 처리량에 아직 반영하지 않는다 (모두 1명으로 셈).
- 후속 조치(followups)는 core 가 프로필을 넘겨주지 않아 설정 경로(`OWNER_PROFILE_PATH`)의 프로필을 읽는다.
  `replay --profile` 은 그 경로도 같은 프로필로 바꿔 주므로 프롬프트와 후속 조치가 같은 사장님 기준으로 판단한다.
  (웹 화면·자동 실행기는 원래부터 설정 경로 하나만 쓴다.)
- 뒤늦게 대타를 구한 경우(결근은 그대로, 빈 칸만 채워짐) 이벤트는 아직 없다. 지금은 결근 취소만 되돌린다.
- 같은 거래처·납품일에 이미 들어간 발주가 둘 이상이면 가장 늦게 넣은 것만 고친다.
- 호출 요청·발주서는 실제로 보내지 않고 파일(outbox, order_drafts)만 만든다.
- 같은 결근이라도 프로필에 따라 줄이는 품목이 다르다: 기본 282 프로필(품절 회피)은 손실 하한·여유분 10% 기준,
  무호출 프로필(보수적)은 보통 손실·여유분 5% 기준이라 기능 1 추천부터 달라진다
  (12/19 결근 예: 기본 프로필 햄 5→4, 무호출 프로필 식빵 8→6·케첩 1→0).

## 실제 모델 실행 기록 (2026-12-16, Claude Sonnet 5.5, 맥 — 발주 계산을 기능 1로 옮기기 전)
| 실행 | st282-001 | st282-002 | 재전송 | 채점 |
|---|---|---|---|---|
| A 기본 프로필 | 일용직 호출 승인 (72,000원, 발주 유지) | 마감조 대타 공지 승인, 손실 0원·발주 유지 | 중복 | 통과 |
| B 무호출 프로필 | 줄인 발주서 4건 승인 (약 25,890원) | 같음 | 중복 | 통과 |
