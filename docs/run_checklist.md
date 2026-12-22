# 실행 체크리스트 (비개발자용)

API 키가 있는 컴퓨터에서 **설치 → 시험 실행 → 실행 기록 저장 → 채점**까지 따라 하는 순서입니다.
처음 한 번은 30분쯤 걸립니다. 명령은 한 줄씩 복사해 터미널에 붙여 넣고 Enter 를 누르면 됩니다.

- 맥: `터미널` 앱 / 윈도우: `PowerShell`
- 명령이 맥·윈도우에서 다르면 둘 다 적었습니다.

## 1. 준비 (처음 한 번)

- [ ] **git 설치 확인**: `git --version` → 버전이 나오면 OK. 없으면 https://git-scm.com 에서 설치
- [ ] **uv 설치**
  - 맥: `curl -LsSf https://astral.sh/uv/install.sh | sh`
  - 윈도우: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
  - 설치 후 터미널을 껐다 켜고 `uv --version` 확인
- [ ] **저장소 받기**: `git clone https://github.com/teamlch/LangChain-Personal-Agent-Contest.git`
- [ ] **폴더로 이동**: `cd LangChain-Personal-Agent-Contest`
- [ ] **최신으로**: `git pull`
- [ ] **라이브러리 설치**: `uv sync` (1~3분)

## 2. 키 넣기

- [ ] 설정 파일 만들기
  - 맥: `cp .env.example .env`
  - 윈도우: `copy .env.example .env`
- [ ] `.env` 를 메모장(맥은 텍스트 편집기)으로 열어 아래만 채우고 저장
  - OpenAI 를 쓰면: `OPENAI_API_KEY=` 뒤에 키 붙여넣기
  - Claude 를 쓰면: `AGENT_MODEL=anthropic:claude-sonnet-5-5` 로 바꾸고, `# ANTHROPIC_API_KEY=` 앞의 `#` 을 지운 뒤 키 붙여넣기
  - `SHIFT_SCHEDULER_DATA_DIR=data/examples/282brunch/agent/shift_scheduler` 가 있는지 확인 (282 매장 근무표)
- [ ] `.env` 는 절대 깃허브·카톡에 올리지 않기 (키가 들어 있음)

## 3. 키 없이 먼저 점검

- [ ] `uv run pytest` → 마지막 줄에 `passed` 가 나오고 `failed` 가 없으면 OK
- [ ] `uv run restaurant-agent features` → 기능 4개(event_scout, sales_ordering, shift_scheduler, store_twin)가 보이면 OK

## 4. 실행 기록 만들기 (키 필요, 각 5~15분)

실행할 때마다 `runs/오늘날짜.jsonl` 에 한 줄씩 쌓입니다. **실행 하나가 끝날 때마다 파일 이름을 바꿔** 두면 나중에 고르기 쉽습니다.

- [ ] **(가) 282브런치 한 주 – 승인 모두 OK**
  ```
  uv run restaurant-agent replay data/examples/282brunch/agent/sales_ordering/events.jsonl data/examples/282brunch/agent/shift_scheduler/events.jsonl --auto-approve y
  ```
  끝나면 `runs/` 안의 날짜 파일 이름을 `1_282주간_승인.jsonl` 로 변경
- [ ] **(나) 실패 사례 – 발주**
  ```
  uv run restaurant-agent replay data/examples/282brunch/eval/sales/events.jsonl --auto-approve y
  ```
  → `2_실패사례_발주.jsonl`
- [ ] **(다) 실패 사례 – 근무표, 승인 거절** (거절 기록을 얻는 실행)
  - 맥:
    ```
    SHIFT_SCHEDULER_DATA_DIR=data/examples/282brunch/eval/shift SHIFT_SCHEDULER_STATE_DIR=runs/shift_eval uv run restaurant-agent replay data/examples/282brunch/eval/shift/events.jsonl --auto-approve n
    ```
  - 윈도우 (세 줄을 차례로):
    ```
    $env:SHIFT_SCHEDULER_DATA_DIR="data/examples/282brunch/eval/shift"
    $env:SHIFT_SCHEDULER_STATE_DIR="runs/shift_eval"
    uv run restaurant-agent replay data/examples/282brunch/eval/shift/events.jsonl --auto-approve n
    ```
    끝나면 PowerShell 창을 닫았다 다시 열기 (설정 초기화)
  → `3_실패사례_근무표_거절.jsonl`
- [ ] **(라) 개인화 비교 – 같은 발주, 다른 사장님 성향**
  ```
  uv run restaurant-agent replay data/examples/282brunch/agent/sales_ordering/events.jsonl --profile data/examples/282brunch/agent/sales_ordering/owner_profile_waste_first.json --auto-approve y
  ```
  → `4_개인화_폐기최소형.jsonl`

## 5. 채점

- [ ] `uv run python scripts/score_runs.py runs/` → 표가 나옵니다. 마지막 세 줄(통과 건수, 잡아낸 실수, 오경보)을 설명서 6쪽에 씁니다
- [ ] 실패 사례만 보려면 `uv run python scripts/score_runs.py runs/ --set eval`

## 6. 제출용 기록 저장

- [ ] `runs/` 의 이름 바꾼 파일들을 `runs/submitted/` 폴더로 복사
- [ ] 요강 필수 4종이 다 있는지 채점표의 결과 열로 확인: 행동(acted), 침묵·보류(no_action), 승인 거절(rejected), 중복(duplicate)
- [ ] 깃허브 올리기가 어렵다면 파일을 Claude 스레드에 첨부 → Claude 가 PR 로 올림

## 다시 돌릴 때 (재현성 확인)

근무표 기능은 공지한 결과를 `runs/shift_scheduler/`, `runs/shift_eval/` 에 기억합니다.
같은 실행을 처음 상태로 다시 하려면 이 두 폴더를 지운 뒤 돌립니다. 같은 실행을 3번 해서 채점 결과가 같으면 설명서에 "재현성 3/3" 으로 적습니다.

## 막히면

| 증상 | 해결 |
| --- | --- |
| `uv: command not found` | 터미널을 껐다 켜기. 그래도 안 되면 1단계 uv 설치 다시 |
| `OPENAI_API_KEY` 관련 오류 | `.env` 저장했는지, 키 앞뒤에 공백·따옴표 없는지 확인 |
| 근무표에서 `not_found` | `.env` 의 `SHIFT_SCHEDULER_DATA_DIR` 값 확인 (2단계) |
| 발주 결과가 "not_implemented" | 기능 1이 아직 구현 전. 동혁 님 PR 병합 후 `git pull` 하고 다시 |
