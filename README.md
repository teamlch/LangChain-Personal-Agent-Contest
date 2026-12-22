# 사장님 비서

동네 식당 사장님 한 분을 위한 AI 비서입니다.
[2026 LangChain Personal Agent Hackathon](https://aifactory.space/ko/competitions/9326) 출품작이고, 팀 **미스터초밥왕**(진범, 동혁, 경찬)이 만들었습니다.

> 사장님이 매번 묻지 않아도 비서가 할 일을 먼저 알아차리고, 거래처에 보낼 발주 문자나 직원 공지문까지 준비해 둡니다.
> 사장님은 승인이나 거절만 하면 됩니다.

![판단 기록 화면: 들어온 일, 비서가 본 것, 비서 판단, 사장님 결정, 밖으로 나간 것](docs/submission/설명서_10쪽/trail.jpg)

## 어떤 문제를 푸나

직원 10명과 브런치 가게를 하는 사장님은 오후 2시 30분에 문을 닫은 뒤에도 일이 많습니다.
내일 쓸 재료를 주문하고, 다음 주 근무표를 짜고, 갑자기 못 나오는 직원이 생기면 대타를 찾습니다.
바쁘다 보니 계란 16판을 160판으로 잘못 넣기도 하고, 가게 앞 도로 공사를 모르고 문을 열기도 합니다.

## 비서가 하는 일

| 일 | 비서가 하는 일 | 사장님이 받는 것 |
| --- | --- | --- |
| 마감 뒤 발주 | 판매량과 남은 재료를 보고 내일 주문할 양을 계산 | 거래처별 발주 문자 |
| 발주 실수 | 입력한 발주를 평소와 비교해 이상한 수량, 중복, 빠진 품목을 찾음 | 고친 발주서 |
| 동네 일정 | 근처 행사, 공연, 경기, 도로 공사를 보고 손님이 늘지 줄지 계산 | 사장님 알림 |
| 근무표 | 휴무 요청과 계약 시간을 맞춰 다음 주 근무표를 짬 | 직원 단톡방 공지문 |
| 직원 결근 | 대타를 찾고, 없으면 놓칠 매출과 일용직 비용을 비교 | 일용직 호출 또는 줄인 발주서 |

기능끼리도 이어집니다. 동네 행사로 손님이 늘 것 같으면 그날 발주와 근무 인원을 다시 봅니다. 대타를 못 구한 날은 그만큼 발주를 줄입니다.

## 사장님은 고르기만 합니다

- **알아서 움직입니다.** 정해진 시각(아침 일정 점검, 마감 뒤 발주, 목요일 근무표)과 들어온 소식(발주 입력, 결근 연락, 손님 제보)에 맞춰 비서가 스스로 일을 시작합니다.
- **필요 없으면 조용합니다.** 영업이 끝난 밤의 축구 중계나 다른 지역 공연처럼 가게와 상관없는 일에는 사장님을 부르지 않습니다. 같은 일이 두 번 들어와도 한 번만 처리합니다.
- **밖으로 나가는 일은 허락을 받습니다.** 발주, 발주 수정, 근무표 공지, 사장님 알림, 일용직 호출 등 7가지는 사장님이 승인하기 전에는 실행되지 않습니다.
- **한 번 하신 말은 기억합니다.** 거절하면서 "일용직은 부르지 마"라고 남기면, 다음부터는 일용직 이야기를 꺼내지 않고 다른 방법을 제안합니다.
- **한 일은 모두 남깁니다.** 무엇이 들어왔고, 무엇을 봤고, 사장님이 무엇을 결정했는지 화면의 '판단 기록'에서 볼 수 있습니다.

## 결과

예시 매장은 성남 구미동 「282브런치&샐러드」입니다. 매장, 직원, 매출은 공개 정보를 바탕으로 만든 가상 데이터입니다.

| 확인한 것 | 결과 | 기록 |
| --- | --- | --- |
| 팀이 답을 미리 정해 둔 문제 | 37문제 중 35문제 정답 (일부러 넣은 실수 15개 중 14개를 찾음) | [`benchmark/rerun_1217_night`](runs/submitted/benchmark/rerun_1217_night) |
| 동네 일정 문제 | 9문제 모두 정답 | [`benchmark/eval_event.jsonl`](runs/submitted/benchmark/eval_event.jsonl) |
| 사장님의 1주일을 이어서 맡기기 | 들어온 일 32건. 답을 정해 둔 21건 중 20건 정답 | [`week`](runs/submitted/week/README.md) |
| 1주일 동안 찾아낸 주문 실수 | 주문 금액으로 약 177만 원어치 (계란 160판 오타 등) | 같은 곳 |
| 결근 상황 100가지 (AI 없이 계산 프로그램만) | 모두 통과 | [`stress`](runs/submitted/stress/stress_report.md) |

실행 기록은 대부분 Claude Sonnet 5.5로, 동네 일정 일부는 GPT로 만들었습니다. 사장님이 아낀 시간(손으로 약 375분 → 비서와 약 22분)은 추정치입니다.

## 심사위원께: 빠르게 확인하기

| 하고 싶은 것 | 방법 | AI 키 |
| --- | --- | --- |
| 짧게 훑어보기 | [기능 소개 5쪽](docs/submission/기능소개/사장님비서_기능소개.pdf) | 필요 없음 |
| 작품을 자세히 이해하기 | [설명서 10쪽](docs/submission/설명서_10쪽/사장님비서_설명서.pdf) | 필요 없음 |
| 제출한 숫자가 기록과 맞는지 보기 | `uv sync && uv run python scripts/verify_submission.py` (약 40초) | 필요 없음 |
| 실제 실행 기록 보기 | [`runs/submitted/`](runs/submitted/README.md): 165건 가운데 핵심 장면을 기능마다 4개씩 표로 정리. 행동, 조용히 있음, 거절, 중복이 모두 있음 | 필요 없음 |
| 비서를 직접 돌려 보기 | 아래 [직접 실행하기](#직접-실행하기) | 필요 |

`verify_submission.py`는 네 종류의 기록(행동, 조용히 있음, 거절, 중복)이 다 있는지, 설명서의 점수가 기록과 같은지, 비밀 키가 섞이지 않았는지, 프로그램 테스트가 통과하는지 확인합니다.

## 직접 실행하기

Python 3.11 이상과 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```bash
uv sync
```

```bash
cp .env.example .env
```

`.env`에 모델 키를 넣습니다. 이 파일은 저장소에 올라가지 않습니다.
모델은 `AGENT_MODEL` 한 줄로 바꿉니다. 기본값은 `openai:gpt-6-luna`이고, 제출 기록은 주로 `anthropic:claude-sonnet-5-5`로 만들었습니다.
동네 일정 검색에는 네이버 검색 API 키(`NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET`)를 씁니다.

**사장님의 하루 장면 돌려 보기** (근무표, 발주, 계란 오타, 중복, 결근과 거절, 일주일 뒤 기억):

```bash
uv run python scripts/demo_day.py data/examples/282brunch/demo_day/scenario.json --out runs/demo_day
```

결과는 `runs/demo_day/summary.md`에 남습니다. 장면마다 사장님 결정(승인, 거절, 거절하며 한마디)은 대본대로 넣습니다.
발주 장부, 캘린더, 알림 같은 상태는 `runs/demo_day/state/`에 따로 두므로 사장님 화면과 섞이지 않고, 다시 돌리면 빈 상태에서 시작합니다.

**기능 3개를 네 장면씩 돌려 보기** (발주, 동네 일정, 근무표):

```bash
uv run python scripts/demo_day.py data/examples/282brunch/three_features/scenario.json --out runs/three_features
```

**사장님의 1주일 이어서 돌려 보기** (끝나면 채점표를 보여 줌):

```bash
./scripts/run_week.sh
```

**사장님 화면 띄우기** (Node 20 이상 필요, 자세한 건 [web/README.md](web/README.md)):

```bash
uv run restaurant-agent serve
```

```bash
cd web && npm install && npm run dev
```

http://localhost:3000 에서 오늘, 캘린더, 근무표, 실행·승인, 판단 기록, 알림, 매장 설정 화면을 볼 수 있습니다.
서버가 켜져 있으면 비서가 정해진 시각과 받은편지함(`runs/inbox.jsonl`)을 보고 스스로 일합니다. 사장님은 화면에서 승인만 합니다.

**테스트** (API 키 필요 없음):

```bash
uv run pytest
```

## 어떻게 만들었나

LangChain **Deep Agents**로 대표 비서 하나와 담당 비서 넷을 만들었습니다.
대표 비서가 들어온 일을 읽고 나설지 정한 뒤, 맞는 담당에게 일을 맡깁니다. 수량과 금액 계산은 AI가 아니라 프로그램이 합니다.

| 담당 비서 | 하는 일 | 만든 사람 | 폴더 |
| --- | --- | --- | --- |
| 발주 | 발주 추천, 발주 실수 찾기 | 동혁 | [`features/sales_ordering`](src/restaurant_agent/features/sales_ordering) |
| 동네 일정 | 행사와 공사 찾기, 손님 증감 계산 | 진범 | [`features/event_scout`](src/restaurant_agent/features/event_scout) |
| 근무표 | 근무표 짜기, 대타 찾기, 공지 | 경찬 | [`features/shift_scheduler`](src/restaurant_agent/features/shift_scheduler) |
| 결근 손해 | 일용직을 부를지, 발주를 줄일지 계산 | 경찬 | [`features/store_twin`](src/restaurant_agent/features/store_twin) |

공통 부분(대표 비서, 자동 실행, 승인, 기록)과 화면은 진범이 맡았고, 판단 기록과 근무표 화면, 아침 브리핑은 경찬이 더했습니다.

```
정해진 시각 · 새 소식 ─▶ 자동 실행 ─▶ 대표 비서 (Deep Agents)
                                      ├─ 상관없는 일 → 아무것도 안 함 (이유만 기록)
                                      ├─ 발주 담당 ─┐
                                      ├─ 동네 일정 담당 ─┤  밖으로 나가는 일은
                                      ├─ 근무표 담당 ─┤  사장님 승인 뒤에만 실행
                                      └─ 결근 손해 담당 ─┘
                                  ─▶ 결과물(발주 문자 · 공지문 · 알림) + 실행 기록
```

<details>
<summary>폴더 구조 (개발자용)</summary>

```
src/restaurant_agent/
├── cli.py                 # 실행 진입점 (replay, features, calendar, store, serve)
├── core/                  # 모든 기능이 함께 쓰는 부분 (변경은 별도 PR)
│   ├── agent.py           #   대표 비서 조립
│   ├── feature.py         #   담당 비서 인터페이스 + 자동 등록
│   ├── profile.py         #   사장님 프로필 (개인화)
│   ├── runner.py          #   이벤트 1건 실행 + 승인 대기/재개 + 후속 조치
│   ├── events.py          #   이벤트, 재생, 중복 거르기
│   ├── runlog.py, trace.py#   실행 기록 (담당 비서의 도구 호출까지)
│   ├── calendar.py        #   공용 캘린더 (동네 일정과 손님 증감)
│   └── schedule.py        #   정기 일정
├── web/api.py, autopilot.py  # 화면용 API, 자동 실행기
└── features/              # 담당 비서 4개 (폴더를 추가하면 자동 등록)
web/                       # 사장님 화면 (Next.js)
data/examples/             # 가상 매장 데이터, 시연 장면, 정답 문제
runs/submitted/            # 제출한 실행 기록
tests/                     # 테스트
```

담당 비서는 `features/<이름>/__init__.py`에서 `FEATURE`를 내보내면 자동으로 등록됩니다. 그래서 세 사람이 공통 파일을 건드리지 않고 각자 만든 뒤 합칠 수 있었습니다.

이벤트 파일을 터미널에서 재생하려면 `uv run restaurant-agent replay <events.jsonl>`을 씁니다. 승인 요청에는 `y/N`으로 답하고, 시험할 때는 `--auto-approve y`를 붙입니다. 결과는 `runs/YYYYMMDD.jsonl`에 남습니다. `LANGSMITH_TRACING=true`와 `LANGSMITH_API_KEY`가 있으면 LangSmith에도 남습니다.

</details>

## 대회 요구 사항과 위치

| 요구 사항 | 어디서 보나 |
| --- | --- |
| 누구를 위한 비서인가 | 사장님 프로필 [`owner_profile.json`](data/examples/owner_profile.json), 비교용 [`owner_profile_chicken.json`](data/examples/owner_profile_chicken.json) |
| 들어오는 일 | 정기 일정 [`core/schedule.py`](src/restaurant_agent/core/schedule.py), 받은편지함 [`web/autopilot.py`](src/restaurant_agent/web/autopilot.py), 이벤트 재생 [`core/events.py`](src/restaurant_agent/core/events.py) |
| Deep Agents로 판단 | 대표 비서 [`core/agent.py`](src/restaurant_agent/core/agent.py), 담당 비서마다 `tools.py` |
| 바로 쓸 결과물 | 발주 문자, 공지문, 알림 [`core/deliverable.py`](src/restaurant_agent/core/deliverable.py) |
| 할 일 없으면 가만히, 밖으로 나가는 일은 승인 뒤에 | [설명서 8쪽](docs/submission/설명서_10쪽/사장님비서_설명서.pdf), 담당 비서마다 `APPROVAL_REQUIRED` |
| 실행 기록 | [`core/trace.py`](src/restaurant_agent/core/trace.py), [`core/runlog.py`](src/restaurant_agent/core/runlog.py), 화면의 판단 기록, [`runs/submitted/`](runs/submitted/README.md) |

## 한계

- 가상 매장에서만 시험했습니다. 실제 가게에서 써 보지 않았습니다.
- 거래처와 직원에게 자동으로 보내지 않습니다. 사장님이 화면에서 문자를 복사해 보냅니다.
- 매출은 준비한 자료를 씁니다. 계산대(POS)와 연결하지 않았습니다.
- 정답 문제는 팀이 직접 만들었습니다. 발주 문제 2건은 아직 틀립니다.

## 더 보기

- [제출 자료 모음](docs/submission/README.md)
- 개발자용: [정답 문제](data/examples/282brunch/eval/README.md), [단계별 실행 순서](docs/run_checklist.md), [팀 작업 방식](CONTRIBUTING.md)
