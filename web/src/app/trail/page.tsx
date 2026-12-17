"use client";

import { ArrowDown, Ban, Check, CircleSlash, Copy, Eye, Inbox, MessageSquareQuote, Send, X } from "lucide-react";
import { useState } from "react";

import { ApiErrorAlert, OutcomeBadge } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ARG_LABEL,
  type OwnerNote,
  type RunRecord,
  type ToolCall,
  dateTime,
  eventLabel,
  plain,
  toolLabel,
  useApi,
} from "@/lib/api";

/**
 * 판단 기록: 비서가 한 일을 하나도 빠짐없이, 사장님 말로.
 * 이벤트 1건 = 들어온 일 → 비서가 본 것 → 비서 판단 → 사장님 결정 → 밖으로 나간 것.
 * 실행 기록(runs/*.jsonl)과 사장님 말(owner_notes)만 읽는다. 모델을 부르지 않는다.
 */

/** 밖에 영향을 주는 도구 (사장님 승인 없이는 실행되지 않음) */
const OUTWARD = new Set([
  "send_owner_alert",
  "submit_order_draft",
  "request_order_correction",
  "publish_schedule",
  "request_on_call_staff",
  "apply_absence_order_cut",
]);

type Filter = "all" | "asked" | "quiet" | "rejected";
const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "전체" },
  { key: "asked", label: "사장님께 물은 일" },
  { key: "rejected", label: "거절한 일" },
  { key: "quiet", label: "물을 것 없던 일" },
];

function isQuiet(r: RunRecord) {
  return r.outcome === "no_action" || r.outcome === "duplicate" || (r.outcome === "acted" && r.approvals.length === 0);
}

function matches(r: RunRecord, f: Filter) {
  if (f === "asked") return r.approvals.length > 0;
  if (f === "rejected") return r.approvals.some((a) => a.decision.type !== "approve");
  if (f === "quiet") return isQuiet(r);
  return true;
}

/** 비서가 읽어 본 것 (도구 이름을 사장님 말로, 같은 것은 한 번만) */
function looked(calls: ToolCall[]): string[] {
  const seen: string[] = [];
  for (const c of calls) {
    if (c.name === "task" || OUTWARD.has(c.name) || c.agent === "followup") continue;
    const label = toolLabel(c.name);
    if (!seen.includes(label)) seen.push(label);
  }
  return seen;
}

function firstLine(text: string) {
  const line = text.split("\n").find((l) => l.trim()) ?? "";
  return plain(line).replace(/^\[NO_ACTION\]\s*/, "");
}

/** 승인 요청 입력에서 사장님이 알아볼 대표 값 한두 개 */
function argBrief(args: Record<string, unknown>): string {
  const out: string[] = [];
  for (const [k, v] of Object.entries(args)) {
    if (out.length >= 2) break;
    if (v === null || v === undefined || v === "" || typeof v === "object") continue;
    out.push(`${ARG_LABEL[k] ?? k} ${String(v).slice(0, 40)}`);
  }
  return out.join(" · ");
}

function ownerWords(message?: string): string {
  if (!message) return "";
  const i = message.indexOf("사장님 말:");
  return i >= 0 ? message.slice(i + "사장님 말:".length).trim() : "";
}

export default function TrailPage() {
  const runs = useApi<{ runs: RunRecord[] }>("/api/runs?limit=200", 5000);
  const notes = useApi<{ notes: OwnerNote[] }>("/api/owner-notes", 10000);
  const [filter, setFilter] = useState<Filter>("all");
  const all = runs.data?.runs ?? [];
  const shown = all.filter((r) => matches(r, filter));

  const asked = all.reduce((n, r) => n + r.approvals.length, 0);
  const approved = all.reduce((n, r) => n + r.approvals.filter((a) => a.decision.type === "approve").length, 0);
  const tiles = [
    { label: "들어온 일", value: all.length, icon: <Inbox /> },
    { label: "조용히 넘김", value: all.filter((r) => r.outcome === "no_action").length, icon: <CircleSlash /> },
    { label: "중복 막음", value: all.filter((r) => r.outcome === "duplicate").length, icon: <Ban /> },
    { label: "사장님께 물음", value: asked, sub: `승인 ${approved} · 거절 ${asked - approved}`, icon: <Check /> },
    { label: "밖으로 나간 것", value: all.reduce((n, r) => n + (r.deliverables?.length ?? 0), 0), sub: "모두 승인 후", icon: <Send /> },
    { label: "기억한 사장님 말", value: notes.data?.notes.length ?? 0, icon: <MessageSquareQuote /> },
  ];

  return (
    <>
      <PageHeader
        title="판단 기록"
        description="비서가 한 일을 빠짐없이 남깁니다. 무엇이 들어왔고, 무엇을 봤고, 무엇을 하자고 했고, 사장님이 뭐라고 했고, 무엇이 나갔는지."
      />
      <PageBody>
        <ApiErrorAlert error={runs.error} />

        <section className="grid grid-cols-2 gap-3 @3xl/main:grid-cols-6">
          {tiles.map((t) => (
            <Card key={t.label} size="sm">
              <CardHeader>
                <CardDescription className="flex items-center gap-1.5 [&_svg]:size-3.5">
                  {t.icon}
                  {t.label}
                </CardDescription>
                <CardTitle className="text-2xl tabular-nums">{t.value}</CardTitle>
                {t.sub && <p className="text-xs text-muted-foreground">{t.sub}</p>}
              </CardHeader>
            </Card>
          ))}
        </section>

        <p className="text-sm text-muted-foreground">
          알림·발주·근무표 공지·일용직 호출처럼 밖으로 나가는 일은 사장님이 승인하기 전에는 하나도 실행되지 않습니다.
          거절하며 남긴 한마디는 다음 판단부터 모든 기능이 따릅니다.
        </p>

        {(notes.data?.notes.length ?? 0) > 0 && (
          <Card size="sm">
            <CardHeader>
              <CardTitle className="text-sm">비서가 기억하는 사장님 말</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-1.5 text-sm">
              {notes.data!.notes.map((n) => (
                <div key={n.id} className="flex gap-2">
                  <span className="shrink-0 text-muted-foreground">{dateTime(n.at)}</span>
                  <span>“{n.text}”</span>
                </div>
              ))}
            </CardContent>
          </Card>
        )}

        <div className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => (
            <Button key={f.key} size="sm" variant={filter === f.key ? "default" : "outline"} onClick={() => setFilter(f.key)}>
              {f.label} ({all.filter((r) => matches(r, f.key)).length})
            </Button>
          ))}
        </div>

        <section className="flex flex-col gap-3">
          {shown.length === 0 && <p className="text-sm text-muted-foreground">아직 기록이 없습니다.</p>}
          {shown.map((r) => (
            <TrailCard key={`${r.thread_id}-${r.recorded_at}`} r={r} />
          ))}
        </section>
      </PageBody>
    </>
  );
}

