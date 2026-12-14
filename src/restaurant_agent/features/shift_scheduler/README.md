# 기능 3: 근무표 비서 (`shift_scheduler`)

담당: 경찬 · 브랜치: `feature/shift-scheduler`

## 목표
- 직원 요청(휴무, 근무 가능 시간 변경, 교대)을 받아 주간 근무표 초안을 자동으로 만들기
- 바쁜 날(이벤트, 매출 예측)에는 필요 인원을 늘려 배치
- 초안 검사: 인원 공백, 주간 근로시간 상한·휴게시간·연속 근무, 관리자 제약 위반
- 요청을 못 들어주면 이유와 대안(다른 날 휴무, 교대 후보) 제시

## 사장님(관리자)이 직접 하는 것
직원 평가, 근태 평가, 직원 간 불화 판단은 **사장님이 직접** 합니다.
에이전트는 그 결과를 배치 규칙으로만 받아서 따릅니다 (`manager_constraints.json`).

- 에이전트는 직원을 평가하거나 불화를 추정하지 않습니다.
- 제약 파일에는 "A와 B 같은 시간대 배치 금지"처럼 **규칙만** 적고, 이유는 적지 않습니다.
- 근무표나 공지문에 그 이유를 쓰지 않습니다 (직원에게 공개될 수 있음).

## 이벤트
| type | 언제 | 기대 행동 |
|------|------|-----------|
| `shift_scheduler.staff_request_submitted` | 직원이 요청을 넣었을 때 | 반영한 수정안 또는 반영 불가 사유와 대안 |
| `shift_scheduler.weekly_schedule_due` | 매주 근무표 작성 시점 | 다음 주 근무표 초안 + 검사 결과 |

## 도구 (`tools.py`)
| 도구 | 종류 | 상태 |
|------|------|------|
| `load_staff_roster` | 읽기 | TODO |
| `load_staff_requests` | 읽기 | TODO |
| `load_manager_constraints` | 읽기 (관리자 입력) | TODO |
| `load_current_schedule` | 읽기 | TODO |
| `estimate_staffing_needs` | 분석 | TODO |
| `generate_shift_draft` | 작성 | TODO |
| `validate_schedule` | 검사 | TODO |
| `publish_schedule` | 외부 영향 (승인 필요) | TODO |

## 데이터
`data/examples/shift_scheduler/` — `staff.csv`, `requests.jsonl`, `manager_constraints.json`, `events.jsonl` (모두 가상 데이터)

## 다른 기능과 연결
기능 2(이벤트)나 기능 1(매출 예측)이 내놓은 예상 수요 증감(%) → `estimate_staffing_needs(demand_adjustment_pct=...)`.
