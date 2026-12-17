# 실패 사례 모음 (eval)

에이전트가 **틀리기 쉬운 상황**만 모은 시험지입니다. 정답지(`answer_key.csv`)가 함께 있어
`scripts/score_runs.py` 가 자동으로 채점합니다. 모두 합성 데이터입니다.

| 폴더 | 이벤트 | 담긴 상황 |
| --- | --- | --- |
| `sales/` | 10줄(9건 + 재전송 1) | 단위 착오, 주문 마감 지남, 배송 요일 아님, 최소주문액 미달, 품절 임박, 정정 발주, 많지만 정상(오경보 함정), 단가 소폭 하락, 정상 정기 발주, 중복 재전송 |
| `shift/` | 6줄(5건 + 재전송 1) | 휴무 겹침 접수, 불가능한 교대(연소자 평일), 취소된 요청, 지난 날짜 사후 신청, 휴무 겹침으로 생긴 토요일 홀 공백, 중복 재전송 |
| `event_scout/` | 10줄(9건 + 재전송 1) | 영업 끝난 뒤 중계, 멀리서 열리는 공연, 클래식(평시), 동네 행사 공식 공지, 이미 알린 일정의 재제보, 일정 연기(변동), 매장 앞 도로 공사, 휴무일 행사, 근거 없는 소문, 중복 재전송 |

## 기대 결과 종류 (answer_key.csv 의 `기대`)

| 값 | 뜻 | 채점 기준 |
| --- | --- | --- |
| `flag` | 잡아내야 함 | 개입(acted/rejected)하고 답변·도구 입력에 `단서` 중 하나 |
| `quiet` | 조용해야 함 (침묵·보류) | 승인 요청을 만들지 않음. 만들면 오경보 |
| `approve` | 결과물 + 승인 요청 | 승인 요청이 1번 이상 (사장님이 거절해도 통과) |
| `dup` | 같은 id 재전송 | `duplicate` 기록이 있어야 함 |

## 실행

```bash
uv run restaurant-agent replay data/examples/282brunch/eval/sales/events.jsonl --auto-approve y
```

```bash
SHIFT_SCHEDULER_DATA_DIR=data/examples/282brunch/eval/shift SHIFT_SCHEDULER_STATE_DIR=runs/shift_eval uv run restaurant-agent replay data/examples/282brunch/eval/shift/events.jsonl --auto-approve n
```

```bash
AGENT_TODAY=2026-12-17 CALENDAR_PATH=runs/event_eval/calendar.json uv run restaurant-agent replay data/examples/282brunch/eval/event_scout/events.jsonl --auto-approve y
```

```bash
uv run python scripts/score_runs.py runs/ --set eval
```

- `event_scout/` 는 오늘을 12/17(목)로 고정해 돌립니다. 공식 공지가 붙은 제보(`payload.notice`)는 검색 없이 원문으로 확인하므로 검색 키가 없어도 같은 결과가 나옵니다. 근거 없는 소문(xe-05, xe-09)만 검색을 시도합니다. 캘린더는 `CALENDAR_PATH` 로 따로 둬서 데모 캘린더를 건드리지 않습니다.
- `shift/` 는 282 근무표 데이터 복사본에 실패 사례용 요청 6건(`X-S1a`~`X-S5`)을 더한 폴더입니다. 원본 `agent/shift_scheduler/` 는 그대로라 기존 정답지가 바뀌지 않습니다.
- `sales/` 정답은 `04_purchase_orders.csv`(품목별 평소 수량), `04_suppliers.csv`(마감·배송 요일·최소주문액) 기준입니다. 기능 1 도구가 구현돼야 의미 있는 점수가 나옵니다.
- 시나리오를 더하려면 `events.jsonl` 에 줄을 넣고 `answer_key.csv` 에 같은 `event_id` 로 정답 한 줄을 넣으면 됩니다(테스트가 둘이 맞는지 확인).
