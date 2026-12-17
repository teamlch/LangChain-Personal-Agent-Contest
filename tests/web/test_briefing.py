"""사장님 아침 브리핑: 승인 대기·결과물·일정을 한 문장씩으로 묶는다 (모델 호출 없음)."""

from datetime import datetime

from restaurant_agent.web.briefing import build_briefing, describe_request

NOW = datetime(2026, 12, 16, 8, 30)


def _brief(**kw):
    base = dict(
        owner_name="박순자", store_name="282브런치", now=NOW, waiting_runs=[], records=[], events=[]
    )
    base.update(kw)
    return build_briefing(**base)


def test_nothing_to_do_says_so_plainly():
    b = _brief()
    assert b["greeting"] == "박순자 사장님, 좋은 아침이에요."
    assert b["headline"] == "오늘은 신경 쓰실 일이 없어요. 평소처럼 하시면 돼요."
    assert b["text"].startswith("[282브런치 비서]")


def test_order_request_becomes_one_sentence_with_delivery_day():
    line = describe_request(
        {
            "name": "submit_order_draft",
            "args": {
                "supplier": "미금청과",
                "delivery_date": "2026-12-17",
                "items": [
                    {"item": "양상추", "qty": 4.0, "unit": "kg"},
                    {"item": "토마토", "qty": 3, "unit": "kg"},
                    {"item": "아보카도", "qty": 12, "unit": "개"},
                ],
                "note_to_owner": "최소 주문액 3만원은 넘어요.",
            },
        }
    )
    assert line["feature"] == "sales_ordering"
    assert (
        line["sentence"] == "미금청과에 발주 넣기 (12/17(목) 납품): 양상추 4kg, 토마토 3kg 외 1개"
    )
    assert line["detail"] == "최소 주문액 3만원은 넘어요."


def test_correction_shows_first_reason():
    line = describe_request(
        {
            "name": "request_order_correction",
            "args": {
                "supplier": "구미유통",
                "proposed_items": [{"item": "계란", "qty": 2, "unit": "판"}],
                "reasons": [
                    "계란 20판: 평소의 10배라 0을 하나 더 누른 것 같아요",
                    "납품일이 휴무일",
                ],
            },
        }
    )
    assert line["sentence"].startswith("구미유통 발주 고치기: 계란 2")
    assert line["detail"] == "이유: 계란 20판: 평소의 10배라 0을 하나 더 누른 것 같아요 (외 1건)"


def test_urgent_absence_draft_shows_call_cost():
    draft = {
        "kind": "urgent_absence",
        "urgent": {"head": "12/19(토) 강민준 결근 — 오전 주방 대타", "notify_only": ["E03", "E07"]},
        "call_suggestions": [{"estimated_cost_krw": 72000}],
    }
    line = describe_request(
        {"name": "publish_schedule", "args": {"draft_id": "U1"}}, draft_lookup=lambda _id: draft
    )
    assert (
        line["sentence"]
        == "결근 대타 공지: 12/19(토) 강민준 결근 — 오전 주방 대타 — 2명에게만 알림"
    )
    assert line["cost"] == "7.2만원"
    assert line["detail"] == "대타로 못 채운 1칸은 일용직을 불러야 해요"


def test_weekly_schedule_draft_counts_requests():
    draft = {
        "week_start": "2026-12-21",
        "reflected_requests": ["R1", "R2"],
        "unmet_requests": [{"request_id": "R3"}],
    }
    line = describe_request(
        {"name": "publish_schedule", "args": {"draft_id": "W"}}, lambda _id: draft
    )
    assert (
        line["sentence"]
        == "12/21(월)부터 한 주 근무표 공지하기 (직원 요청 2건 반영, 1건은 못 들어줌)"
    )


def test_broken_draft_lookup_still_briefs():
    def boom(_id):
        raise OSError("disk")

    line = describe_request({"name": "publish_schedule", "args": {"draft_id": "X"}}, boom)
    assert line["sentence"] == "근무표를 직원들에게 공지하기"


