"""알림: 키워드 한 줄 + 눌러서(d) 펼치는 상세."""

from restaurant_agent import cli
from restaurant_agent.core.notify import (
    Notification,
    default_notification,
    from_text,
    message_text,
)


def test_headline_joins_keywords_and_caps_at_five():
    note = Notification("발주 확인", ["a", "b", " ", "c", "d", "e", "f"])
    assert note.headline() == "[발주 확인] a · b · c · d · e"


def test_from_text_splits_headline_and_detail():
    note = from_text(
        "[수정 발주 완료] 한빛축산 · 닭 400→70마리 · 폐기 위험 해소\n\n발주표 ...\n근거 ..."
    )
    assert note.title == "수정 발주 완료"
    assert note.keywords == ["한빛축산", "닭 400→70마리", "폐기 위험 해소"]
    assert note.detail == "발주표 ...\n근거 ..."


def test_from_text_without_headline_keeps_everything_as_detail():
    note = from_text("그냥 긴 보고 첫 줄입니다\n둘째 줄")
    assert note.title == "알림" and note.keywords == ["그냥 긴 보고 첫 줄입니다"]
    assert note.detail == "그냥 긴 보고 첫 줄입니다\n둘째 줄"


def test_default_notification_is_readable():
    note = default_notification("send_alert", {"title": "경기", "body": "x" * 50})
    assert note.headline() == "[승인 요청] send_alert · 경기"
    assert '"body"' in note.detail


def test_message_text_drops_thinking_blocks():
    content = [
        {"type": "thinking", "thinking": "...", "signature": "abc"},
        {"type": "text", "text": "[발주 확인] 문제 없음"},
    ]
    assert message_text(content) == "[발주 확인] 문제 없음"


def test_unknown_tool_falls_back_to_default():
    note = cli.notification_for({"name": "no_such_tool", "args": {"a": "b"}})
    assert note.title == "승인 요청"


def test_approval_shows_headline_then_detail_on_d(monkeypatch, capsys):
    answers = iter(["d", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    req = {"name": "no_such_tool", "args": {"supplier": "한빛축산"}}
    decisions = cli.ask_approval([req], auto=None)
    out = capsys.readouterr().out
    assert decisions == [{"type": "approve"}]
    headline_at = out.index("[승인 요청] no_such_tool · 한빛축산")
    assert out.index('"supplier"') > headline_at  # 상세는 d 를 누른 뒤에


def test_approval_hides_detail_until_asked(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    decisions = cli.ask_approval([{"name": "no_such_tool", "args": {"x": "y"}}], auto=None)
    assert decisions[0]["type"] == "reject"
    assert '"x"' not in capsys.readouterr().out


def test_from_text_keeps_dates_and_fractions():
    note = from_text("[발주 확인] 한빛축산 · 납품 12/16 · 1/2박스")
    assert note.keywords == ["한빛축산", "납품 12/16", "1/2박스"]


def test_from_text_reads_bold_or_heading_headline():
    assert from_text("**[발주 확인] a · b**\n상세").headline() == "[발주 확인] a · b"
    assert from_text("## [발주 확인] a · b\n상세").detail == "상세"


def test_headline_is_always_one_line():
    assert (
        Notification("발주\n수정", ["한빛\n축산", "  a   b "]).headline()
        == "[발주 수정] 한빛 축산 · a b"
    )


def test_closed_stdin_means_reject(monkeypatch):
    def eof(_prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    decisions = cli.ask_approval([{"name": "x", "args": {}}], auto=None)
    assert decisions[0]["type"] == "reject"
    cli.show_notification(Notification("a", ["b"], "c"), expand=False, ask=True)  # 멈추지 않음


def test_korean_keyboard_keys(monkeypatch):
    answers = iter(["ㅇ", "ㅛ"])  # 한글 자판의 d, y
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert cli.ask_approval([{"name": "x", "args": {"a": "b"}}], auto=None) == [{"type": "approve"}]


def test_cp949_console_does_not_crash_on_emoji(monkeypatch):
    import io

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp949")
    cli.safe_console(stream)
    monkeypatch.setattr("sys.stdout", stream)
    cli.show_notification(Notification("발주", ["닭🐔 400→70마리"], "상세"), expand=True)
    stream.flush()
    assert "닭?".encode("cp949") in raw.getvalue()


def test_broken_notifier_falls_back(monkeypatch):
    from restaurant_agent.features.sales_ordering import FEATURE

    def boom(_args):
        raise RuntimeError("bug")

    monkeypatch.setitem(FEATURE.notifiers, "submit_order_draft", boom)
    note = cli.notification_for({"name": "submit_order_draft", "args": {"supplier": "x"}})
    assert note.title == "승인 요청"
