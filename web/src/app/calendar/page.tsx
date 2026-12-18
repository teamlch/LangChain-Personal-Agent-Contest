"use client";

import { ChevronLeft, ChevronRight, Download, ExternalLink } from "lucide-react";
import { useState } from "react";

import { ApiErrorAlert, KindBadge, Pct, StatusBadge } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { type CalendarEvent, KIND_LABEL, STATUS_LABEL, dayLabel, pct, timeLabel, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";

const WEEKDAYS = ["일", "월", "화", "수", "목", "금", "토"];

// 날짜는 "YYYY-MM-DD" 글자로 다룬다 (보는 사람 PC 의 시간대에 흔들리지 않게)
const iso = (d: Date) => d.toISOString().slice(0, 10);
const utc = (day: string) => new Date(`${day}T00:00:00Z`);
const addDays = (day: string, n: number) => iso(new Date(utc(day).getTime() + n * 86_400_000));
/** "YYYY-MM" 에서 n 달 이동 */
const addMonths = (month: string, n: number) => {
  const [y, m] = month.split("-").map(Number);
  return iso(new Date(Date.UTC(y, m - 1 + n, 1))).slice(0, 7);
};

/** 그 달이 들어가는 주 단위 칸 (일요일 시작, 4~6주) */
function monthGrid(month: string): string[] {
  const first = `${month}-01`;
  const last = addDays(`${addMonths(month, 1)}-01`, -1);
  const start = addDays(first, -utc(first).getUTCDay());
  const end = addDays(last, 6 - utc(last).getUTCDay());
  const out: string[] = [];
  for (let d = start; d <= end; d = addDays(d, 1)) out.push(d);
  return out;
}

/** 일정이 걸치는 마지막 날. 0시에 끝나면 그 전날까지 */
function lastDay(e: CalendarEvent): string {
  const first = e.start.slice(0, 10);
  if (!e.end) return first;
  const end = e.end.slice(0, 10);
  const last = e.end.slice(11, 16) === "00:00" ? addDays(end, -1) : end;
  return last > first ? last : first;
}

export default function CalendarPage() {
  const [picked, setPicked] = useState<string | null>(null);
  const [selected, setSelected] = useState<CalendarEvent | null>(null);
  // '오늘'은 서버 기준
  const base = useApi<{ start: string }>("/api/calendar?days=0");
  const today = base.data?.start ?? null;
  const month = picked ?? today?.slice(0, 7) ?? null;
  const grid = month ? monthGrid(month) : [];
  const { data, error, loading } = useApi<{ events: CalendarEvent[] }>(
    month ? `/api/calendar?start=${grid[0]}&days=${grid.length - 1}` : null,
  );
  const events = data?.events ?? [];
  const inMonth = events.filter((e) => month && e.start.slice(0, 7) <= month && lastDay(e).slice(0, 7) >= month);

  return (
    <>
      <PageHeader
        title="캘린더"
        description="에이전트가 찾은, 매출에 영향을 줄 일정. 일정이 없는 날은 평시입니다."
      />
      <PageBody>
        <ApiErrorAlert error={base.error ?? error} />
        {!month ? (
          !base.error && <Skeleton className="h-96 w-full" />
        ) : (
          <section className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="mr-1 text-lg font-semibold tabular-nums" aria-live="polite">
                {Number(month.slice(0, 4))}년 {Number(month.slice(5))}월
              </h2>
              <Button variant="outline" size="icon-sm" aria-label="이전 달" onClick={() => setPicked(addMonths(month, -1))}>
                <ChevronLeft />
              </Button>
              <Button variant="outline" size="icon-sm" aria-label="다음 달" onClick={() => setPicked(addMonths(month, 1))}>
                <ChevronRight />
              </Button>
              <Button variant="outline" size="sm" disabled={month === today?.slice(0, 7)} onClick={() => setPicked(null)}>
                오늘
              </Button>
              <span className="ml-auto text-sm text-muted-foreground">
                {loading ? "불러오는 중" : `이 달 일정 ${inMonth.length}건`}
              </span>
            </div>

            <div className="overflow-hidden rounded-xl border bg-card">
              <div className="grid grid-cols-7 border-b text-center text-xs font-medium text-muted-foreground">
                {WEEKDAYS.map((w) => (
                  <div key={w} className="py-2">
                    {w}
                  </div>
                ))}
              </div>
              <div className="grid grid-cols-7">
                {grid.map((day, i) => (
                  <div
                    key={day}
                    className={cn(
                      "flex min-h-20 min-w-0 flex-col gap-1 p-1 @2xl/main:min-h-28 @2xl/main:p-1.5",
                      i % 7 !== 6 && "border-r",
                      i < grid.length - 7 && "border-b",
                      !day.startsWith(month) && "bg-muted/40",
                    )}
                  >
                    <span
                      aria-current={day === today ? "date" : undefined}
                      className={cn(
                        "flex size-6 items-center justify-center rounded-full text-xs tabular-nums",
                        day === today
                          ? "bg-primary font-semibold text-primary-foreground"
                          : !day.startsWith(month) && "text-muted-foreground",
                      )}
                    >
                      {Number(day.slice(8))}
                    </span>
                    {events
                      .filter((e) => e.start.slice(0, 10) <= day && day <= lastDay(e))
                      .map((e) => (
                        <EventChip key={e.id} event={e} onOpen={() => setSelected(e)} />
                      ))}
                  </div>
                ))}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
              <Legend className={CHIP.up}>▲ 매출 늘어날 일정</Legend>
              <Legend className={CHIP.down}>▼ 매출 줄어들 일정</Legend>
              <Legend className={CHIP.flat}>매출 평시</Legend>
              <span>점선은 잠정, 가운데 줄은 취소된 일정. 누르면 근거와 준비할 것이 나옵니다.</span>
            </div>
          </section>
        )}
        <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <Download className="size-4" />
          휴대폰 캘린더로 보내려면 <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">uv run restaurant-agent calendar export</code>
        </div>
      </PageBody>
      <Dialog open={selected !== null} onOpenChange={(open) => !open && setSelected(null)}>
        {selected && <EventDetail event={selected} />}
      </Dialog>
    </>
  );
}

const CHIP = {
  up: "border-primary bg-primary text-primary-foreground",
  down: "border-foreground bg-background text-foreground",
  flat: "border-transparent bg-muted text-foreground",
};

function Legend({ className, children }: { className: string; children: React.ReactNode }) {
  return <span className={cn("rounded-md border px-1.5 py-0.5", className)}>{children}</span>;
}

/** 달력 칸 안의 일정 하나. 마우스를 올리거나 키보드로 고르면 요약, 누르면 자세히. */
function EventChip({ event: e, onOpen }: { event: CalendarEvent; onOpen: () => void }) {
  const way = e.demand_impact_pct > 0 ? "up" : e.demand_impact_pct < 0 ? "down" : "flat";
  return (
    <Tooltip>
      <TooltipTrigger
        onClick={onOpen}
        className={cn(
          "block w-full cursor-pointer truncate rounded-md border px-1.5 py-0.5 text-left text-xs outline-none hover:opacity-80 focus-visible:ring-2 focus-visible:ring-ring",
          CHIP[way],
          e.status === "tentative" && "border-dashed bg-background text-foreground",
          e.status === "cancelled" && "border-transparent bg-muted text-muted-foreground line-through",
        )}
      >
        {way === "up" ? "▲ " : way === "down" ? "▼ " : ""}
        {e.title}
      </TooltipTrigger>
      <TooltipContent className="flex-col items-start gap-1 py-2">
        <span className="font-semibold">{e.title}</span>
        <span>
          {timeLabel(e)} · {e.location || "장소 미정"}
        </span>
        <span className="tabular-nums">
          매출 {change(e.demand_impact_pct)} · 배달 {change(e.delivery_impact_pct)} · 내방 {change(e.dine_in_impact_pct)}
        </span>
        <span className="opacity-70">
          {KIND_LABEL[e.kind] ?? "기타"} · {STATUS_LABEL[e.status] ?? e.status}
        </span>
      </TooltipContent>
    </Tooltip>
  );
}

const change = (n: number) => (Math.round(n) === 0 ? "평시" : pct(n));

function EventDetail({ event: e }: { event: CalendarEvent }) {
  const last = lastDay(e);
  return (
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{e.title}</DialogTitle>
        <DialogDescription>
          {dayLabel(e.start)}
          {last !== e.start.slice(0, 10) && ` ~ ${dayLabel(last)}`} {timeLabel(e)} · {e.location || "장소 미정"}
          {e.peak_hours && ` · 피크 ${e.peak_hours}`}
        </DialogDescription>
      </DialogHeader>
      <div className="flex flex-wrap items-center gap-1.5">
        <KindBadge kind={e.kind} />
        <StatusBadge status={e.status} />
        {e.notified_at && <span className="text-xs text-muted-foreground">사장님께 알림 보냄</span>}
      </div>
      <dl className="grid grid-cols-3 gap-2 text-center">
        {[
          ["매출", e.demand_impact_pct],
          ["배달", e.delivery_impact_pct],
          ["내방", e.dine_in_impact_pct],
        ].map(([label, value]) => (
          <div key={label} className="rounded-lg bg-muted py-2">
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd><Pct value={Number(value)} /></dd>
          </div>
        ))}
      </dl>
      <Detail title="준비할 것">{e.prep_notes}</Detail>
      <Detail title="근거">{e.reasons}</Detail>
      <div>
        <h4 className="mb-1.5 text-xs font-medium text-muted-foreground">출처 · 신뢰도 {Math.round(e.confidence * 100)}%</h4>
        <ul className="flex flex-col gap-1">
          {e.sources.map((s) => (
            <li key={s}>
              <Source value={s} />
            </li>
          ))}
        </ul>
      </div>
    </DialogContent>
  );
}

/** 출처는 주소일 수도, "공지 원문: 분당구청 문자" 같은 글일 수도 있다. */
function Source({ value }: { value: string }) {
  if (!/^https?:\/\//.test(value) || !URL.canParse(value)) return <span>{value}</span>;
  return (
    <a href={value} target="_blank" rel="noreferrer" className="inline-flex max-w-full items-center gap-1 underline underline-offset-4">
      <span className="truncate">{new URL(value).hostname}</span>
      <ExternalLink className="size-3 shrink-0" />
    </a>
  );
}

function Detail({ title, children }: { title: string; children: string[] }) {
  return (
    <div>
      <h4 className="mb-1.5 text-xs font-medium text-muted-foreground">{title}</h4>
      {children.length ? (
        <ul className="flex list-disc flex-col gap-1 pl-4">
          {children.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      ) : (
        <p className="text-muted-foreground">없음</p>
      )}
    </div>
  );
}
