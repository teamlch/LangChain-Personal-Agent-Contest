# 기능 3: 근무표 비서 (`shift_scheduler`)

담당: 경찬 · 브랜치: `feature/shift-scheduler`

## 목표
- 직원 요청(휴무, 근무 가능 시간 변경, 교대)을 받아 주간 근무표 초안을 자동으로 만들기
- 바쁜 날(이벤트, 매출 예측)에는 필요 인원을 늘려 배치
- 초안 검사: 인원 공백, 주간 근로시간 상한·휴게시간·연속 근무, 관리자 제약 위반
- 요청을 못 들어주면 이유와 대안(다른 날 휴무, 교대 후보) 제시

## 구조
| 파일 | 역할 |
|------|------|
| `tools.py` | LLM 이 부르는 도구 9개 (얇은 래퍼) |
| `engine.py` | 필요 인원 추정 · 초안 배정 · 검사. LLM 없이 결정적으로 동작 |
| `data.py` | 데이터 폴더 읽기, 초안·공지 상태 저장 |
| `prompts.py` | 이벤트별 처리 순서, 출력 형식, 관리자 영역 규칙 |

계산은 엔진이 하고 LLM 은 결과를 읽고 설명·제안만 합니다. 그래서 같은 입력이면 같은 근무표가
나오고, 도구 단위 테스트로 검증할 수 있습니다.

## 사장님(관리자)이 직접 하는 것
직원 평가, 근태 평가, 직원 간 불화 판단은 **사장님이 직접** 합니다.
에이전트는 그 결과를 배치 규칙으로만 받아서 따릅니다 (`manager_constraints.json`).

- 에이전트는 직원을 평가하거나 불화를 추정하지 않습니다.
- 제약 파일에는 "A와 B 같은 시간대 배치 금지"처럼 **규칙만** 적고, 이유는 적지 않습니다.
- 근무표나 공지문에 그 이유를 쓰지 않습니다 (직원에게 공개될 수 있음).

## 이벤트
| type | 언제 | 기대 행동 |
|------|------|-----------|
| `shift_scheduler.staff_request_submitted` | 직원이 요청을 넣었을 때 | 반영한 수정안(바뀐 칸만) + 공지 승인 요청, 또는 반영 불가 사유와 대안. 이미 반영된 요청이면 "변경 없음" |
| `shift_scheduler.weekly_schedule_due` | 매주 근무표 작성 시점 | 다음 주 근무표 초안 + 검사 결과 + 공지 승인 요청 |
| `shift_scheduler.urgent_absence` | 공지 뒤 직원이 당일·전날 갑자기 못 나올 때 `{staff_id, date, shift_id?, reason?, reported_at}` | 그 칸만 대타 → 바뀐 사람(빠진 직원+대타)에게만 공지 승인 요청. 대타 없으면 공백·호출 비용·사장님 직접 근무 안 보고(공지 없음). 같은 직원·날짜 재전송은 중복 |
| `shift_scheduler.absence_cancelled` | 긴급 휴무를 낸 직원이 결국 나올 수 있다고 다시 연락 `{staff_id, date, reported_at}` | 대타 공지 전이면 원래 근무표대로(공지 없음), 이미 대타 공지했으면 그대로 두고 사장님 판단. 결근 때문에 줄인 발주가 있으면 되돌릴지 승인 요청(매장 트윈) |
| `shift_scheduler.demand_change` | 사장님이 승인한 동네 일정을 기능 2가 넘김 `{date, delivery_pct, dine_in_pct, total_pct, event_title}` | `check_event_staffing` 으로 그날 인원 점검: 모자란 칸(이 일정 때문/원래 빈 칸)·호출 비용 보고, 근무표는 안 바꿈. 근무표 전이면 초안 때 늘릴 칸 안내 |

예제 `events.jsonl` 7건: 휴무 반영, 교대 반영, 중복 이벤트, 이미 반영된 요청, 대타 없는 휴무(대안 제시),
연말 주간 근무표(가능 시간 변경 + 수요 +50%), 연소자 야간 교대(반영 불가).

