"use client";

import { Bell, ChevronRight } from "lucide-react";
import { useState } from "react";

import { AgentText, KindBadge, Pct, StatusBadge } from "@/components/common";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ARG_LABEL, type ActionRequest, type Alert, dateTime, dayLabel, timeLabel, toolLabel } from "@/lib/api";
import { cn } from "@/lib/utils";

/** 작은 카드: 아이콘 + 제목 두 줄 + 아래 한 줄. 누르면 onClick (보통 모달 열기). */
export function Tile({
  icon,
  title,
  meta,
  badges,
  onClick,
  muted,
  className,
}: {
  icon?: React.ReactNode;
  title: React.ReactNode;
  meta?: React.ReactNode;
  badges?: React.ReactNode;
  onClick: () => void;
  muted?: boolean;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "group flex w-full items-start gap-3 rounded-xl bg-card p-3 text-left text-sm ring-1 ring-foreground/10 transition hover:bg-muted/60 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
        muted && "opacity-60",
        className,
      )}
    >
      {icon && <span className="mt-0.5 shrink-0 text-muted-foreground [&_svg]:size-4">{icon}</span>}
      <span className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="line-clamp-2 font-medium leading-snug">{title}</span>
        {meta && <span className="truncate text-xs text-muted-foreground">{meta}</span>}
        {badges && <span className="mt-0.5 flex flex-wrap gap-1">{badges}</span>}
      </span>
      <ChevronRight className="mt-0.5 size-4 shrink-0 text-muted-foreground opacity-0 transition group-hover:opacity-100" />
    </button>
  );
}

/** 보낸 알림 카드 → 누르면 전문과 관련 일정을 모달로. */
export function AlertTile({ alert: a }: { alert: Alert }) {
  const [open, setOpen] = useState(false);
  const events = a.events ?? [];
  return (
    <>
      <Tile
        icon={<Bell />}
        title={a.title ?? "(제목 없음)"}
        meta={a.sent_at ? `${dateTime(a.sent_at)} 보냄` : undefined}
        badges={events.length > 0 ? <Badge variant="secondary">관련 일정 {events.length}건</Badge> : undefined}
        onClick={() => setOpen(true)}
      />
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{a.title ?? "(제목 없음)"}</DialogTitle>
            <DialogDescription>{a.sent_at ? `${dateTime(a.sent_at)} 사장님 승인 후 보냄` : "보낸 알림"}</DialogDescription>
          </DialogHeader>
          {a.body && <AgentText text={a.body} />}
          {events.length > 0 && (
            <div className="flex flex-col gap-2">
              <div className="text-xs font-medium text-muted-foreground">관련 일정</div>
              {events.map((e) => (
                <div key={e.id} className="flex flex-col gap-1.5 rounded-lg border p-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium">{e.title}</span>
                    <KindBadge kind={e.kind} />
                    {e.status !== "scheduled" && <StatusBadge status={e.status} />}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {dayLabel(e.start)} {timeLabel(e)} · {e.location || "장소 미정"}
                  </div>
                  <div className="flex gap-4 text-sm">
                    <span>배달 <Pct value={e.delivery_impact_pct} /></span>
                    <span>매장 손님 <Pct value={e.dine_in_impact_pct} /></span>
                  </div>
                  {e.prep_notes[0] && <div className="text-xs">준비: {e.prep_notes[0]}</div>}
                  {e.sources[0] && (
                    <a href={e.sources[0]} target="_blank" rel="noreferrer" className="truncate text-xs text-muted-foreground underline">
                      근거: {hostname(e.sources[0])}
                    </a>
                  )}
                </div>
              ))}
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}

/** 승인 요청 한 건을 쉬운 말로: "사장님께 알림" + 항목별 내용 (내부 id 는 숨김). */
export function ActionView({ action }: { action: ActionRequest }) {
  const entries = Object.entries(action.args).filter(([k, v]) => !HIDDEN_ARGS.has(k) && v !== "" && v !== null && v !== undefined);
  const ids = action.args.event_ids;
  // 실행 뒤 승인(후속 조치)은 사장님이 읽을 설명을 함께 보낸다. 모델 승인 요청의 기본 문구(Tool execution…)는 감춘다
  const note =
    action.description && !action.description.startsWith("Tool execution")
      ? action.description.replaceAll(" / ", "\n")
      : "";
  return (
    <div className="flex flex-col gap-2 rounded-lg border p-3">
      <div className="font-medium">{toolLabel(action.name)}</div>
      {note && <p className="text-sm whitespace-pre-line">{note}</p>}
      {entries.map(([k, v]) => (
        <div key={k} className="flex flex-col gap-0.5">
          <span className="text-xs text-muted-foreground">{ARG_LABEL[k] ?? k}</span>
          <ArgValue value={v} />
        </div>
      ))}
      {Array.isArray(ids) && ids.length > 0 && <span className="text-xs text-muted-foreground">관련 일정 {ids.length}건</span>}
    </div>
  );
}

const HIDDEN_ARGS = new Set(["event_ids"]);

function ArgValue({ value }: { value: unknown }) {
  if (typeof value === "string") return value.includes("\n") ? <AgentText text={value} /> : <span>{value}</span>;
  if (Array.isArray(value)) {
    return (
      <ul className="flex list-disc flex-col gap-0.5 pl-5">
        {value.map((v, i) => (
          <li key={i}>{typeof v === "object" && v !== null ? objectLine(v as Record<string, unknown>) : String(v)}</li>
        ))}
      </ul>
    );
  }
  if (typeof value === "object" && value !== null) return <span>{objectLine(value as Record<string, unknown>)}</span>;
  return <span>{String(value)}</span>;
}

/**
 * 수량+단위를 사람이 읽는 순서로 (core/wording.py 의 with_unit 과 같은 규칙):
 * 160+'30구 판' → '160판(30구)', 2+'4kg 박스(8통)' → '2박스(4kg·8통)', 40+'1개' → '40개',
 * 2+'3kg' → '2개(3kg)', 3+'판' → '3판'
 */
function withUnit(qty: unknown, rawUnit: unknown): string {
  const unit = String(rawUnit ?? "").trim();
  if (!/^\d/.test(unit)) return `${qty}${unit}`;
  const pack = unit.match(/^(\d[\d.,]*\s*[^\d\s]*)\s+(\S+)$/);
  if (pack) {
    const note = pack[2].match(/^([^()]+)\((.+)\)$/);
    const counter = note ? note[1] : pack[2];
    const spec = note ? `${pack[1]}·${note[2]}` : pack[1];
    return `${qty}${counter}(${spec})`;
  }
  const single = unit.match(/^1\s*([^\d\s()×*]+)$/);
  if (single) return `${qty}${single[1]}`;
  return `${qty}개(${unit})`;
}

/** {item: 계란, qty: 3, unit: 판} → "계란 3판", 그 밖은 "항목: 값" 나열 */
function objectLine(o: Record<string, unknown>): string {
  if ("item" in o && "qty" in o) return `${o.item} ${withUnit(o.qty, o.unit)}`;
  return Object.entries(o)
    .map(([k, v]) => `${ARG_LABEL[k] ?? k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
    .join(" · ");
}

function hostname(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return url;
  }
}
