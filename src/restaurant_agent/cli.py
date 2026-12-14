"""실행 진입점.

restaurant-agent replay data/examples/*/events.jsonl
restaurant-agent features          # 등록된 기능 확인
restaurant-agent calendar list     # 공용 캘린더 보기
restaurant-agent calendar export runs/calendar.ics
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.calendar import CalendarStore
from restaurant_agent.core.config import Settings
from restaurant_agent.core.events import Event, dedupe, load_events
from restaurant_agent.core.feature import discover_features
from restaurant_agent.core.profile import (
    OwnerProfile,
    clear_local_location,
    local_location_path,
    save_local_location,
)
from restaurant_agent.core.runlog import RunRecord, write_record
from restaurant_agent.core.runner import APPROVE, EventRun, reject


def ask_approval(action_requests: list[dict[str, Any]], auto: str | None) -> list[dict[str, Any]]:
    """승인 요청을 사장님(터미널 사용자)에게 묻는다. auto 가 있으면 그 결정으로 자동 응답."""
    decisions = []
    for req in action_requests:
        print(f"\n[승인 요청] {req['name']}({req['args']})")
        answer = auto or input("  승인할까요? [y/N] ").strip().lower()
        decisions.append(APPROVE if answer in ("y", "yes", "approve") else reject())
    return decisions


def run_event(agent, event: Event, auto_approve: str | None) -> RunRecord:
    run = EventRun(agent, event)
    pending = run.start()
    while pending:
        pending = run.resume(ask_approval(pending, auto_approve))
    return run.record()


def cmd_replay(args: argparse.Namespace) -> None:
    settings = Settings.load()
    profile = OwnerProfile.load(Path(args.profile) if args.profile else settings.profile_path)
    agent = build_agent(profile, model=settings.model)

    events = sorted(
        (e for path in args.events for e in load_events(Path(path))),
        key=lambda e: e.occurred_at,
    )
    passed = list(dedupe(events))
    passed_ids = {id(e) for e in passed}
    for event in events:
        if id(event) not in passed_ids:
            record = RunRecord(event.id, event.type, "-", "duplicate", "중복 이벤트, 처리 생략")
        else:
            print(f"\n=== {event.type} ({event.id}) ===")
            record = run_event(agent, event, args.auto_approve)
        print(f"→ {record.outcome}: {record.final_answer[:300]}")
        write_record(settings.runs_dir, record)


def cmd_features(_: argparse.Namespace) -> None:
    for f in discover_features():
        print(f"- {f.name}: {f.description}")
        print(f"    tools: {[getattr(t, 'name', t) for t in f.tools]}")
        print(f"    approval_required: {list(f.approval_required)}")


def cmd_calendar(args: argparse.Namespace) -> None:
    store = CalendarStore(Path(args.path) if args.path else Settings.load().calendar_path)
    if args.action == "export":
        out = store.export_ics(Path(args.out))
        print(f"ICS 저장: {out}")
        return
    start = date.today()
    for e in store.query(start, start + timedelta(days=args.days), include_cancelled=True):
        print(
            f"{e.start:%m/%d %H:%M} [{e.category}] {e.title} "
            f"({e.demand_impact_pct:+.0f}%, {e.status}) {e.location}"
        )


def cmd_store(args: argparse.Namespace) -> None:
    path = Path(args.profile) if args.profile else Settings.load().profile_path
    profile = OwnerProfile.load(path)
    if args.action == "set-location":
        if not args.address:
            raise SystemExit('주소가 필요합니다: store set-location "서울 마포구 상암동"')
        print(f"저장: {save_local_location(args.address, args.venue)}")
        profile = OwnerProfile.load(path)
    elif args.action == "reset-location":
        print("로컬 위치를 지웠습니다." if clear_local_location() else "로컬 위치가 없습니다.")
        profile = OwnerProfile.load(path)
    loc = profile.location()
    print(f"매장: {profile.restaurant_name} ({profile.cuisine})")
    print(f"위치: {loc.address}  →  시 {loc.city} / 구 {loc.district} / 동 {loc.neighborhood}")
    print(f"주변 행사장: {', '.join(loc.nearby_venues) or '(없음)'}")
    source = {
        "env": ".env 의 STORE_REGION",
        "local": f"로컬 위치 파일 ({local_location_path()})",
        "profile": f"프로필 ({path})",
    }
    print(f"위치 출처: {source[profile.location_source]}")


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    # 화면(Next.js) 프록시가 연결을 재사용하므로 keep-alive 를 넉넉히 (짧으면 ECONNRESET 이 간헐적으로 남)
    uvicorn.run(
        "restaurant_agent.web.api:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        timeout_keep_alive=75,
    )


def cmd_search(args: argparse.Namespace) -> None:
    """이벤트 탐색의 검색 사용량 확인, 하루 캐시를 스냅샷(심사·데모 재현용)으로 저장."""
    import json

    from restaurant_agent.core.config import Settings
    from restaurant_agent.features.event_scout.search import cache, usage

    Settings.load()  # .env (AGENT_TODAY 등)
    day = args.day or usage.today()
    if args.action == "usage":
        print(json.dumps(usage.summary(day), ensure_ascii=False, indent=2))
    else:
        print(f"스냅샷 저장: {cache.save_snapshot(day)}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="restaurant-agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("replay", help="이벤트 JSONL 파일을 시간순으로 재생")
    p.add_argument(
        "events", nargs="+", help="이벤트 JSONL 경로 (여러 개 가능, 시간순으로 합쳐 재생)"
    )
    p.add_argument("--profile", help="프로필 JSON 경로 (기본: OWNER_PROFILE_PATH)")
    p.add_argument(
        "--auto-approve",
        choices=["y", "n"],
        help="승인 요청에 자동 응답 (데모/테스트용). 생략하면 터미널에서 묻는다.",
    )
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("features", help="등록된 기능 목록")
    p.set_defaults(func=cmd_features)

    p = sub.add_parser("calendar", help="공용 캘린더 보기/내보내기")
    p.add_argument("action", choices=["list", "export"])
    p.add_argument("out", nargs="?", default="runs/calendar.ics", help="export 저장 경로")
    p.add_argument("--days", type=int, default=14, help="list: 오늘부터 며칠")
    p.add_argument("--path", help="캘린더 JSON 경로 (기본: CALENDAR_PATH)")
    p.set_defaults(func=cmd_calendar)

    p = sub.add_parser("store", help="매장 위치 보기/바꾸기 (가상 매장 시연용)")
    p.add_argument("action", choices=["show", "set-location", "reset-location"])
    p.add_argument("address", nargs="?", help='set-location: "시 구 동" (예: 부산 연제구 거제동)')
    p.add_argument("--venue", action="append", help="주변 행사장 직접 추가 (여러 번 가능)")
    p.add_argument("--profile", help="프로필 JSON 경로 (기본: OWNER_PROFILE_PATH)")
    p.set_defaults(func=cmd_store)

    p = sub.add_parser("serve", help="사장님 화면(web/)용 API 서버")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--reload", action="store_true", help="코드 수정 시 자동 재시작 (개발용)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("search", help="이벤트 탐색 검색: 사용량 보기 / 스냅샷 저장")
    p.add_argument("action", choices=["usage", "snapshot"])
    p.add_argument("day", nargs="?", help="YYYY-MM-DD (기본: 오늘 또는 AGENT_TODAY)")
    p.set_defaults(func=cmd_search)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