## 도구 (`tools.py`)
| 도구 | 종류 | 하는 일 |
|------|------|---------|
| `load_staff_roster` | 읽기 | 역할·숙련도·고용 형태·최소/최대 시간·가능 시간·연소자 여부 |
| `load_staff_requests` | 읽기 | 주간 요청 (pending / applied / rejected / all) |
| `get_staff_request` | 읽기 | 요청 ID 하나 + 해당 주 월요일 |
| `load_manager_constraints` | 읽기 (관리자 입력) | 근무조, 기본 필요 인원, do_not_pair, 숙련자 조건, 개인 상한 |
| `load_current_schedule` | 읽기 | 공지된 근무표 (표 + 직원별) |
| `estimate_staffing_needs` | 분석 | 기본 인원 × (1 + 수요 예측% + 이벤트%) |
| `generate_shift_draft` | 작성 | 초안. `keep_existing=True` 면 공지본에서 필요한 칸만 변경. `as_of` 로 그 시각까지 접수된 요청만 |
| `validate_schedule` | 검사 | 공백·숙련자·주 52시간·개인 상한·연소자·휴무·가능 시간·7일 연속·관리자 제약·미반영 요청, 예상 인건비(주휴 포함) |
| `handle_urgent_absence` | 작성 | 공지된 근무표에서 그 직원의 그날(또는 그 근무조) 칸만 대타. 한 사람이 전부 → 칸마다 따로 → 겸직 순. 대타 요청 문장·바뀐 사람용 공지문 준비. 처리 기록으로 중복 방지 (기록에 못 채운 칸 `gaps` 도 남겨 [매장 트윈](../store_twin/README.md)이 놓칠 매출·발주 영향을 계산). 빈 칸이 남으면 결과에 `sales_impact` 요약을 붙임 |
| `cancel_urgent_absence` | 작성 | 긴급 휴무 취소: 기록을 cancelled 로, 대타 공지 전이면 restored, 공지 후면 cover_kept. `twin_effects` 에 되돌릴 일 |
| `check_event_staffing` | 조회 | 그날 손님 증감(주방=매출 합계, 홀=내방)으로 칸별 필요 인원을 다시 세어 공지된 근무표(또는 초안)와 비교. short / surplus / enough / no_schedule / closed |
| `publish_schedule` | 외부 영향 (승인 필요) | error 있으면 차단. 공지본 저장, 요청 상태 applied/rejected, 공지문 생성 |

### 공지 승인 보장 (`pending_publish`, core `Feature.followups`)
모델이 초안·검사까지만 하고 `publish_schedule` 을 부르지 않은 채 끝나도, 실행이 끝나면 코드가 이번 실행에서 만든 초안을 확인해
**검사에 error 가 없으면 공지 승인 요청을 대신 띄웁니다** (주마다 마지막 초안 1건). 승인 화면 설명에 인원 공백·호출 제안 비용·
반영 못 한 요청 수를 같이 적어 사장님이 판단합니다.
- error 가 있으면 공지하지 않습니다 (모델이 고칠 점을 보고).
- 공지된 근무표와 바뀐 칸이 없으면 묻지 않습니다 (예: 반영 못 한 요청뿐인 경우).
- 사장님이 거절하면 초안은 남고 실행 기록에 거절(미공지)로 남습니다. 같은 실행에서 이미 거절한 공지는 다시 묻지 않습니다.

### 배정 순서
1. 법정 기준·관리자 제약을 어기는 후보는 제외 (주 52시간, 연소자 1일 7시간·주 35시간·22시 이후, 7일 연속, do_not_pair)
2. 휴무 요청·근무 가능 시간 밖 제외
3. 숙련자가 필요한 칸(주방 숙련자 1명, 마감조 숙련자)은 숙련자 우선
4. 희망 최소시간 대비 부족 비율이 큰 사람 우선 (채우려고 근무를 더 붙이지는 않음)
5. 운영 방침 점수가 낮은 사람 우선: 같은 날 이어 붙이기, 상한 대비 누적시간(공정성),
   직원 선호(오픈·마감·주말·기피 포지션, 최근 만족도가 낮을수록 더 무겁게), 최근 주말 근무 횟수,
   궁합 점수, 계약 15시간 미만 직원의 15시간 넘김(주휴수당). 가중치는 `policy_weights`
