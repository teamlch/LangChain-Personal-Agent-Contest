# 제출용 실행 기록

모두 실제 모델(`anthropic:claude-sonnet-5-5`)로 2026-12-17에 돌린 기록입니다. `01_demo_day.jsonl` 은 main 의 결과물 카드(ba53d65)가 들어간 코드로 다시 돌린 4번째 실행입니다. 매장·직원·매출은 합성 데이터(282브런치 공개정보를 뼈대로 만든 가상 매장)입니다.
한 줄 = 이벤트 1건. `tool_calls`(누가 어떤 도구를 어떤 입력으로 불렀는지), `approvals`(사장님 승인·거절과 한마디), `deliverables`(승인 후 만들어진 문자·공지), `occurred_at`(일이 일어난 시각)이 들어 있습니다. 화면의 '판단 기록'(`/trail`)이 같은 내용을 보여 줍니다.

## 요강 필수 네 종류가 어디 있나

| 종류 | 기록 | 장면 |
| --- | --- | --- |
| 행동 (acted) | `01_demo_day.jsonl` S2·S3·S5·S8, `05_demo_event_scout.jsonl` S1b, `06_server_egg_correction.jsonl` | 근무표 공지, 발주서 4건, 계란 160판 수정 발주, 결근 날 줄인 발주서 2건, 매장 앞 도로 공사 알림 |
| 침묵·보류 (no_action) | `01_demo_day.jsonl` S1, `benchmark/eval_event.jsonl` | 영업 끝난 뒤 축구 중계 → 아무것도 안 함. 멀리서 열리는 공연·클래식·휴무일 행사·이미 알린 일정 → 기록·알림 안 함 |
| 승인 거절 (rejected) | `01_demo_day.jsonl` S7 | 일용직 호출 거절 + "일용직은 부르지 마" 한마디 |
| 중복 (duplicate) | `01_demo_day.jsonl` S6 | 같은 발주 입력이 다시 옴 → 처리 안 함 |

## 파일

| 파일 | 내용 | 다시 만드는 명령 |
| --- | --- | --- |
| `01_demo_day.jsonl` | 심사위원용 8장면 (사장님의 열흘) | `uv run python scripts/demo_day.py data/examples/282brunch/demo_day/scenario.json --out runs/demo_day` |
| `demo_day_summary_run1~4.md` | 같은 8장면 4번 실행 요약. 4번 모두 8/8 기대대로 (run4 = `01_demo_day.jsonl`) | 위 명령 (상태 폴더를 비우고) |
| `02_profile_default_absence.jsonl` | 기본 사장님, 주방 결근 → 일용직 호출 요청 | 시나리오 S7 사건, 기본 프로필 |
| `03_profile_no_call_absence.jsonl` | 같은 결근, `owner_profile_no_call.json` → 발주 줄이기 | 같은 사건, `profile` 만 바꿈 |
| `04_owner_note_remembered.jsonl` | 같은 결근, 지난주 "일용직은 부르지 마" 기억 → 묻지 않고 발주 줄이기 | `data/private/owner_notes.json` 에 그 말이 있을 때 |
| `05_demo_event_scout.jsonl` | 데모 S1b: 구청 도로 공사 문자 → 영향 계산·캘린더 기록·알림 승인 (기능 2). 장면을 추가한 뒤 이 장면만 따로 돌린 기록 | `uv run python scripts/demo_day.py data/examples/282brunch/demo_day/scenario.json --only S1b --out runs/demo_day` |
| `06_server_egg_correction.jsonl` | 웹 서버(`restaurant-agent serve`)가 데모 타임라인의 '계란 160판 발주 입력'(12/16 15:50)을 12/18에 처리한 기록. 160→11판 수정 발주 승인 1건. 설명서 7쪽 대표 사례이자 판단 기록 화면에 보이는 건. 실행 모델은 기록에 남지 않음 | 서버를 켜고 `data/examples/demo_timeline.jsonl` 의 `tl-order-egg` 를 받은편지함으로 넣기 |
| `benchmark/eval_event.jsonl` | 기능 2 정답지 9건(+재전송 1) 실행 기록. 9건 모두 통과 | `data/examples/282brunch/eval/README.md` 의 event_scout 명령 + `uv run python scripts/score_runs.py runs/submitted/benchmark/eval_event.jsonl --key data/examples/282brunch/eval/event_scout/answer_key.csv` |
| `stress/` | 긴급 결근 조합 100건(직원·날짜·연락 시각·사장님 성향·'일용직 부르지 마')을 모델 없이 돌린 규칙 검사. 100/100 통과 (고치기 전 85/100) | `uv run python scripts/stress_absence.py --n 100 --out runs/submitted/stress` |
| `benchmark/` | 팀 정답지 전체 36건 실행 기록과 채점표 (34건 통과) | `docs/run_checklist.md` 4단계 + `uv run python scripts/score_runs.py runs/submitted/benchmark/` |

`benchmark/` 의 발주 실패 2건(so282-C3 오경보, xo-09 최소주문액)은 기능 1 담당에게 전달했습니다.
`05_demo_event_scout.jsonl` 과 `benchmark/eval_event.jsonl` 은 같은 날 `openai:gpt-6-luna`(진범 `.env` 설정)로 돌렸습니다. 나머지는 위 Sonnet 5.5 기록입니다.
기록 안 파일 경로는 실행한 컴퓨터 경로를 `runs/demo_state/` 로 바꿔 적었습니다.
