"use client";

import { useCallback, useEffect, useState } from "react";

// ---- 타입 (src/restaurant_agent/web/api.py 와 맞춘다) ----------------------------

export type StoreLocation = {
  address: string;
  city: string;
  district: string;
  neighborhood: string;
  nearby_venues: string[];
};

export type Store = {
  owner_name: string;
  restaurant_name: string;
  cuisine: string;
  goal: string;
  signature_menu: string[];
  preferences: Record<string, unknown>;
  location: StoreLocation;
  /** env: .env STORE_REGION / local: 화면·CLI 에서 바꾼 개인 설정 / profile: 공용 프로필 파일 */
  location_source: "env" | "local" | "profile";
};

export type CalendarEvent = {
  id: string;
  title: string;
  category: string;
  kind: string;
  start: string;
  end: string | null;
  all_day: boolean;
  location: string;
  status: "scheduled" | "tentative" | "changed" | "cancelled";
  demand_impact_pct: number;
  delivery_impact_pct: number;
  dine_in_impact_pct: number;
  peak_hours: string;
  confidence: number;
  relevance_score: number;
  reasons: string[];
  prep_notes: string[];
  sources: string[];
  notified_at: string | null;
};

export type ScheduleWeek = { week_start: string; published: boolean; drafts: number };

export type ScheduleView = {
  week_start: string | null;
  /** published: 공지된(또는 기존) 근무표, draft: 공지 전 초안, none: 없음 */
  source: "published" | "draft" | "none";
  draft_id?: string | null;
  has_published?: boolean;
  published_at?: string | null;
  days?: { date: string; weekday: string; open: boolean }[];
  shifts?: { id: string; label: string }[];
  staff?: {
    staff_id: string;
    name: string;
    role: string;
    senior: boolean;
    day_worker: boolean;
    hours: number;
    max_hours: number | null;
    /** 날짜 → ["07:00-13:00", ...] */
    cells: Record<string, string[]>;
    cross_role_dates: string[];
  }[];
  shortages?: { date: string; weekday: string; shift: string; role: string; need: number; have: number }[];
  urgent_absences?: { date: string; staff_id: string; name: string; status: string; gaps: number }[];
  pending_requests?: { request_id: string; name: string; type: string; date: string; reason: string }[];
  drafts?: {
    draft_id: string;
    kind: string;
    created_at: string | null;
    published: boolean;
    /** 이미 공지된 근무표로 대체된 지난 초안 */
    superseded: boolean;
    reflected_requests: number;
    unmet_requests: number;
    call_suggestions: number;
  }[];
  weeks: ScheduleWeek[];
};

export type DayAdjustment = { date: string; total: number; delivery: number; dine_in: number };

export type ActionRequest = { name: string; args: Record<string, unknown>; description?: string };

export type ToolCall = {
  name: string;
  /** main(메인 에이전트), 하위 에이전트 이름, 또는 followup(실행 뒤 승인) */
  agent?: string;
  args: Record<string, unknown>;
  status?: "running" | "ok" | "error" | "rejected" | "interrupted";
  output?: string;
  error?: string;
  ms?: number;
};

export type RunRecord = {
  event_id: string;
  event_type: string;
  thread_id: string;
  outcome: "acted" | "no_action" | "rejected" | "duplicate" | "error";
  final_answer: string;
  tool_calls: ToolCall[];
  approvals: { action: ActionRequest; decision: { type: string; message?: string } }[];
  recorded_at: string;
  /** 화면용 이름 (데모 시나리오 제목 등) */
  title?: string;
  /** 사장님 승인 후 만들어진 결과물 */
  deliverables?: Deliverable[];
  /** 일이 실제로 일어난 시각 (이벤트 occurred_at). 예전 기록에는 없음 */
  occurred_at?: string;
};

/** 승인 후 실행된 행동이 만든 결과물: 복사해서 보낼 본문(text) + 원문(detail) */
export type Deliverable = {
  tool: string;
  kind: "alert" | "order" | "notice" | string;
  title: string;
  to: string;
  text: string;
  detail?: string;
  file?: string;
};

