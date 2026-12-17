# 기능 2: 이벤트 탐색 비서 (`event_scout`)

담당: 진범 · 브랜치: `feature/event-scout`

## 하는 일
1. **검색**: 네이버 공식 API 가 기본. Google(Rust 메타검색 엔진)은 서버를 띄웠을 때만 함께 검색해 합친다.
2. **탐색**: 매장 프로필(지역·업종·메뉴)로 검색어를 만들어 다가오는 이벤트를 찾는다.
   - `venue` 매장 근처 경기장·공연장 일정 / `sports` 국가대표·결승 중계 / `concert` 대형 콘서트·생중계
   - `game` 던파·메이플·파판 페스티벌, e스포츠 결승 / `local` 동네 축제·행사 / `holiday` 공휴일
   - `local_change` 도로 통제·공사·행사 취소·연기 (변동)
   - `hype` 매장·대표 메뉴가 갑자기 뜨는지 (검색량 급등 + 최근 글 수)
3. **영향 계산** (`relevance.py`): 영향을 **배달**과 **내방(홀·포장)**으로 나눠 규칙으로 계산한다.
   - 현장 효과: 관객이 매장 근처(같은 구의 행사장)에 모일 때만. 전후 내방↑, 교통 통제로 배달↓.
     멀리서 열리는 공연(지방 콘서트 등)은 0.
   - 중계 효과: TV·온라인 생중계가 저녁·야식 시간과 겹칠 때. 집에서 시청 → 배달↑, 호프 단체 관람 → 내방↑.
   - 생활 효과: 공휴일(배달↑), 비·눈(배달↑ 내방↓).
   - 관객층 × 업종 친화도, 관객 수(행사장 수용 인원 상한), 사장님 성향을 곱하고,
     매장 배달/내방 비중(`channel_mix`)으로 합계를 낸다.
   - 뮤지컬·전시 같은 자극적이지 않은 행사는 기준(`min_impact_pct`, 기본 10%) 미만 → **평시**로 보고 기록·알림하지 않는다.
   - 숫자는 LLM 이 정하지 않는다. LLM 은 사실(종류·일시·행사장·생중계·관객 수)만 확인하고, 저장 도구가 계산한다.
4. **캘린더**: 연관 있는 일정만 공용 캘린더(`core/calendar.py`)에 기록한다. 다시 기록하면 바뀐 것(날짜·장소·상태·영향)이
   변동 내역으로 남는다. 다른 기능은 `get_calendar_events`, `get_daily_demand_adjustment` 로 읽는다.
5. **알림**: 새 일정이나 변동된 일정 중 아직 안 알린 것만 묶어서 알린다 (승인 필요).
   모델이 `send_owner_alert` 를 부르지 않고 끝나도, 실행이 끝나면 `pending_alerts()`(core `Feature.followups`)가
   이번 실행에서 기록·변경된 미알림 일정을 모아 사장님 승인을 요청한다. 거절한 일정은 다시 바뀌기 전까지 묻지 않는다.

## 검색 백엔드 (`search/`)

