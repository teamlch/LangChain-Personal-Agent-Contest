from datetime import date, datetime, timedelta

from restaurant_agent.core.calendar import KST, CalendarEvent, CalendarStore, to_ics
from restaurant_agent.core.calendar_tools import get_calendar_events, get_daily_demand_adjustment

T0 = datetime(2026, 12, 15, 9, 0, tzinfo=KST)


def _match(**kw):
    base = dict(
        title="한국 vs 일본 축구 A매치",
        category="sports",
        start=datetime(2026, 12, 20, 20, 0, tzinfo=KST),
        location="전국 중계",
        demand_impact_pct=35,
        delivery_impact_pct=40,
        dine_in_impact_pct=25,
        sources=["https://example.com/a"],
    )
    return CalendarEvent(**{**base, **kw})


def test_same_title_gets_same_id_even_if_date_changes():
    assert _match().id == _match(start=datetime(2026, 12, 21, 20, tzinfo=KST)).id
    assert _match().id != _match(title="다른 경기").id


def test_upsert_create_unchanged_update(tmp_path):
    store = CalendarStore(tmp_path / "cal.json")
    assert store.upsert(_match(), at=T0).action == "created"
    assert store.upsert(_match(), at=T0).action == "unchanged"
    # 영향 수치가 조금 바뀐 건 변동 아님
    assert store.upsert(_match(demand_impact_pct=37), at=T0).action == "unchanged"

    later = T0 + timedelta(days=1)
    moved = store.upsert(_match(start=datetime(2026, 12, 21, 20, tzinfo=KST)), at=later)
    assert moved.action == "updated"
    assert [c.field for c in moved.changes] == ["start"]
    assert moved.event.status == "changed"
    assert moved.event.created_at == T0
    assert [e.id for e, _ in store.changes_since(later)] == [moved.event.id]


def test_sources_merge_and_notified_kept(tmp_path):
    store = CalendarStore(tmp_path / "cal.json")
    ev = store.upsert(_match(), at=T0).event
    store.mark_notified([ev.id], at=T0)
    again = store.upsert(_match(sources=["https://example.com/b"]), at=T0).event
    assert again.sources == ["https://example.com/a", "https://example.com/b"]
    assert again.notified_at == T0


def test_query_and_daily_adjustment(tmp_path):
    store = CalendarStore(tmp_path / "cal.json")
    store.upsert(_match())
    store.upsert(_match(title="상암 불꽃축제", category="festival", demand_impact_pct=20))
    store.upsert(_match(title="취소된 행사", status="cancelled", demand_impact_pct=50))
    assert len(store.query(date(2026, 12, 20), date(2026, 12, 20))) == 2
    assert len(store.query(categories=["festival"])) == 1
    assert len(store.query(min_impact_pct=30)) == 1
    assert store.daily_demand_adjustment(date(2026, 12, 20)) == 55
    assert store.daily_demand_adjustment(date(2026, 12, 21)) == 0


def test_ics_export():
    ics = to_ics([_match(), _match(title="크리스마스", category="holiday", all_day=True)])
    assert ics.startswith("BEGIN:VCALENDAR")
    assert ics.count("BEGIN:VEVENT") == 2
    assert "DTSTART:20261220T110000Z" in ics  # 20:00 KST
    assert "DTSTART;VALUE=DATE:20261220" in ics


def test_read_tools(tmp_path, monkeypatch):
    path = tmp_path / "cal.json"
    monkeypatch.setenv("CALENDAR_PATH", str(path))
    CalendarStore(path).upsert(_match())
    out = get_calendar_events.invoke({"start_date": "2026-12-19", "end_date": "2026-12-21"})
    assert out["count"] == 1
    assert "history" not in out["events"][0]
    adj = get_daily_demand_adjustment.invoke({"start_date": "2026-12-20", "end_date": "2026-12-21"})
    assert adj["adjustment_pct_by_date"] == {
        "2026-12-20": {"total": 35.0, "delivery": 40.0, "dine_in": 25.0},
        "2026-12-21": {"total": 0.0, "delivery": 0.0, "dine_in": 0.0},
    }


def test_parallel_upserts_do_not_collide_or_lose_events(tmp_path):
    """에이전트가 저장 도구를 병렬로 부르는 경우 (실제 실행에서 발생한 버그)."""
    from concurrent.futures import ThreadPoolExecutor

    store = CalendarStore(tmp_path / "cal.json")
    events = [_match(title=f"행사 {i}") for i in range(30)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(store.upsert, events))
    assert all(r.action == "created" for r in results)
    assert len(store.query()) == 30
    assert not list(tmp_path.glob("*.tmp"))


def test_all_day_event_does_not_spill_into_next_day(tmp_path):
    store = CalendarStore(tmp_path / "c.json")
    store.upsert(
        CalendarEvent(
            title="종일 행사",
            category="festival",
            start=datetime(2026, 12, 19, tzinfo=KST),
            all_day=True,
            demand_impact_pct=10,
            dine_in_impact_pct=13,
        )
    )
    assert store.daily_channel_adjustment(date(2026, 12, 19))["dine_in"] == 13
    assert store.daily_channel_adjustment(date(2026, 12, 20))["dine_in"] == 0