def test_full_briefing_counts_and_text():
    waiting = [
        {
            "id": "r1",
            "title": "마감 발주",
            "started_at": "2026-12-16T08:00:00",
            "pending": [
                {"name": "send_owner_alert", "args": {"title": "토요일 장터", "body": "손님 +20%"}}
            ],
        }
    ]
    records = [
        {
            "recorded_at": "2026-12-16T07:00:00",
            "deliverables": [
                {"kind": "order", "title": "미금청과 발주", "to": "미금청과", "text": "안녕하세요"},
                {"kind": "alert", "title": "무시", "to": "사장님", "text": "x"},
            ],
        },
        {
            "recorded_at": "2026-12-14T07:00:00",
            "deliverables": [{"kind": "order", "title": "옛날", "to": "a", "text": "b"}],
        },
    ]
    events = [
        {
            "title": "연말 장터",
            "start": "2026-12-19T09:00:00",
            "dine_in_impact_pct": 20,
            "status": "scheduled",
        },
        {
            "title": "작은 일",
            "start": "2026-12-17T09:00:00",
            "dine_in_impact_pct": 5,
            "status": "scheduled",
        },
        {
            "title": "먼 일",
            "start": "2026-12-30T09:00:00",
            "dine_in_impact_pct": 50,
            "status": "scheduled",
        },
        {
            "title": "취소",
            "start": "2026-12-17T09:00:00",
            "dine_in_impact_pct": -30,
            "status": "cancelled",
        },
    ]
    b = _brief(waiting_runs=waiting, records=records, events=events)
    assert (
        b["headline"] == "오늘 챙기실 것: 결정하실 일 1개 · 보낼 문자 1통 · 미리 알아 둘 일정 1개"
    )
    assert [d["title"] for d in b["ready"]] == ["미금청과 발주"]
    assert (
        b["heads_up"][0]["sentence"]
        == "12/19(토) 연말 장터 — 손님 20% 늘 것 같아요. 재료·인원 넉넉히."
    )
    assert "1. 알림 받기: 토요일 장터" in b["text"]
    assert "→ 비서 화면에서 '승인'만 누르시면 돼요." in b["text"]


def test_store_twin_call_and_cut_show_money():
    call = describe_request(
        {
            "name": "request_on_call_staff",
            "args": {"staff_id": "E01", "date": "2026-12-19"},
            "description": "12/19(토) 강민준 빈 칸: 예상 매출 손실 40,000원~240,000원 (하루 예상 1,200,000원). "
            "피크 주방이 3→2명이라 손실이 커요. 일용직 호출 요청을 보낼까요? (약 72,000원)",
        }
    )
    assert call["feature"] == "store_twin"
    assert call["sentence"].startswith("일용직 부르기: 12/19(토) 강민준 빈 칸: 예상 매출 손실")
    assert call["cost"] == "7.2만원" and "보낼까요?" in call["detail"]

    cut = describe_request(
        {
            "name": "apply_absence_order_cut",
            "args": {"staff_id": "E01", "date": "2026-12-19"},
            "description": "12/19(토) 강민준 빈 칸: 예상 매출 손실 10,000원~30,000원 (하루 예상 1,200,000원). "
            "호출 불가. 양상추 1kg 줄이기 진행할까요? (약 25,890원 절약)",
        }
    )
    assert cut["sentence"].startswith("결근 날 발주 줄이기: ") and cut["protect"] == "2.6만원"
    assert cut["detail"] == "호출 불가. 양상추 1kg 줄이기 진행할까요?"
    assert call["detail"] == "피크 주방이 3→2명이라 손실이 커요. 일용직 호출 요청을 보낼까요?"

    bare = describe_request({"name": "request_on_call_staff", "args": {"date": "2026-12-19"}})
    assert bare["sentence"] == "일용직 부르기: 12/19(토) 결근"
