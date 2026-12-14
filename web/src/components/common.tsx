"use client";

import { AlertCircle } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { type CalendarEvent, KIND_LABEL, OUTCOME_LABEL, type RunRecord, STATUS_LABEL, pct } from "@/lib/api";
import { cn } from "@/lib/utils";

export function ApiErrorAlert({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <Alert>
      <AlertCircle />
      <AlertTitle>불러오지 못했습니다</AlertTitle>
      <AlertDescription>{error}</AlertDescription>
    </Alert>
  );
}

/** 증감(%) 숫자. 0 은 '평시'로 흐리게. */
export function Pct({ value, className }: { value: number; className?: string }) {
  return (
    <span
      className={cn(
        "font-mono tabular-nums",
        value === 0 ? "text-muted-foreground" : value > 0 ? "font-semibold" : "",
        className,
      )}
    >
      {value === 0 ? "평시" : pct(value)}
    </span>
  );
}

/** 증감을 가운데 기준 막대로 (흑백). ±30% 이상이면 끝까지. */
export function ImpactBar({ value }: { value: number }) {
  const width = Math.min(Math.abs(value) / 30, 1) * 50;
  return (
    <div className="relative h-1.5 w-full rounded-full bg-muted" aria-hidden>
      <div className="absolute inset-y-0 left-1/2 w-px bg-border" />
      {value !== 0 && (
        <div
          className={cn("absolute inset-y-0 rounded-full", value > 0 ? "left-1/2 bg-primary" : "right-1/2 bg-muted-foreground")}
          style={{ width: `${width}%` }}
        />
      )}
    </div>
  );
}

export function StatusBadge({ status }: { status: CalendarEvent["status"] }) {
  const variant = status === "scheduled" ? "default" : status === "cancelled" ? "outline" : "secondary";
  return <Badge variant={variant}>{STATUS_LABEL[status] ?? status}</Badge>;
}

export function KindBadge({ kind }: { kind: string }) {
  return <Badge variant="outline">{KIND_LABEL[kind] ?? (kind || "기타")}</Badge>;
}

export function OutcomeBadge({ outcome }: { outcome: RunRecord["outcome"] }) {
  const variant = outcome === "acted" ? "default" : outcome === "error" ? "destructive" : "secondary";
  return <Badge variant={variant}>{OUTCOME_LABEL[outcome] ?? outcome}</Badge>;
}

/** 에이전트 답변을 가볍게 렌더링: 제목(#), 목록(-, 1.), 굵게(**), 표(|) 정도만. */
export function AgentText({ text }: { text: string }) {
  const lines = text.split("\n");
  const blocks: React.ReactNode[] = [];
  let list: string[] = [];
  let table: string[][] = [];
  const flushList = () => {
    if (list.length) {
      blocks.push(
        <ul key={`l${blocks.length}`} className="flex list-disc flex-col gap-1 pl-5">
          {list.map((l, i) => <li key={i}>{inline(l)}</li>)}
        </ul>,
      );
      list = [];
    }
  };
  const flushTable = () => {
    if (table.length) {
      const [head, ...rows] = table;
      blocks.push(
        <div key={`t${blocks.length}`} className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b"><tr>{head.map((c, i) => <th key={i} className="px-2 py-1.5 font-medium">{inline(c)}</th>)}</tr></thead>
            <tbody>{rows.map((r, i) => <tr key={i} className="border-b last:border-0">{r.map((c, j) => <td key={j} className="px-2 py-1.5 align-top">{inline(c)}</td>)}</tr>)}</tbody>
          </table>
        </div>,
      );
      table = [];
    }
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
    if (/^\s*\|/.test(line)) {
      flushList();
      if (/^\s*\|[\s:|-]+\|\s*$/.test(line)) continue; // 구분선
      table.push(line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
      continue;
    }
    flushTable();
    const item = line.match(/^\s*(?:[-*]|\d+\.)\s+(?:\[[ x]\]\s+)?(.*)$/);
    if (item) {
      list.push(item[1]);
      continue;
    }
    flushList();
    if (!line.trim()) continue;
    const heading = line.match(/^#+\s+(.*)$/);
    blocks.push(
      heading ? (
        <p key={`h${blocks.length}`} className="font-semibold">{inline(heading[1])}</p>
      ) : (
        <p key={`p${blocks.length}`}>{inline(line)}</p>
      ),
    );
  }
  flushList();
  flushTable();
  return <div className="flex flex-col gap-2 text-sm leading-relaxed">{blocks}</div>;
}

function inline(text: string): React.ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong> : part,
  );
}