| 제공자 | 엔진 | 방식 | `.env` |
|--------|------|------|--------|
| `naver` (기본) | 네이버 웹·뉴스·블로그·카페, 데이터랩 검색량 | 네이버 공식 API | `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET` |
| `google` (선택) | Google (Bing·Brave 는 끔) | [metasearch2](https://github.com/mat-1/metasearch2) (Rust, CC0) 자체 호스팅 → [`infra/metasearch`](../../../../infra/metasearch/README.md) | `METASEARCH_URL` — 비우면 안 씀 |
| `openai` (대체) | OpenAI 내장 웹 검색: 모델이 검색하고 출처를 인용 → 인용 하나 = 결과 하나 | Responses API `web_search` | `OPENAI_API_KEY` 만. `OPENAI_WEB_SEARCH=fallback`(기본: 다른 제공자 없을 때만) / `always` / `off` |
| `daum` (선택) | 다음 웹·블로그·카페·동영상 | 카카오 공식 Daum 검색 API | `KAKAO_REST_API_KEY` — 비우면 안 씀 |

설정이 없는 제공자는 건너뛰고, 한 제공자가 실패해도 나머지 결과로 계속한다.

왜 이렇게 나눴나:
- 조사한 Rust 메타검색 엔진(metasearch2, searxng-rs, RustXNG, websurfx, rseek) 중 네이버·다음을 지원하는 것은 없었다.
  RustXNG 에 네이버가 있지만 약관 확인이 안 돼 기본으로 꺼져 있다.
- 네이버 결과 페이지를 긁는 대신 공식 API 를 쓴다. 무료 한도가 넉넉하고(네이버 일 25,000회) 막히지 않는다.
- 검색량이 많지 않아(하루 한 번 스캔 위주) 네이버 공식 API 하나로 충분하다. 막히지 않고 약관 문제도 없다.
- Google 은 공식 Custom Search JSON API 가 신규 가입을 막았고 2027-01-01 종료 예정이라, 필요하면 메타검색 엔진으로 붙인다.
  자동화 요청이 차단될 수 있어 선택 사항으로 두고, 차단 우회는 하지 않는다.
- RustXNG(SearXNG 호환 Rust 엔진)도 검토했다: Google 엔진이 확인되지 않고, 네이버 엔진은 약관 검토 전이라 기본으로 꺼져 있어
  채택하지 않았다. 대신 웹 페이지 본문 추출(/scrape)·MCP 서버 기능이 있어 기사 본문을 읽어야 할 때 후보로 남긴다.

### 검색 비용 줄이기

네이버·카카오 키가 없으면 OpenAI 웹 검색으로 대신하는데, 이건 웹 검색 호출 횟수와 토큰으로 과금됩니다.

| 장치 | 내용 |
|------|------|
| 묶음 검색 | 카테고리의 검색어들을 요청 한 번으로 (예전: 검색어마다 1번, 스캔당 약 20번 → 지금 7번) |
| 검색 횟수 상한 | 요청 하나에서 모델이 웹 검색을 하는 횟수를 `max_tool_calls` 로 제한 (`OPENAI_SEARCH_MAX_CALLS`, 기본 2) |
| 하루 캐시 | 같은 날 같은 검색은 `data/cache/search/<날짜>.json` 에서 (`SEARCH_CACHE=off` 로 끔) |
| 스냅샷 재생 | `data/examples/event_scout/search_snapshots/<날짜>.json` 이 있으면 `AGENT_TODAY` 가 그 날짜일 때 키·비용 없이 재생 |
| 사용량 기록 | `runs/search_usage.jsonl`. `restaurant-agent search usage` 로 오늘 합계 |

하루 한 번 스캔이면 OpenAI 웹 검색은 최대 13번 안팎입니다 (카테고리 7개 중 6개 × 2 + 1). 네이버 키가 있으면 0번.
스냅샷 만들기: 그날 스캔을 한 번 돌린 뒤 `restaurant-agent search snapshot 2026-12-15` → 생긴 파일을 커밋.

## 본문 읽기 (`reader.py`)
검색 API 요약에는 날짜·시각이 빠지는 경우가 많아, 유망한 결과만 본문을 읽어 확인한다.
브라우저를 통째로 주지 않은 이유: 검색 결과 화면은 자동화 브라우저를 막고(CAPTCHA), 느리고 토큰이 많이 들며,
심사 때 재현이 어렵다. 대신 URL 하나 → 본문 텍스트(trafilatura)만 돌려준다.
- http/https 만, 내부망 주소 거부(리다이렉트 단계마다 확인), robots.txt 준수, 크기·시간 제한
- 네이버 블로그는 본문이 보이는 모바일 주소로 바꿔 읽는다
- 본문이 거의 없으면 `needs_browser=True` → 그런 페이지가 많으면 그때 Playwright 도입 검토

## 이벤트
| type | 언제 | 기대 행동 |
|------|------|-----------|
| `event_scout.daily_scan` | 매일 오전 | 새 이벤트·변동 → 캘린더 기록 + 알림. 없으면 "해당 없음" |
| `event_scout.tip_received` | 손님·직원·상가번영회·구청이 알려 준 소식 `{tip, reported_by, source?, notice?}` | 그 일정 하나만 확인. 공식 공지 원문(`notice`)이 있으면 검색 없이 원문으로. 평시·영업 시간 밖·휴무일이면 "해당 없음" |

## 다른 기능에 넘기기 (`hand_off_demand`)
사장님이 일정 알림을 **승인하면**, 그 일정을 발주·근무표 담당의 '들어온 일'로 보낸다 (`core/handoff.py` → `runs/inbox.jsonl` → 자동 실행기).

| 보내는 일 | 조건 | 받는 쪽이 하는 일 |
|---|---|---|
| `sales_ordering.demand_change` `{date, demand_adjustment_pct, event_title, …}` | 매출 합계 ±5% 이상 | 평소(0%)와 일정 반영 추천을 비교. 이미 발주했는데 더 필요하면 추가 발주서(승인), 아직이면 마감 때 반영된다고 품목별 차이 보고, 줄어들면 차이 보고 |
| `shift_scheduler.demand_change` `{date, delivery_pct, dine_in_pct, total_pct, …}` | 배달 또는 내방 ±10% 이상 | `check_event_staffing` 으로 그날 칸별 필요 인원 vs 근무표. 모자란 칸(이 일정 때문/원래 빈 칸)·호출 비용·동의 가능한 직원 보고. 근무표는 바꾸지 않음 |

- 잠정(tentative)·지난 날짜는 보내지 않는다. 알렸던 일정이 취소되면 0% 로 '원래대로'를 보낸다.
- id 에 날짜·값이 들어가서, 같은 일정이 그대로면 중복으로 걸러지고 날짜·영향이 바뀌면 다시 처리된다.
- 알림을 거절한 일정은 넘기지 않는다 (사장님이 신경 쓰지 않기로 한 일).
- 매출 마감·주간 근무표 때는 메인 에이전트가 공용 캘린더(`get_daily_demand_adjustment`)를 읽어 그날 증감을 함께 넘긴다.

## 매출 데이터 연계 (`sales_link.py`, `calibration.py`)

기능 1(매출·발주)의 가상 매출 데이터를 **읽기만** 합니다. `sales_ordering/` 의 코드·데이터는 고치지 않으므로
기능 1 브랜치와 충돌하지 않습니다.

- 읽는 파일: `.env` 의 `SALES_DATA_PATH` (쉼표·글롭 가능) > 프로필 `preferences.sales_data_path` >
  기본 `data/examples/sales_ordering/sales*.csv`
- 열 이름은 후보 중에서 찾습니다 (한글 가능): 날짜(`date`·`일자`…), 금액(`amount`·`매출`… 없으면 `qty × unit_price`),
  채널(`channel`·`order_type`·`주문유형`…, 값은 배달/배달앱/배민 → 배달, 홀/매장/포장 → 내방), 메뉴(`menu`·`메뉴`…).
  금액은 `실매출`을 `총매출`보다 먼저 쓰고, `주문상태`가 취소·환불인 행은 뺍니다.
  못 읽는 파일·행은 건너뛰고, 파일이 없으면 연계 없이 프로필 값으로 계산합니다.
- 쓰임
  - **배달/내방 비중**: 채널 열이 있으면 실제 매출 비중으로 합계를 냅니다 (프로필 `channel_mix` 대신).
  - **금액**: 증감(%)을 '평소 O요일 매출 약 N만원 기준 약 +M만원'으로. 같은 요일 기록이 2주 미만이면 그렇게 표시합니다.
  - **메뉴**: 잘 나가는 메뉴로 준비 사항을 구체화.
  - **보정**: 지난 이벤트 날 실제 매출 증감(같은 요일 평소 대비, 이벤트 날 제외)과 예측을 비교해,
    같은 종류가 2건 이상이면 실제/예측 비율(0.5~1.5배)로 다음 예측을 조정합니다. `review_event_predictions` 로 확인.
- 기능 1 에 바라는 것(있으면 더 정확해짐): 주문별 **채널 열**, 최소 6주 이상의 기간. 없어도 동작합니다.

## 매장: 282브런치 (공용 기본 프로필 `data/examples/owner_profile.json`)

기능 1·3 의 282브런치 데이터와 같은 매장입니다. 비교용 치킨집(상암, 저녁 장사)은
`data/examples/owner_profile_chicken.json` 이고, 기능 2 단위 테스트는 이 치킨집 시나리오로 고정돼 있습니다
(`tests/event_scout/conftest.py`).

| 프로필 값 | 판단에 주는 영향 |
|-----------|------------------|
| 업종 브런치·샐러드 | 관객층 친화도: 동네 주민·학부모 모임 높음, 스포츠 관중 낮음, 매장 단체 관람 없음 |
| 영업 07:40-14:30 | 저녁 경기 중계·공연은 영업시간 밖 → 평시. 점심 전후 동네 행사는 내방 증가 |
| 정기 휴무 월요일 (`closed_days`) | 그날 일정은 영업 영향 없음 |
| 분당구 구미동 | 같은 시(성남) 행사장 탄천종합운동장·성남아트센터를 주변 행사장으로 자동 연결 |
| 성향 "품절 회피 우선" | 증감 ×1.2 (넉넉히 준비). "폐기 최소화"는 ×0.8 |
| `sales_data_path` | `data/examples/282brunch/01_sales_orders.csv`: 배달 48% / 내방 52%, 요일별 실매출 |

같은 이벤트라도 치킨집과 결과가 갈립니다 (개인화): 토 20시 국가대표 중계는 치킨집 배달 +26%·내방 +31%,
브런치는 평시. 토 11시 구미동 동네 행사는 브런치 내방 증가, 치킨집은 평시 (`tests/event_scout/test_brunch_profile.py`).

## 도구 (`tools.py`)
| 도구 | 종류 |
|------|------|
| `web_search` | 읽기: Google·네이버 통합 검색 |
| `search_upcoming_events` | 읽기: 카테고리별 이벤트 후보 (날짜·시각 단서 포함) |
| `check_sns_buzz` | 읽기: 하이프 지표 |
| `recheck_event` | 읽기: 저장된 일정의 연기·취소 확인 |
| `read_page` | 읽기: 기사·블로그 본문에서 날짜·시각·장소 확인 (브라우저 대신) |
| `score_event_relevance` | 분석: 배달·내방 증감, 예상 금액, 근거 (매출 데이터로 보정) |
| `get_sales_context` | 읽기: 매출 데이터 요약, 요일별 평소 매출 |
| `review_event_predictions` | 읽기: 지난 이벤트 예측 vs 실제 매출 |
| `save_calendar_event` | 쓰기(내부): 공용 캘린더 기록, 변동 추적 |
| `list_calendar_changes`, `list_notified_events`, `get_calendar_events`, `get_daily_demand_adjustment` | 읽기 |
| `send_owner_alert` | 외부 영향 (승인 필요). 지금은 `runs/alerts.jsonl` 에 기록 |

## 개인화에 쓰는 프로필 값
`cuisine`(관객층 친화도), `region`(매장 위치 → 주변 행사장, `core/location.py`; 가상 매장은
`restaurant-agent store set-location` 또는 `.env` 의 `STORE_REGION` 으로 옮김),
`restaurant_name`·`signature_menu`(하이프 키워드), `preferences.channel_mix`(배달/내방 비중),
`nearby_venues`(직접 추가할 주변 행사장), `business_hours`(기본 16:00-24:00), `scan_days_ahead`(기본 7),
`min_impact_pct`(평시 기준, 기본 10), `risk_tolerance`(보수적 ×0.8 / 보통 / 공격적 ×1.2).

## 재현 (심사·데모)
`AGENT_TODAY=2026-12-15` 처럼 '오늘'을 고정할 수 있다. 그 날짜의 검색 스냅샷이 커밋돼 있으면 검색 키 없이(OpenAI 키만으로) 같은 검색 결과로 재현된다.

## 알려진 한계
- 인스타그램·틱톡은 공식 검색 API 가 없어 직접 보지 못한다. 블로그·카페·검색량으로 번진 화제만 잡는다.
- 날씨는 아직 없다 (기상청 단기예보 API 로 `weather` 카테고리 추가 예정).
- `send_owner_alert` 는 실제 메신저 연동 전.
