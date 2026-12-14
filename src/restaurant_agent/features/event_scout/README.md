# 기능 2: 이벤트 탐색 비서 (`event_scout`)

담당: 진범 · 브랜치: `feature/event-scout`

## 하는 일
1. **검색**: 네이버 공식 API 가 기본. Google(Rust 메타검색 엔진)은 서버를 띄웠을 때만 함께 검색해 합친다.
2. **탐색**: 매장 프로필(지역·업종·메뉴)로 검색어를 만들어 다가오는 이벤트를 찾는다.
   - `sports` 국가대표·프로 경기 / `festival` 축제·공연·행사 / `holiday` 공휴일
   - `local_change` 도로 통제·공사·행사 취소·연기 (변동)
   - `hype` 매장·대표 메뉴가 갑자기 뜨는지 (검색량 급등 + 최근 글 수)
3. **연관성**: 업종 친화도 × 거리 × 영업시간 × 남은 날짜 × 사장님 성향으로 점수와 예상 수요 증감(%)을 계산한다.
   규칙 기반이라 같은 입력이면 같은 결과가 나오고, 근거(reasons)가 함께 남는다.
4. **캘린더**: 연관 있는 일정만 공용 캘린더(`core/calendar.py`)에 기록한다. 다시 기록하면 바뀐 것(날짜·장소·상태·영향)이
   변동 내역으로 남는다. 다른 기능은 `get_calendar_events`, `get_daily_demand_adjustment` 로 읽는다.
5. **알림**: 새 일정이나 변동된 일정 중 아직 안 알린 것만 묶어서 알린다 (승인 필요).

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

## 도구 (`tools.py`)
| 도구 | 종류 |
|------|------|
| `web_search` | 읽기: Google·네이버 통합 검색 |
| `search_upcoming_events` | 읽기: 카테고리별 이벤트 후보 (날짜·시각 단서 포함) |
| `check_sns_buzz` | 읽기: 하이프 지표 |
| `recheck_event` | 읽기: 저장된 일정의 연기·취소 확인 |
| `read_page` | 읽기: 기사·블로그 본문에서 날짜·시각·장소 확인 (브라우저 대신) |
| `score_event_relevance` | 분석: 점수·예상 수요 증감·근거 |
| `save_calendar_event` | 쓰기(내부): 공용 캘린더 기록, 변동 추적 |
| `list_calendar_changes`, `list_notified_events`, `get_calendar_events`, `get_daily_demand_adjustment` | 읽기 |
| `send_owner_alert` | 외부 영향 (승인 필요). 지금은 `runs/alerts.jsonl` 에 기록 |

## 개인화에 쓰는 프로필 값
`cuisine`(업종 친화도), `region`(거리), `restaurant_name`·`signature_menu`(하이프 키워드),
`preferences.business_hours`(기본 16:00-24:00), `scan_days_ahead`(기본 7), `min_relevance`(기본 0.4),
`risk_tolerance`(보수적 ×0.8 / 보통 / 공격적 ×1.2).

## 재현 (심사·데모)
`AGENT_TODAY=2026-12-15` 처럼 '오늘'을 고정할 수 있다.

## 알려진 한계
- 인스타그램·틱톡은 공식 검색 API 가 없어 직접 보지 못한다. 블로그·카페·검색량으로 번진 화제만 잡는다.
- 날씨는 아직 없다 (기상청 단기예보 API 로 `weather` 카테고리 추가 예정).
- `send_owner_alert` 는 실제 메신저 연동 전.
