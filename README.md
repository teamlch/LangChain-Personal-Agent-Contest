# 사장님 비서 — 자영업 식당 사장님을 위한 개인화 에이전트

[2026 LangChain Personal Agent Hackathon](https://aifactory.space/ko/competitions/9326) 출품작.
LangChain **Deep Agents** 로 만든, 동네 식당 사장님 한 분을 위한 에이전트입니다.

> 사장님이 매번 묻지 않아도 매출·발주·주변 이벤트를 보고 지금 할 일을 알아차리고,
> 바로 쓸 수 있는 발주표나 준비 체크리스트까지 만들어 둡니다.

## 심사위원께: 5분 안에 확인하는 법

| 하고 싶은 것 | 방법 | 키 필요 |
| --- | --- | --- |
| 화면으로 한눈에 보기 | [`docs/demo/index.html`](docs/demo/index.html) 을 브라우저로 열기. 실제 실행 기록을 휴대폰 화면으로 재생 (9장면 + 1주일) | 없음 |
| 제출 숫자가 기록과 맞는지 | `uv sync && uv run python scripts/verify_submission.py` → 필수 기록 네 종류·재채점·키 노출·단위 테스트를 표로 출력 (약 40초) | 없음 |
| 에이전트를 직접 돌려 보기 | 아래 [실행](#실행)의 `scripts/demo_day.py` | 모델 키 |
| 설명서·예상 질문 | [`docs/submission/`](docs/submission/README.md) | 없음 |

| 결과 (가상 매장, `anthropic:claude-sonnet-5-5`) | 값 | 기록 |
| --- | --- | --- |
| 팀 정답지 재채점 | 37건 중 35건 통과 (잡아야 할 실수 14/15) | [`runs/submitted/benchmark/rerun_1217_night`](runs/submitted/benchmark/rerun_1217_night) |
| 사장님 1주일 연속 실행 | 이벤트 32건 → 승인 26번, 결과물 26개. 채점 21건 중 20건 통과 | [`runs/submitted/week`](runs/submitted/week/README.md) |
| 잡아낸 발주 실수 (1주일) | 약 177만 원 (계란 160판 오입력 등) | 같은 곳 |
| 사장님 손이 간 시간 (추정) | 손으로 약 405분 → 승인만 약 22분 | 같은 곳 |

## 기능

| # | 기능 | 담당 | 패키지 | 하는 일 |
|---|------|------|--------|---------|
| 1 | 매출·발주 비서 | 동혁 | [`features/sales_ordering`](src/restaurant_agent/features/sales_ordering) | 매출·발주 이력 분석 → 발주 추천 → 입력된 발주의 실수 확인 |
| 2 | 이벤트 탐색 비서 | 진범 | [`features/event_scout`](src/restaurant_agent/features/event_scout) | 웹 검색으로 국가대표 경기·지역 행사·SNS 화제 등 매출 영향 이벤트 탐지 및 알림 |
| 3 | 근무표 비서 | 경찬 | [`features/shift_scheduler`](src/restaurant_agent/features/shift_scheduler) | 직원 요청(휴무·교대)을 반영해 주간 근무표 초안 자동 작성·검사. 직원 평가·근태·불화 판단은 사장님이 직접 입력 |
| 1↔3 | 매장 트윈 (근무표↔발주 연결) | 경찬 | [`features/store_twin`](src/restaurant_agent/features/store_twin) | 긴급 결근으로 빈 칸이 생기면 30분 단위로 손님·일손을 비교해 놓칠 매출 계산 → 일용직 호출 vs 발주 줄이기 판단 후 승인 요청 |

## 구조

```
정기 일정(프로필 영업시간) ┐
받은편지함 runs/inbox.jsonl ┼─▶ 자동 실행기(서버 백그라운드) ─▶ 메인 Deep Agent (오케스트레이터)
이벤트 JSONL 재생(CLI)     ┘
                       ├─ 개입할 이유 없음 → [NO_ACTION] + 보류 사유
                       ├─ task → sales_ordering 서브에이전트 ─ 도구들 (발주 제출은 승인 필요)
                       ├─ task → event_scout   서브에이전트 ─ 도구들 (알림 발송은 승인 필요)
                       ├─ task → shift_scheduler 서브에이전트 ─ 도구들 (근무표 공지는 승인 필요)
                       └─ task → store_twin    서브에이전트 ─ 결근 날 일용직 호출 vs 발주 줄이기 (둘 다 승인 필요)
                     ─▶ 결과물 1개 + 근거   ─▶ runs/*.jsonl, LangSmith trace
```

```
src/restaurant_agent/
├── cli.py                 # 실행 진입점 (replay, features, calendar, store, serve)
├── core/                  # 공통 코어 — 모든 기능이 함께 씀 (변경은 별도 PR)
│   ├── agent.py           #   메인 Deep Agent 조립
│   ├── feature.py         #   Feature 인터페이스 + 자동 등록
│   ├── profile.py         #   사장님 프로필 (개인화)
│   ├── location.py        #   매장 위치 (가상 매장), 주변 경기장·공연장
│   ├── runner.py          #   이벤트 1건 실행 + 승인 대기/재개 (CLI·웹 공용)
│   ├── events.py          #   이벤트 모델, JSONL 재생, 중복 제거
│   ├── runlog.py          #   실행 기록 (제출용)
│   ├── trace.py           #   하위 에이전트까지 모든 도구 호출 기록 (콜백)
│   ├── calendar.py        #   공용 캘린더 (이벤트·수요 영향·변동 이력, ICS 내보내기)
│   ├── calendar_tools.py  #   모든 기능이 쓰는 캘린더 읽기 도구
│   └── config.py
├── web/api.py             # 사장님 화면용 API (FastAPI)
└── features/
    ├── sales_ordering/    # 기능 1 (__init__.py 의 FEATURE, tools.py, prompts.py)
    ├── event_scout/       # 기능 2
    ├── shift_scheduler/   # 기능 3
    └── store_twin/        # 기능 1↔3 연결 (긴급 결근 → 매출 영향 → 호출 또는 발주 줄이기)
web/                       # 사장님 화면 (Next.js + shadcn, 흑백) — web/README.md
data/examples/             # 예제 데이터 (가상) — 프로필, 기능별 events.jsonl, CSV
tests/                     # core/, 기능별 폴더
```

기능은 `features/<이름>/__init__.py` 에서 `FEATURE` 를 노출하면 **자동 등록**됩니다.
그래서 기능 브랜치들이 공통 파일을 건드리지 않고 각자 개발한 뒤 병합할 수 있습니다.

## 실행

Python 3.11+ 와 [uv](https://docs.astral.sh/uv/) 를 씁니다.

```bash
uv sync
```

```bash
cp .env.example .env
```

프로젝트 루트의 `.env` 에 키를 넣습니다 (git 에 올라가지 않음). 기본 모델은 `AGENT_MODEL=openai:gpt-6-luna` 이고,
이 값만 바꾸면 다른 모델로 교체됩니다 (예: `anthropic:claude-sonnet-5-5`).

```bash
uv run restaurant-agent features
```

```bash
uv run restaurant-agent replay data/examples/*/events.jsonl
```

282브런치(기본 프로필) 한 주를 재생하고 정답지로 채점하려면 (`.env` 의 `SHIFT_SCHEDULER_DATA_DIR` 가 282 폴더여야 함):

```bash
uv run restaurant-agent replay data/examples/282brunch/agent/*/events.jsonl --auto-approve y
```

```bash
uv run python scripts/score_runs.py runs/
```

심사위원용 3분 데모(사장님의 열흘 9장면: 침묵·동네 도로 공사 알림·근무표·발주·오타 잡기·중복·결근 거절+한마디·일주일 뒤 기억)는
장면마다 사장님 결정(승인·거절·거절하며 한마디)을 대본대로 넣어 재생합니다. 결과는 `runs/demo_day/summary.md`, 제출 기록은 [runs/submitted/](runs/submitted/README.md).

```bash
uv run python scripts/demo_day.py data/examples/282brunch/demo_day/scenario.json --out runs/demo_day
```

일부러 틀린 발주·휴무 겹침·품절·동네 일정 함정 같은 실패 사례 모음은 [data/examples/282brunch/eval/](data/examples/282brunch/eval/README.md),
비개발자용 단계별 실행 순서는 [docs/run_checklist.md](docs/run_checklist.md).

승인 요청이 나오면 터미널에서 `y/N` 으로 답합니다. 데모/테스트에서는 `--auto-approve y` 또는 `n`.
결과는 `runs/YYYYMMDD.jsonl` 에 이벤트당 한 줄(acted / no_action / rejected / duplicate)로 남고,
실행 기록의 `tool_calls` 에는 메인·하위 에이전트가 부른 모든 도구가 순서대로 (누가, 입력, 결과 요약, 승인·거절) 남고, 화면의 실행 기록에서 펼쳐 볼 수 있습니다. LangSmith 없이도 근거를 따라갈 수 있습니다.
`LANGSMITH_TRACING=true` 이고 `LANGSMITH_API_KEY` 가 있으면 LangSmith 에도 trace 가 남습니다 (선택).

### 사장님 화면 (웹)

Node 20+ 가 필요합니다. API 와 화면을 각각 띄웁니다. 자세한 건 [web/README.md](web/README.md).

```bash
uv run restaurant-agent serve
```

```bash
cd web && npm install && npm run dev
```

http://localhost:3000 에서 대시보드·캘린더·승인·매장 위치 설정을 볼 수 있습니다.

#### 자동 실행 (사장님이 시키지 않아도)

API 서버가 켜져 있으면 자동 실행기([`web/autopilot.py`](src/restaurant_agent/web/autopilot.py))가 백그라운드에서 돕니다.
사장님은 버튼으로 에이전트를 부르지 않고, 밖으로 나가는 일(알림·발주·근무표 공지)만 승인·거절합니다.

- **정기 일정** ([`core/schedule.py`](src/restaurant_agent/core/schedule.py)): 프로필의 영업시간·정기 휴무로 정합니다.
  282브런치는 영업일 07:00 아침 동네 일정 점검, 14:40 마감 후 매출 정리·발주 추천, 목요일 10:00 다음 주 근무표.
- **받은편지함** `runs/inbox.jsonl`: 바깥에서 생긴 일(손님 제보, 직원 요청, 발주 입력)을 한 줄씩 붙이면 몇 초 안에 처리합니다.
  POS·직원 앱 연동 자리이며, 화면의 데모 카드('이 일이 일어나게 하기')도 여기로 넣습니다. 같은 id 는 '중복'으로만 기록합니다.
- **빨리감기 데모**: 대시보드의 '빨리감기 데모'는 282브런치의 이틀(12/16~17)을 가상 시계로 흘려보냅니다
  (정기 일정 + [`data/examples/demo_timeline.jsonl`](data/examples/demo_timeline.jsonl) 의 바깥 일).
- 대시보드에서 끄고 켤 수 있고(상태는 `runs/autopilot.json`), 서버 시작 때부터 끄려면 `.env` 에 `AUTOPILOT=off`.
- **승인 후 결과물**: 승인해서 실행된 일은 실행 기록의 `deliverables` 에 '바로 보낼 수 있는 것'으로 남습니다
  ([`core/deliverable.py`](src/restaurant_agent/core/deliverable.py)): 사장님 알림, 거래처에 보낼 발주 문자, 직원 단톡방 공지문.
  아직 자동 발송 연동 전이라 화면(실행·승인)의 결과물 카드에서 복사해 보냅니다.
- **재시작해도 승인 대기 유지**: 대화 상태는 `runs/checkpoints.pkl`, 승인 대기 목록은 `runs/pending_runs.json` 에 남아,
  서버를 다시 켜도 같은 승인 요청을 이어서 처리합니다 (끝난 실행은 지움).

테스트 (API 키 불필요):

```bash
uv run pytest
```

## 대회 요구사항 대응표

| 요구사항 | 위치 |
|----------|------|
| 사용자(대상·목표·선호) | `core/profile.py`, `data/examples/owner_profile.json` (282브런치), 비교용 `owner_profile_chicken.json` |
| 입력 이벤트 1개 이상 | 자동 실행: 정기 일정 `core/schedule.py` + 받은편지함 `web/autopilot.py`, 로컬 재생: `core/events.py`, `data/examples/*/events.jsonl` |
| 핵심 판단에 Deep Agents, 읽기 도구 1개 이상 | `core/agent.py`, 각 기능 `tools.py` |
| 바로 쓸 수 있는 결과물 1개 | 오케스트레이터 프롬프트 (발주표 / 준비 체크리스트) |
| 개입할 이유 없으면 아무것도 안 함, 외부 영향은 승인 후 | `[NO_ACTION]`, `Feature.approval_required` |
| 입력·근거·도구 호출·최종 행동 추적 | `core/trace.py` + `core/runlog.py` (하위 에이전트 도구 호출 포함), 화면 '판단 기록'(`/trail`), 선택: LangSmith |

제출물 체크리스트와 팀 작업 방식은 [CONTRIBUTING.md](CONTRIBUTING.md) 참고.
