# 기능 2: 이벤트 탐색 비서 (`event_scout`)

담당: 진범 · 브랜치: `feature/event-scout`

## 목표
- 웹 검색으로 매장 매출에 영향을 줄 외부 이벤트를 미리 찾기
  - 국가대표·프로 스포츠 경기, 지역 축제·공연, 연휴, 날씨
  - 매장/대표 메뉴가 SNS 에서 갑자기 화제가 된 경우
- 예상 영향(수요 증감 %, 피크 시간)과 준비 사항 정리
- 이미 알린 이벤트, 매장과 무관한 이벤트는 알리지 않기

## 이벤트
| type | 언제 | 기대 행동 |
|------|------|-----------|
| `event_scout.daily_scan` | 매일 오전 | 향후 N일 이벤트 요약 + 알림 (없으면 침묵) |

## 도구 (`tools.py`)
| 도구 | 종류 | 상태 |
|------|------|------|
| `web_search` | 읽기 | TODO (Tavily 등) |
| `find_sports_schedule` | 읽기 | TODO |
| `find_local_events` | 읽기 | TODO |
| `check_sns_buzz` | 읽기 | TODO |
| `list_notified_events` | 읽기 | TODO |
| `send_owner_alert` | 외부 영향 (승인 필요) | TODO |

## 데이터
`data/examples/event_scout/events.jsonl` (가상 데이터)

## 기능 1과 연결
이벤트의 예상 수요 증감(%)을 결과에 꼭 숫자로 포함 → 병합 후 기능 1 `recommend_order(demand_adjustment_pct=...)` 에 전달.
