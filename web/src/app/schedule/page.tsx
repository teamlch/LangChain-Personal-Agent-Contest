"use client";

import { useState } from "react";

import { ApiErrorAlert } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { type ScheduleView, useApi } from "@/lib/api";

const URGENT_STATUS: Record<string, string> = {
  covered: "대타 구함",
  partially_covered: "일부만 채움",
  no_cover: "대타 없음",
  published: "바뀐 근무 공지함",
  cancelled: "결근 취소",
};

function weekLabel(weekStart: string) {
  const [, m, d] = weekStart.split("-").map(Number);
  return `${m}/${d} 주`;
}

export default function SchedulePage() {
  const [week, setWeek] = useState<string | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const params = new URLSearchParams();
  if (week) params.set("week", week);
  if (draft) params.set("draft", draft);
  const query = params.toString();
  const { data, error, loading } = useApi<ScheduleView>(`/api/schedule${query ? `?${query}` : ""}`, 15000);

  const weeks = data?.weeks ?? [];
  const days = data?.days ?? [];
  const staff = data?.staff ?? [];
  const drafts = (data?.drafts ?? []).filter((d) => !d.published && !d.superseded);
  const shown = data?.source === "draft" ? data.draft_id : null;

  return (
    <>
      <PageHeader
        title="근무표"
        description="비서가 짜고 사장님이 승인해 공지한 근무표입니다. 공지 전 초안·인원 부족·긴급 결근도 여기서 봅니다."
        actions={
          weeks.length > 1 && data?.week_start ? (
            <Tabs
              value={data.week_start}
              onValueChange={(v) => {
                setWeek(String(v));
                setDraft(null);
              }}
            >
              <TabsList>
                {weeks.map((w) => (
                  <TabsTrigger key={w.week_start} value={w.week_start}>
                    {weekLabel(w.week_start)}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          ) : undefined
        }
      />
      <PageBody>
        <ApiErrorAlert error={error} />
        {!data && loading && <Skeleton className="h-64 w-full" />}
        {data && data.source === "none" && (
          <Empty className="border">
            <EmptyHeader>
              <EmptyTitle>이 주 근무표가 아직 없습니다</EmptyTitle>
              <EmptyDescription>목요일 10:00에 비서가 다음 주 근무표 초안을 짜서 승인을 요청합니다.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        )}

        {data && data.source !== "none" && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              {data.source === "draft" ? (
                <Badge variant="secondary">공지 전 초안 {data.draft_id}</Badge>
              ) : (
                <Badge>공지됨{data.published_at ? ` · ${data.published_at.slice(5, 16).replace("T", " ")}` : ""}</Badge>
              )}
              {shown && data.has_published && (
                <button
                  type="button"
                  onClick={() => setDraft(null)}
                  className="rounded-md border px-2 py-0.5 text-xs hover:bg-muted"
                >
                  공지된 근무표 보기
                </button>
              )}
              {drafts
                .filter((d) => d.draft_id !== shown)
                .map((d) => (
                  <button
                    key={d.draft_id}
                    type="button"
                    onClick={() => setDraft(d.draft_id)}
                    className="rounded-md border px-2 py-0.5 text-xs hover:bg-muted"
                  >
                    {d.kind} {d.draft_id} 보기
                  </button>
                ))}
            </div>

            <Card>
              <CardContent className="overflow-x-auto p-0">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="min-w-28">직원</TableHead>
                      {days.map((d) => (
                        <TableHead key={d.date} className="min-w-24 text-center">
                          {Number(d.date.slice(5, 7))}/{Number(d.date.slice(8))} ({d.weekday})
                        </TableHead>
                      ))}
                      <TableHead className="text-right">주 시간</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {staff.map((s) => (
                      <TableRow key={s.staff_id}>
                        <TableCell>
                          <div className="font-medium">{s.name}</div>
                          <div className="flex flex-wrap gap-1 text-xs text-muted-foreground">
                            <span>{s.role}</span>
                            {s.senior && <span>· 숙련</span>}
                            {s.day_worker && <span>· 일용직</span>}
                          </div>
                        </TableCell>
                        {days.map((d) => {
                          const cell = s.cells[d.date];
                          return (
                            <TableCell
                              key={d.date}
                              className={`text-center text-xs ${d.open ? "" : "bg-muted/60 text-muted-foreground"}`}
                            >
                              {!d.open
                                ? "휴무일"
                                : cell
                                  ? cell.map((t) => (
                                      <div key={t} className="tabular-nums">
                                        {t}
                                        {s.cross_role_dates.includes(d.date) && " 겸직"}
                                      </div>
                                    ))
                                  : ""}
                            </TableCell>
                          );
                        })}
                        <TableCell
                          className={`text-right tabular-nums ${
                            s.max_hours != null && s.hours > s.max_hours ? "text-destructive" : ""
                          }`}
                        >
                          {s.hours}h
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>

            <div className="grid gap-3 @3xl/main:grid-cols-3">
              <Card>
                <CardHeader>
                  <CardTitle>인원이 모자란 칸</CardTitle>
                  <CardDescription>수요 예측으로 정한 필요 인원보다 적게 잡힌 칸</CardDescription>
                </CardHeader>
                <CardContent className="grid gap-1 text-sm">
                  {(data.shortages ?? []).length === 0 && <p className="text-muted-foreground">없음</p>}
                  {(data.shortages ?? []).map((g) => (
                    <div key={`${g.date}-${g.shift}-${g.role}`} className="flex justify-between gap-2">
                      <span>
                        {g.date.slice(5)}({g.weekday}) {g.shift} {g.role}
                      </span>
                      <span className="tabular-nums text-destructive">
                        {g.have}/{g.need}명
                      </span>
                    </div>
                  ))}
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle>긴급 결근</CardTitle>
                  <CardDescription>공지 뒤 들어온 결근과 처리 결과</CardDescription>
                </CardHeader>
                <CardContent className="grid gap-1 text-sm">
                  {(data.urgent_absences ?? []).length === 0 && <p className="text-muted-foreground">없음</p>}
                  {(data.urgent_absences ?? []).map((u) => (
                    <div key={`${u.staff_id}-${u.date}`} className="flex justify-between gap-2">
                      <span>
                        {u.date.slice(5)} {u.name}
                      </span>
                      <span className="text-muted-foreground">
                        {URGENT_STATUS[u.status] ?? u.status}
                        {u.gaps > 0 && u.status !== "cancelled" ? ` · 빈 칸 ${u.gaps}` : ""}
                      </span>
                    </div>
                  ))}
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle>대기 중인 직원 요청</CardTitle>
                  <CardDescription>다음 초안을 짤 때 비서가 반영 여부를 판단합니다</CardDescription>
                </CardHeader>
                <CardContent className="grid gap-1 text-sm">
                  {(data.pending_requests ?? []).length === 0 && <p className="text-muted-foreground">없음</p>}
                  {(data.pending_requests ?? []).map((r) => (
                    <div key={r.request_id} className="flex justify-between gap-2">
                      <span>
                        {r.name} {r.type}
                        {r.date ? ` ${r.date.slice(5)}` : ""}
                      </span>
                      <span className="truncate text-muted-foreground">{r.reason}</span>
                    </div>
                  ))}
                </CardContent>
              </Card>
            </div>
          </>
        )}
      </PageBody>
    </>
  );
}
