"""승인 후 결과물 만들기 (core/deliverable.py)."""

import json

from restaurant_agent.core import deliverable as D


def test_alert_deliverable():
    d = D.build(
        "send_owner_alert",
        {"title": "장터", "body": "토 배달 +10%", "event_ids": ["a"]},
        {"status": "sent"},
    )
    assert d == {
        "tool": "send_owner_alert",
        "kind": "alert",
        "title": "장터",
        "to": "사장님",
        "text": "토 배달 +10%",
    }


def test_order_text_for_supplier(tmp_path):
    f = tmp_path / "o.md"
    f.write_text("# 발주서", encoding="utf-8")
    out = json.dumps({"status": "drafted", "file": str(f)})
    args = {
        "supplier": "이천계란농장",
        "items": [
            {"item": "계란(특란)", "qty": 11.0, "unit": "30구 판"},
            {"item": "우유", "qty": 2, "unit": "L"},
        ],
        "delivery_date": "2026-12-19",
    }
    d = D.build("submit_order_draft", args, out, store="282브런치")
    assert d["kind"] == "order" and d["to"] == "이천계란농장" and d["detail"] == "# 발주서"
    assert d["text"].splitlines() == [
        "안녕하세요, 282브런치입니다.",
        "이천계란농장 발주 부탁드립니다.",
        "납품: 12/19(토)",
        "- 계란(특란) 11판(30구)",
        "- 우유 2L",
        "감사합니다.",
    ]


def test_failed_action_makes_nothing():
    assert D.build("publish_schedule", {"draft_id": "x"}, {"status": "blocked"}) is None
    assert D.build("submit_order_draft", {"items": []}, "Error: 품목 없음") is None


def test_urgent_notice_goes_only_to_changed_staff():
    out = {
        "status": "published",
        "week_start": "2026-12-14",
        "notice_to": ["정유나", "윤서연"],
        "notice": "[근무 변경]\n- 정유나: 빠짐\n- 윤서연: 대타",
    }
    d = D.build("publish_schedule", {"draft_id": "U-1"}, out)
    assert d["kind"] == "notice" and d["title"] == "긴급 근무 변경 공지"
    assert d["to"] == "정유나, 윤서연" and d["text"].startswith("[근무 변경]")


def test_final_report_reflects_approval_after_run():
    """모델이 '공지 미발송'으로 끝냈어도, 실행 뒤 승인으로 공지됐으면 첫 줄과 끝에 반영한다."""
    from restaurant_agent.core.notify import from_text
    from restaurant_agent.core.runner import with_after

    final = "[대타 확인] 윤서연 · 홀 10:00–15:00 · 공백 없음 · 공지 미발송\n\n대타 배정안입니다."
    made = {"title": "긴급 근무 변경 공지", "to": "정유나, 윤서연"}
    out = with_after(final, [{"name": "publish_schedule", "approved": True, "deliverable": made}])
    assert (
        from_text(out).headline()
        == "[대타 확인] 승인 후 공지 완료 · 윤서연 · 홀 10:00–15:00 · 공백 없음"
    )
    assert "대타 배정안입니다." in out
    assert out.endswith("- 승인: 긴급 근무 변경 공지 → 정유나, 윤서연")

    rejected = with_after(final, [{"name": "publish_schedule", "approved": False}])
    assert from_text(rejected).keywords[0] == "공지 안 함(사장님 거절)"
    assert rejected.endswith("- 거절: 근무표 공지 (실행하지 않음)")

    plain = with_after("그냥 보고", [{"name": "send_owner_alert", "approved": True}])
    assert plain.startswith("그냥 보고") and "- 승인: 사장님 알림" in plain
    assert with_after(final, []) == final
