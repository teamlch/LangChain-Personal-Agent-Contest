# 팀 작업 가이드

## 브랜치

원격에는 `main` 만 있습니다. 기능 브랜치는 각자 `main` 에서 따서 씁니다 (아래 이름 권장).

| 브랜치 | 담당 | 건드리는 곳 |
|--------|------|-------------|
| `main` | 공동 | 항상 실행 가능한 상태. 직접 push 하지 않고 PR 로만 병합 |
| `feature/sales-ordering` | 동혁 (기능 1) | `src/restaurant_agent/features/sales_ordering/`, `tests/sales_ordering/`, `data/examples/sales_ordering/` |
| `feature/event-scout` | 진범 (기능 2) | `src/restaurant_agent/features/event_scout/`, `tests/event_scout/`, `data/examples/event_scout/` |
| `feature/shift-scheduler` | 경찬 (기능 3) | `src/restaurant_agent/features/shift_scheduler/`, `tests/shift_scheduler/`, `data/examples/shift_scheduler/` |
| `chore/core-<내용>` | 누구나 | `core/`, `cli.py`, `pyproject.toml` 등 공통 부분 — 작게 나눠서 빨리 병합 |

**규칙: 기능 브랜치에서는 자기 기능 폴더만 수정합니다.** 공통 코어를 바꿔야 하면
`chore/core-*` 브랜치로 따로 PR 을 올리고, 병합되면 기능 브랜치에 `main` 을 rebase/merge 합니다.
이렇게 하면 기능 브랜치끼리 서로 충돌하지 않습니다.

## 시작하기

```bash
git switch main && git pull
```

```bash
git switch -c feature/sales-ordering   # 자기 기능 브랜치 이름으로
```

```bash
git push -u origin feature/sales-ordering
```

```bash
uv sync
```

```bash
uv run pytest
```

## 기능 개발 방법

1. `tools.py` 의 스텁 도구를 하나씩 구현합니다. **docstring 은 LLM 이 보는 도구 설명**이니
   실제 동작에 맞게 고칩니다. 도구를 추가하면 `TOOLS` 목록에 넣습니다.
2. 외부에 영향을 주는 도구(발주 전송, 알림 발송 등)는 `APPROVAL_REQUIRED` 에 이름을 넣습니다.
   실행 직전에 사장님 승인을 받게 됩니다.
3. `prompts.py` 에 판단 기준과 출력 형식을 구체화합니다. 프로필(`OwnerProfile`)을 꼭 반영하세요
   (평가: 프로필을 바꾸면 행동이 달라져야 함).
4. 이벤트 type 은 `<기능이름>.<동작>` 형식으로 하고, 예제는 자기 기능의
   `data/examples/<기능>/events.jsonl` 에 추가합니다.
5. 테스트는 `tests/<기능>/` 에. 모델 호출 없이 도구 단위로 검증하는 것을 우선합니다.

### 꼭 해야 할 후속 조치: `Feature(followups=...)`

모델이 깜빡하거나 망설이면 안 되는 일(예: 새 일정 알림, 발주 마감 전 확인 요청)은 프롬프트에만 맡기지 말고
`followups` 로 보장합니다. 실행이 끝나면 core 러너가 `followups(실행 시작 시각)` 을 불러, 돌려준
`Followup(name, args, description, execute)` 마다 사장님 승인을 받고 승인되면 `execute()` 합니다.
CLI·화면의 승인 흐름과 실행 기록은 그대로 따라옵니다.
사장님이 거절했을 때 대신 물을 일이 있으면 `Followup(..., fallback=lambda: [대안 Followup])` 으로 넘깁니다
(예: 일용직 호출 거절 → 줄인 발주서). 실행 중 모델이 올린 같은 도구를 거절한 경우에도 대안으로 바꿔 묻습니다. 예: `features/event_scout/tools.py` 의 `pending_alerts`.

### 매장 위치 (`core/location.py`) — 가상 매장

데모 매장은 가상이라 위치를 바꿔 시연합니다. 위치가 필요하면 직접 파싱하지 말고 프로필에서 읽으세요.

- `profile.location()` → 시·구·동(`city`, `district`, `neighborhood`)과 `nearby_venues`(주변 경기장·공연장)
  - 주변 행사장은 내장 목록(`VENUES`)에서 같은 구의 것을 자동으로 붙이고, 프로필
    `preferences.nearby_venues` 에 적은 것을 앞에 둡니다.