/** 사장님 아침 브리핑 (/api/briefing) */
export type BriefingLine = {
  tool: string;
  feature: string;
  /** 무엇을 하는지 한 문장 */
  sentence: string;
  detail: string;
  /** 쓰는 돈 (예: "7.2만원"), 없으면 "" */
  cost: string;
  /** 아끼는 돈 (예: 발주 줄이기 절약액), 없으면 "" */
  protect: string;
};

export type Briefing = {
  generated_at: string;
  store_name: string;
  greeting: string;
  headline: string;
  asks: { run_id: string; title: string; feature: string; lines: BriefingLine[] }[];
  ready: (Deliverable & { at?: string })[];
  heads_up: { date: string; title: string; impact_pct: number; sentence: string }[];
  /** 카톡 한 통으로 붙여 넣을 본문 */
  text: string;
  /** 비서가 기억하는 사장님 말 (최근 5개) */
  remembered?: OwnerNote[];
};

/** 사장님이 거절하며 직접 한 말. 다음 판단부터 모든 기능이 따른다. */
export type OwnerNote = { id: string; at: string; about: string; text: string };

export type AgentEvent = {
  id: string;
  type: string;
  occurred_at: string;
  payload: Record<string, unknown>;
  source: string;
};

export type LiveRun = {
  id: string;
  event: AgentEvent;
  /** 데모 시나리오 등에서 붙인 화면용 이름 (없으면 이벤트 종류 이름) */
  title?: string;
  status: "running" | "waiting_approval" | "done" | "error";
  started_at: string;
  pending: ActionRequest[];
  record: RunRecord | null;
  error: string;
};

export type Feature = {
  name: string;
  description: string;
  tools: string[];
  approval_required: string[];
  example_events: AgentEvent[];
};

export type Alert = Record<string, unknown> & {
  title?: string;
  body?: string;
  sent_at?: string;
  event_ids?: string[];
  /** 알림이 다룬 캘린더 일정 (API 가 붙여 줌) */
  events?: CalendarEvent[];
};

export type AutopilotItem = {
  at: string;
  title: string;
  source: "schedule" | "inbox";
  /** 어디서 온 일인지: 정기 일정, 손님 제보, 직원 앱 … */
  label: string;
  event_id: string;
  event_type: string;
  run_id?: string | null;
  status?: LiveRun["status"];
  outcome?: RunRecord["outcome"];
};

export type Autopilot = {
  enabled: boolean;
  running: boolean;
  mode: "live" | "demo";
  /** 지금 시각 (빨리감기 데모면 가상 시각) */
  now: string;
  demo_end: string | null;
  demo_done: boolean;
  busy: boolean;
  upcoming: AutopilotItem[];
  activity: AutopilotItem[];
};

export type Scenario = {
  id: string;
  /** 어디서 온 일인지 (손님 제보, 직원 앱 …) */
  label?: string;
  feature: string;
  title: string;
  situation: string;
  expect: string;
  tags: string[];
  ready: boolean;
  /** ready=false 일 때 이유 */
  note?: string;
  /** occurred_at: 데이터 기준일에 맞춘 이벤트 시각 (없으면 지금) */
  event: { type: string; payload: Record<string, unknown>; occurred_at?: string };
};

// ---- 호출 --------------------------------------------------------------------

export class ApiError extends Error {}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers: { "content-type": "application/json", ...init?.headers },
      cache: "no-store",
    });
  } catch {
    throw new ApiError("API 서버에 연결할 수 없습니다. `uv run restaurant-agent serve` 를 실행하세요.");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      if (res.status >= 500) detail = "API 서버에 연결할 수 없습니다. `uv run restaurant-agent serve` 를 실행하세요.";
    }
    throw new ApiError(detail);
  }
  return res.json() as Promise<T>;
}

