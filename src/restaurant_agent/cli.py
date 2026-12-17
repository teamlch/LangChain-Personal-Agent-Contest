"""실행 진입점.

restaurant-agent replay data/examples/*/events.jsonl
restaurant-agent features          # 등록된 기능 확인
restaurant-agent calendar list     # 공용 캘린더 보기
restaurant-agent calendar export runs/calendar.ics
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.calendar import CalendarStore
from restaurant_agent.core.config import Settings
from restaurant_agent.core.events import Event, dedupe, load_events
from restaurant_agent.core.feature import discover_features
from restaurant_agent.core.notify import Notification, default_notification, from_text
from restaurant_agent.core.profile import (
    OwnerProfile,
    clear_local_location,
    local_location_path,
    save_local_location,
)
from restaurant_agent.core.runlog import RunRecord, write_record
from restaurant_agent.core.runner import APPROVE, EventRun, reject


def notification_for(request: dict[str, Any]) -> Notification:
    """승인 요청 → 알림. 그 도구를 가진 기능이 등록한 알림 함수를 쓰고, 없거나 실패하면 기본 형식."""
    for feature in discover_features():
        make = feature.notifiers.get(request["name"])
        if make is not None:
            try:
                return make(request["args"])
            except Exception:  # 알림 모양 때문에 승인 절차가 멈추면 안 된다
                break
    return default_notification(request["name"], request["args"])


# 한글 자판 상태에서 y/n/d 를 누르면 ㅛ/ㅜ/ㅇ 이 들어온다
_KEY_ALIASES = {"ㅛ": "y", "ㅜ": "n", "ㅇ": "d"}


def _ask(prompt: str) -> str:
    """입력이 끊기면(EOF, 파이프 끝) 빈 답 = 기본값(거절/넘기기)."""
    try:
        answer = input(prompt).strip().lower()
    except EOFError:
        print()
        return ""
    return _KEY_ALIASES.get(answer, answer)


def _indent(text: str) -> str:
    return "\n".join("    " + line if line else "" for line in text.splitlines())


def show_notification(note: Notification, *, expand: bool, ask: bool = False) -> None:
    """알림 한 줄을 보여주고, expand 면 상세까지, ask 면 'd' 를 눌렀을 때 상세를 펼친다."""
    print(f"\n{note.headline()}")
    if expand and note.detail:
        print(_indent(note.detail))
    elif ask and note.detail and _ask("  상세 보기 [d] / 넘기기 [Enter] ") == "d":
        print(_indent(note.detail))


def ask_approval(action_requests: list[dict[str, Any]], auto: str | None) -> list[dict[str, Any]]:
    """승인 요청을 사장님(터미널 사용자)에게 알림으로 보여주고 결정을 받는다.

    알림 한 줄만 먼저 보이고, `d` 를 누르면 상세가 펼쳐진다.
    auto 가 있으면(데모/테스트) 상세까지 출력하고 그 결정으로 자동 응답.
    """
    decisions = []
    for req in action_requests:
        note = notification_for(req)
        show_notification(note, expand=auto is not None)
        answer = auto
        while answer is None:
            answer = _ask("  상세 [d] / 승인 [y] / 거절 [N] ")
            if answer == "d":
                print(_indent(note.detail or "(상세 내용 없음)"))
                answer = None
        decisions.append(APPROVE if answer in ("y", "yes", "approve") else reject())
    return decisions


def run_event(agent, event: Event, auto_approve: str | None, store_name: str = "") -> RunRecord:
    run = EventRun(agent, event, store_name=store_name)
    pending = run.start()
    while pending:
        pending = run.resume(ask_approval(pending, auto_approve))
    return run.record()


def cmd_replay(args: argparse.Namespace) -> None:
    settings = Settings.load()
    profile = OwnerProfile.load(Path(args.profile) if args.profile else settings.profile_path)
    if args.profile:
        # 실행 끝 후속 조치(Feature.followups)도 같은 프로필로 판단하게 한다 (그쪽은 설정 경로를 읽음)
        os.environ["OWNER_PROFILE_PATH"] = str(Path(args.profile).resolve())
    agent = build_agent(profile, model=settings.model)

    events = sorted(
        (e for path in args.events for e in load_events(Path(path))),
        key=lambda e: e.occurred_at,
    )
    passed = list(dedupe(events))
    passed_ids = {id(e) for e in passed}
    for event in events:
        if id(event) not in passed_ids:
            record = RunRecord(
                event.id,
                event.type,
                "-",
                "duplicate",
                "중복 이벤트, 처리 생략",
                occurred_at=event.occurred_at.isoformat(),
            )
        else:
            print(f"\n=== {event.type} ({event.id}) ===")
            record = run_event(agent, event, args.auto_approve, profile.restaurant_name)
        if record.outcome in ("acted", "rejected"):
            show_notification(
                from_text(record.final_answer),
                expand=args.auto_approve is not None,
                ask=args.auto_approve is None,
            )
        print(f"→ {record.outcome}")
        if record.outcome not in ("acted", "rejected"):
            print(_indent(record.final_answer[:300]))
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


def safe_console(*streams) -> None:
    """윈도우 콘솔(cp949)에 이모지 같은 글자가 와도 멈추지 않게: 못 쓰는 글자는 ? 로."""
    for stream in streams or (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")


def main() -> None:
    safe_console()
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