function Step({ icon, label, children }: { icon: React.ReactNode; label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[7.5rem_1fr] gap-3 text-sm">
      <div className="flex items-start gap-1.5 text-muted-foreground [&_svg]:mt-0.5 [&_svg]:size-3.5">
        {icon}
        {label}
      </div>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

function TrailCard({ r }: { r: RunRecord }) {
  const seen = looked(r.tool_calls);
  const answer = firstLine(r.final_answer);
  return (
    <Card size="sm">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
          {r.title || eventLabel(r.event_type)} <OutcomeBadge outcome={r.outcome} />
        </CardTitle>
        <CardDescription>
          {r.occurred_at ? `${dateTime(r.occurred_at)} 들어옴` : `${dateTime(r.recorded_at)} 처리`} · {eventLabel(r.event_type)} · 기록 번호{" "}
          {r.event_id}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        <Step icon={<Eye />} label="비서가 본 것">
          {r.outcome === "duplicate" ? (
            <span className="text-muted-foreground">이미 처리한 일이라 다시 보지 않음</span>
          ) : seen.length ? (
            <div className="flex flex-wrap gap-1">
              {seen.map((s) => (
                <Badge key={s} variant="secondary">{s}</Badge>
              ))}
            </div>
          ) : (
            <span className="text-muted-foreground">따로 조회할 필요 없음</span>
          )}
        </Step>
        <ArrowDown className="ml-1 size-3 text-muted-foreground" />
        <Step icon={<MessageSquareQuote />} label="비서 판단">
          {answer || <span className="text-muted-foreground">-</span>}
        </Step>
        <ArrowDown className="ml-1 size-3 text-muted-foreground" />
        <Step icon={<Check />} label="사장님 결정">
          {r.approvals.length === 0 ? (
            <span className="text-muted-foreground">
              {r.outcome === "duplicate" ? "물을 것 없음 (중복)" : "물을 것 없음 — 밖으로 나가는 일이 없어 알려만 드림"}
            </span>
          ) : (
            <ul className="flex flex-col gap-1">
              {r.approvals.map((a, i) => {
                const ok = a.decision.type === "approve";
                const words = ownerWords(a.decision.message);
                return (
                  <li key={i} className="flex flex-wrap items-center gap-1.5">
                    <Badge variant={ok ? "default" : "outline"}>
                      {ok ? <Check /> : <X />}
                      {ok ? "승인" : "거절"}
                    </Badge>
                    <span className="font-medium">{toolLabel(a.action.name)}</span>
                    <span className="text-muted-foreground">{argBrief(a.action.args)}</span>
                    {words && <span className="w-full pl-1 text-muted-foreground">사장님 말: “{words}” → 기억함</span>}
                  </li>
                );
              })}
            </ul>
          )}
        </Step>
        <ArrowDown className="ml-1 size-3 text-muted-foreground" />
        <Step icon={<Send />} label="밖으로 나간 것">
          {(r.deliverables?.length ?? 0) === 0 ? (
            <span className="text-muted-foreground">없음</span>
          ) : (
            <div className="flex flex-col gap-1">
              {r.deliverables!.map((d, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <Copy className="size-3.5 text-muted-foreground" />
                  <span>{d.title}</span>
                  {d.to && <span className="text-muted-foreground">→ {d.to}</span>}
                </div>
              ))}
            </div>
          )}
        </Step>
      </CardContent>
    </Card>
  );
}