6. 본래 역할로 못 채우면 겸직(`secondary_roles`, 예: 카운터 가능한 주방 직원)으로 채움.
   같은 근무조의 겸직 가능자를 옮기고 그 자리를 다른 직원으로 메우는 맞교환도 시도
7. 남은 공백은 `call_suggestions`: 일용직 호출(예상 비용, `on_call`)과 본인 동의 시 가능한 직원

휴무 요청으로 빈 자리를 아무도 못 채우면 휴무를 반영하지 않고 `unmet_requests` 에 이유와 대안 날짜를 넣습니다.
단, 사장님이 이미 승인한 휴무(`"owner_approved": true`)는 그대로 반영하고 인원 공백 경고만 냅니다.
교대는 바꾼 뒤에도 모든 조건을 지키는지 확인하고, 안 되면 대타 후보를 돌려줍니다.

## 데이터
기본 폴더 `data/examples/shift_scheduler/` (가상 데이터). 다른 매장 데이터는
`SHIFT_SCHEDULER_DATA_DIR` 로 폴더를 바꾸면 됩니다 (실매장 데이터는 `data/private/` 에, 커밋 금지).

| 파일 | 내용 |
|------|------|
| `staff.csv` | `staff_id,name,role,skill_level,employment,min_weekly_hours,max_weekly_hours,usual_availability,hourly_wage,is_minor`, (선택) `secondary_roles`. `max_weekly_hours` = 계약 주당시간(넘지 않는 상한), `min_weekly_hours` = 직원이 바라는 최소 시간(배정 우선순위용, 보장 아님). 가능 시간 예: `월-금,일 17:00-24:00; 토 15:00-22:00` |
| `staff_preferences.csv` | (선택) `staff_id,open_shift,close_shift,weekend`(선호/가능/불가)`,avoid_roles,max_consecutive_pref,recent_satisfaction` |
| `fairness_history.csv` | (선택) `staff_id,weekend_shifts,open_shifts,close_shifts` 최근 근무 횟수 |
| `requests.jsonl` | `day_off`(date) / `swap`(date, with_staff_id) / `availability_change`(effective_from, effective_to, new_availability). status, submitted_at, (선택) owner_approved |
| `manager_constraints.json` | `shifts`, `base_staffing`(weekday/weekend × 근무조 × 역할), `holiday_dates`, `do_not_pair`, `min_senior_per_shift`, `closing_shift_requires`, `weekly_hour_caps`, `max_consecutive_days`, (선택) `policy_weights`, `pair_scores`, `on_call` |
| `demand_forecast.csv` | (선택) `date,adjustment_pct,reason` |
| `schedules/<월요일>.json` | 이미 공지된 근무표 |

초안·공지 결과는 `runs/shift_scheduler/` 에 쌓입니다 (`SHIFT_SCHEDULER_STATE_DIR` 로 변경, git 무시).
예제 데이터 파일은 고치지 않으므로 재생을 처음부터 다시 하려면 이 폴더를 지우면 됩니다.

## 다른 기능과 연결
기능 2(이벤트)나 기능 1(매출 예측)이 내놓은 예상 수요 증감(%) → `estimate_staffing_needs(demand_adjustment_pct=...)`,
`generate_shift_draft(demand_adjustment_pct=...)`.

## 알려진 한계
- 그리디 배정이라 전역 최적은 아닙니다 (겸직·맞교환 단계로 줄였지만 더 나은 해가 있을 수 있음). 필요하면 OR-Tools 로 교체.
- 노동 기준은 근로기준법 일반 원칙만 반영합니다. 5인 미만 사업장 예외, 연장·야간 가산수당은 계산하지 않습니다. 실제 적용 전 노무사 확인이 필요합니다.
- 긴급 휴무 대타는 법정·계약·가능 시간을 지키는 후보 중 점수로 1명을 고를 뿐, 실제 연락·수락 여부는 사장님이 확인해야 합니다.
- 공지는 파일(`runs/shift_scheduler/outbox/`)로만 남깁니다. 단톡방·문자 연동은 아직 없습니다.