/** GET 을 불러오고, intervalMs 를 주면 그 주기로 다시 불러온다. reload() 로 바로 다시 불러온다. */
export function useApi<T>(path: string | null, intervalMs?: number) {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({
    path: null,
    data: null,
    error: null,
  });
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!path) return;
    let cancelled = false;
    const load = () =>
      api<T>(path).then(
        (data) => !cancelled && setState({ path, data, error: null }),
        (e) =>
          !cancelled &&
          setState((s) => ({ path, data: s.path === path ? s.data : null, error: e instanceof Error ? e.message : String(e) })),
      );
    void load();
    const timer = intervalMs ? setInterval(load, intervalMs) : undefined;
    return () => {
      cancelled = true;
      if (timer) clearInterval(timer);
    };
  }, [path, intervalMs, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const current = state.path === path;
  // 경로가 바뀌어도 새 결과가 올 때까지 이전 데이터를 보여 준다 (깜빡임 방지)
  return { data: state.data, error: current ? state.error : null, loading: !current, reload };
}

// ---- 표시 도우미 -----------------------------------------------------------------

export function pct(n: number | null | undefined): string {
  if (!n) return "0%";
  return `${n > 0 ? "+" : "−"}${Math.abs(Math.round(n))}%`;
}

const WEEKDAYS = ["일", "월", "화", "수", "목", "금", "토"];

export function dayLabel(iso: string): string {
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  return `${d.getMonth() + 1}/${d.getDate()} (${WEEKDAYS[d.getDay()]})`;
}

export function timeLabel(e: Pick<CalendarEvent, "start" | "all_day">): string {
  const d = new Date(e.start);
  if (e.all_day || (d.getHours() === 0 && d.getMinutes() === 0)) return "종일";
  return d.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false });
}

export function dateTime(iso: string): string {
  const d = new Date(iso);
  return `${dayLabel(iso)} ${d.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false })}`;
}

export const STATUS_LABEL: Record<CalendarEvent["status"], string> = {
  scheduled: "확정",
  tentative: "잠정",
  changed: "변경됨",
  cancelled: "취소",
};

export const KIND_LABEL: Record<string, string> = {
  national_team_match: "국가대표 경기",
  pro_sports_postseason: "프로 결승",
  pro_sports_game: "프로 경기",
  esports_final: "e스포츠 결승",
  game_festival: "게임 페스티벌",
  kpop_concert: "K-POP 콘서트",
  concert: "콘서트",
  musical_classical: "공연",
  exhibition_program: "전시·체험",
  local_festival: "지역 행사",
  public_holiday: "공휴일",
  weather_rain_snow: "비·눈",
  road_closure: "도로 통제",
  menu_hype: "화제",
  other: "기타",
};

export const OUTCOME_LABEL: Record<RunRecord["outcome"], string> = {
  acted: "실행",
  no_action: "개입 안 함",
  rejected: "승인 거절",
  duplicate: "중복",
  error: "오류",
};

export const FEATURE_LABEL: Record<string, string> = {
  sales_ordering: "매출·발주",
  event_scout: "이벤트 탐색",
  shift_scheduler: "근무표",
  store_twin: "근무표↔발주",
};

/** 이벤트 종류(type) → 사장님이 읽을 말 */
export const EVENT_LABEL: Record<string, string> = {
  "event_scout.daily_scan": "동네 일정 점검",
  "event_scout.tip_received": "소식 확인",
  "sales_ordering.daily_sales_closed": "마감 매출 정리",
  "sales_ordering.order_placed": "발주서 점검",
  "shift_scheduler.staff_request_submitted": "직원 근무 요청",
  "shift_scheduler.weekly_schedule_due": "주간 근무표 작성",
  "shift_scheduler.urgent_absence": "직원 긴급 휴무",
  "shift_scheduler.absence_cancelled": "긴급 휴무 취소",
  "sales_ordering.demand_change": "일정 대비 발주",
  "shift_scheduler.demand_change": "일정 대비 인원",
};

export function eventLabel(type: string): string {
  return EVENT_LABEL[type] ?? FEATURE_LABEL[type.split(".")[0]] ?? type;
}

