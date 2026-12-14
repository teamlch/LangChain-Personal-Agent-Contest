# 기능 1: 매출·발주 비서 (`sales_ordering`)

담당: 동혁 · 브랜치: `feature/sales-ordering`

## 목표
- 매출 내역 + 발주 내역을 받아 품목별 소진 패턴 분석
- 다음 발주 추천 (품목, 수량, 근거)
- 발주를 넣은 직후 실수 확인 (단위 착오, 평소 품목 누락, 중복 발주, 단가 급변)

## 이벤트
| type | 언제 | 기대 행동 |
|------|------|-----------|
| `sales_ordering.daily_sales_closed` | 마감 후 | 내일 발주 추천표 |
| `sales_ordering.order_placed` | 발주 입력 직후 | 실수 의심 항목 또는 "문제 없음" |

## 도구 (`tools.py`)
| 도구 | 종류 | 상태 |
|------|------|------|
| `load_sales_history` | 읽기 | TODO |
| `load_order_history` | 읽기 | TODO |
| `analyze_consumption` | 읽기/분석 | TODO |
| `recommend_order` | 분석 | TODO |
| `check_order_mistakes` | 분석 | TODO |
| `submit_order_draft` | 외부 영향 (승인 필요) | TODO |

## 데이터
`data/examples/sales_ordering/` — `sales.csv`, `orders.csv`, `events.jsonl` (모두 가상 데이터)
