"use client";

import { Download, ExternalLink } from "lucide-react";
import { useState } from "react";

import { ApiErrorAlert, KindBadge, Pct, StatusBadge } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { Card, CardContent } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { type CalendarEvent, dayLabel, timeLabel, useApi } from "@/lib/api";

const RANGES = [7, 14, 30];

export default function CalendarPage() {
  const [days, setDays] = useState(14);
  const [open, setOpen] = useState<string | null>(null);
  const { data, error, loading } = useApi<{ events: CalendarEvent[] }>(`/api/calendar?days=${days}`);
  const events = data?.events ?? [];

  return (
    <>
      <PageHeader
        title="캘린더"
        description="에이전트가 찾은, 매출에 영향을 줄 일정. 여기에 없는 날은 평시입니다."
        actions={
          <Tabs value={String(days)} onValueChange={(v) => setDays(Number(v))}>
            <TabsList>
              {RANGES.map((d) => (
                <TabsTrigger key={d} value={String(d)}>
                  {d}일
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        }
      />
      <PageBody>
        <ApiErrorAlert error={error} />
        <Card>
          <CardContent>
            {loading && !data ? (
              <Skeleton className="h-64 w-full" />
            ) : events.length === 0 ? (
              <Empty>
                <EmptyHeader>
                  <EmptyTitle>{days}일 안에 기록된 일정이 없습니다</EmptyTitle>
                  <EmptyDescription>대시보드에서 이벤트 스캔을 실행해 보세요.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-32">일시</TableHead>
                    <TableHead>일정</TableHead>
                    <TableHead className="w-20 text-right">배달</TableHead>
                    <TableHead className="w-20 text-right">내방</TableHead>
                    <TableHead className="w-20 text-right">매출</TableHead>
                    <TableHead className="w-20">상태</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {events.map((e) => (
                    <EventRow key={e.id} event={e} open={open === e.id} onToggle={() => setOpen(open === e.id ? null : e.id)} />
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Download className="size-4" />
          휴대폰 캘린더로 보내려면 <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">uv run restaurant-agent calendar export</code>
        </div>
      </PageBody>
    </>
  );
}

function EventRow({ event: e, open, onToggle }: { event: CalendarEvent; open: boolean; onToggle: () => void }) {
  return (
    <>
      <TableRow className="cursor-pointer" onClick={onToggle} data-state={open ? "selected" : undefined}>
        <TableCell>
          <div className="font-medium">{dayLabel(e.start)}</div>
          <div className="text-muted-foreground">{timeLabel(e)}</div>
        </TableCell>
        <TableCell className="max-w-0">
          <div className="flex items-center gap-1.5">
            <span className={e.status === "cancelled" ? "truncate font-medium line-through" : "truncate font-medium"}>{e.title}</span>
            <KindBadge kind={e.kind} />
          </div>
          <div className="truncate text-muted-foreground">
            {e.location || "장소 미정"}
            {e.peak_hours && ` · 피크 ${e.peak_hours}`}
          </div>
        </TableCell>
        <TableCell className="text-right"><Pct value={e.delivery_impact_pct} /></TableCell>
        <TableCell className="text-right"><Pct value={e.dine_in_impact_pct} /></TableCell>
        <TableCell className="text-right"><Pct value={e.demand_impact_pct} /></TableCell>
        <TableCell><StatusBadge status={e.status} /></TableCell>
      </TableRow>
      {open && (
        <TableRow className="hover:bg-transparent">
          <TableCell colSpan={6} className="whitespace-normal bg-muted/40">
            <div className="grid gap-4 py-2 @3xl/main:grid-cols-3">
              <Detail title="근거">{e.reasons}</Detail>
              <Detail title="준비할 것">{e.prep_notes}</Detail>
              <div>
                <h4 className="mb-1.5 text-xs font-medium text-muted-foreground">출처 · 신뢰도 {Math.round(e.confidence * 100)}%</h4>
                <ul className="flex flex-col gap-1">
                  {e.sources.map((s) => (
                    <li key={s}>
                      <a href={s} target="_blank" rel="noreferrer" className="inline-flex max-w-full items-center gap-1 underline underline-offset-4">
                        <span className="truncate">{new URL(s).hostname}</span>
                        <ExternalLink className="size-3 shrink-0" />
                      </a>
                    </li>
                  ))}
                </ul>
                {e.notified_at && <p className="mt-2 text-xs text-muted-foreground">사장님께 알림 보냄</p>}
              </div>
            </div>
          </TableCell>
        </TableRow>
      )}
    </>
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
        <p className="text-muted-foreground">—</p>
      )}
    </div>
  );
}