/** 도구 호출명 → 사장님이 읽을 짧은 이름 */
export const TOOL_LABEL: Record<string, string> = {
  task: "하위 에이전트에 맡김",
  // 이벤트 탐색
  web_search: "웹 검색",
  search_upcoming_events: "다가오는 행사 검색",
  check_sns_buzz: "SNS 반응 확인",
  recheck_event: "일정 변동 재확인",
  read_page: "웹 페이지 읽기",
  score_event_relevance: "매출 영향 계산",
  save_calendar_event: "캘린더에 일정 저장",
  list_calendar_changes: "캘린더 변경 확인",
  list_notified_events: "이미 알린 일정 확인",
  send_owner_alert: "사장님께 알림",
  get_sales_context: "매출 기록 조회",
  review_event_predictions: "예측 정확도 점검",
  // 공용 캘린더
  get_calendar_events: "캘린더 일정 조회",
  get_daily_demand_adjustment: "날짜별 수요 보정 조회",
  // 매출·발주
  load_sales_history: "매출 기록 조회",
  load_order_history: "발주 기록 조회",
  analyze_consumption: "재료 소진 분석",
  recommend_order: "발주량 추천",
  check_order_mistakes: "발주 실수 점검",
  submit_order_draft: "발주서 전송",
  request_order_correction: "발주 수정 요청",
  // 근무표
  load_staff_roster: "직원 명단 조회",
  load_staff_requests: "근무 요청 조회",
  load_manager_constraints: "근무 조건 조회",
  load_current_schedule: "현재 근무표 조회",
  estimate_staffing_needs: "필요 인원 계산",
  check_event_staffing: "일정 대비 인원 점검",
  reflect_demand_change: "일정 반영 발주",
  generate_shift_draft: "근무표 초안 작성",
  validate_schedule: "근무표 점검",
  publish_schedule: "근무표 공지",
  handle_urgent_absence: "긴급 휴무 대타 찾기",
  // 근무표↔발주 (매장 트윈)
  assess_absence_impact: "결근 날 매출·발주 영향 계산",
  apply_absence_order_cut: "줄인 발주서 만들기",
  request_on_call_staff: "일용직 호출 요청",
};

export function toolLabel(name: string): string {
  return TOOL_LABEL[name] ?? name;
}

/** 승인 요청 내용의 항목 이름 → 쉬운 말 (모르는 항목은 그대로) */
export const ARG_LABEL: Record<string, string> = {
  title: "제목",
  body: "내용",
  event_ids: "관련 일정",
  supplier: "거래처",
  items: "품목",
  item: "품목",
  qty: "수량",
  unit: "단위",
  order_id: "발주 번호",
  draft_id: "초안 번호",
  week_start: "시작 주",
  target_date: "날짜",
  date: "날짜",
  note: "메모",
  memo: "메모",
  message_to_staff: "직원 공지 문구",
  message: "메시지",
  changes: "바뀐 내용",
  reason: "이유",
  reasons: "이유",
  original_items: "입력된 발주",
  proposed_items: "고친 발주",
  delivery_date: "납품일",
  staff_id: "직원",
};

/** 매장 정보가 바뀌었을 때 다른 화면(사이드바 등)이 다시 불러오도록 알린다. */
export const STORE_UPDATED = "store-updated";

/** 목록 미리보기용: 마크다운 기호를 빼고 한 줄로. */
export function plain(text: string): string {
  return text
    .replace(/^[ \t]*\|[ \t:|-]+\|[ \t]*$/gm, "") // 표 구분선
    .replace(/^[ \t]*\|(.+)\|[ \t]*$/gm, (_, row: string) => row.split("|").map((c) => c.trim()).join(" · "))
    .replace(/\*\*|__|`/g, "")
    .replace(/^\s*(#+|[-*]\s(\[[ x]\]\s)?|\d+\.\s)/gm, "")
    .replace(/\s+/g, " ")
    .trim();
}