- 위치 바꾸기
  - 화면의 **매장 설정** 또는 `uv run restaurant-agent store set-location "부산 연제구 거제동"` (`--venue` 로 추가)
    → `data/private/store_location.json` 에 저장 (git 제외). 공용 예제 프로필은 고치지 않습니다.
  - 되돌리기: `uv run restaurant-agent store reset-location`
  - `.env` 의 `STORE_REGION` 이 있으면 그게 가장 우선 (우선순위: STORE_REGION > 로컬 파일 > 프로필)
  - 확인: `uv run restaurant-agent store show`

### 기능 간 연결: 공용 캘린더 (`core/calendar.py`)

매출에 영향을 줄 일정(경기, 축제, 공휴일, SNS 화제, 지역 변동)은 공용 캘린더 하나에 모읍니다.
기능 2가 쓰고, 다른 기능은 읽기만 합니다.

- 에이전트 도구로 읽기: 자기 `tools.py` 의 `TOOLS` 에 `*CALENDAR_READ_TOOLS` 를 추가
  (`from restaurant_agent.core.calendar_tools import CALENDAR_READ_TOOLS`)
  - `get_calendar_events(start_date, end_date, min_impact_pct, categories)`
  - `get_daily_demand_adjustment(start_date, end_date)` → 날짜별 예상 증감(%):
    `total`(매출 합계 → 발주량), `delivery`(배달 → 주방·배달 인력), `dine_in`(내방 → 홀 인력·좌석)
- 영향이 작은 행사는 기록하지 않습니다. **캘린더에 없는 날 = 평시**로 보면 됩니다.
- 코드에서 읽기: `get_store().daily_channel_adjustment(date)` / `get_store().query(...)`
- 개발할 때는 예제 캘린더를 쓰면 됩니다: `.env` 에 `CALENDAR_PATH=data/examples/calendar_events.json`
- 확인: `uv run restaurant-agent calendar list`, 휴대폰 캘린더용 `uv run restaurant-agent calendar export`

- 기능 2가 찾은 이벤트의 예상 수요 증감(%) → 기능 1 `recommend_order(demand_adjustment_pct=...)`,
  기능 3 `estimate_staffing_needs(demand_adjustment_pct=...)`.
- 연결은 메인 오케스트레이터가 task 로 서브에이전트들을 차례로 부르는 방식으로 합니다.
  필요하면 병합 후 `chore/core-*` 에서 오케스트레이터 프롬프트를 다듬습니다.

## 품질 게이트 (checkpoints / lint / program-gate)

팀이 같이 지키는 세 축입니다. 에이전트·사람도 동일합니다.

### Checkpoints

검증 가능한 단위마다 증거를 남깁니다. “컴파일됐다”만으로는 끝내지 않습니다.

- 도구·흐름 변경 → `tests/<기능>/` 테스트, 또는 `runs/` 재생 결과
- 승인·공지 경로 → 승인 interrupt / deliverable 종류까지 단언
- 다음 사람이 같은 명령으로 재현할 수 있어야 함

### Lint

```bash
./scripts/lint.sh          # Python: ruff check
./scripts/lint.sh --web    # web/ 를 건드렸으면 eslint + tsc 추가
```

### Program-gate

머지·제출 전 한 번에 돌립니다.

```bash
./scripts/program_gate.sh       # lint + pytest
./scripts/program_gate.sh --full  # + web lint/tsc/build (화면 작업·제출 직전)
```

CI 도 이 스크립트와 같은 검사를 돌립니다. 게이트를 건너뛰지 말고 고칩니다.

## PR 체크리스트

- [ ] `./scripts/program_gate.sh` 통과 (web 변경 시 `--full`)
- [ ] 자기 기능 폴더 밖을 건드렸다면 이유를 PR 설명에 적음
- [ ] API 키, 실제 매장 데이터는 커밋하지 않음 (`.env`, `data/private/` 는 무시됨)

## 제출물 체크리스트 (마감 2026-12-21 20:00 KST)

- [ ] 10쪽 설명서: 작품명, 팀명, 해결하는 문제와 사용 전후
- [ ] 3분 이내 영상: 사용자와 문제, 정상 작동, 중복·정정·거절 중 한 장면, 결과
- [ ] 저장소 고정 커밋, README, 예제 데이터, 실행 방법
- [ ] 핵심 실행 기록 5건 이상 → `runs/submitted/` (행동 / 침묵·보류 / 승인 거절 사례 포함)
- [ ] Deep Agents 가 수행한 단계, 기존 자산과 새로 구현한 범위, 알려진 한계
