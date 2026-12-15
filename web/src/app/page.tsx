"use client";

import { ArrowRight, Loader2, Play } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { ApiErrorAlert, ImpactBar, KindBadge, OutcomeBadge, Pct, StatusBadge } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { AlertTile } from "@/components/tiles";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  type Alert,
  type CalendarEvent,
  type DayAdjustment,
  type LiveRun,
  type RunRecord,
  type Store,
  api,
  dayLabel,
  eventLabel,
  plain,
  timeLabel,
  toolLabel,
  useApi,
} from "@/lib/api";

export default function Dashboard() {
  const store = useApi<Store>("/api/store");
  const adj = useApi<{ days: DayAdjustment[] }>("/api/calendar/adjustment?days=7");
  const cal = useApi<{ events: CalendarEvent[] }>("/api/calendar?days=14");
  const live = useApi<{ runs: LiveRun[] }>("/api/live-runs", 3000);
  const runs = useApi<{ runs: RunRecord[] }>("/api/runs?limit=5");
  const alerts = useApi<{ alerts: Alert[] }>("/api/alerts?limit=4", 10000);

  const waiting = live.data?.runs.filter((r) => r.status === "waiting_approval") ?? [];
  const running = live.data?.runs.some((r) => r.status === "running") ?? false;
  const busiest = adj.data?.days.reduce<DayAdjustment | null>(
    (best, d) => (best === null || Math.abs(d.total) > Math.abs(best.total) ? d : best),
    null,
  );
  const upcoming = (cal.data?.events ?? []).filter((e) => e.status !== "cancelled");

  return (
    <>
      <PageHeader
        title="대시보드"
        description={store.data ? `${store.data.owner_name} 사장님, 이번 주 매장에 영향을 줄 일정입니다.` : undefined}
        actions={<ScanButton busy={running} onStarted={live.reload} />}
      />
      <PageBody>
        <ApiErrorAlert error={store.error ?? adj.error} />

        <div className="grid gap-4 @3xl/main:grid-cols-3">
          <Card>
            <CardHeader>
              <CardDescription>이번 주 가장 바쁜 날</CardDescription>
              <CardTitle className="text-2xl">
                {busiest && busiest.total !== 0 ? dayLabel(busiest.date) : "평시"}
              </CardTitle>
            </CardHeader>
            <CardContent className="text-sm text-muted-foreground">
              {busiest && busiest.total !== 0 ? (
                <>
                  매출 <Pct value={busiest.total} className="text-foreground" /> · 배달{" "}
                  <Pct value={busiest.delivery} className="text-foreground" /> · 내방{" "}
                  <Pct value={busiest.dine_in} className="text-foreground" />
                </>
              ) : (
                "7일 안에 특별한 일정이 없습니다."
              )}
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardDescription>승인 대기</CardDescription>
              <CardTitle className="text-2xl">{waiting.length}건</CardTitle>
              <CardAction>
                <Button variant="ghost" size="sm" nativeButton={false} render={<Link href="/runs" />}>
                  보기 <ArrowRight />
                </Button>
              </CardAction>
            </CardHeader>
            <CardContent className="text-sm text-muted-foreground">
              {waiting.length ? waiting[0].pending.map((p) => toolLabel(p.name)).join(", ") : "에이전트가 승인을 기다리는 일이 없습니다."}
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardDescription>매장 위치</CardDescription>
              <CardTitle className="text-2xl">{store.data?.location.neighborhood || store.data?.location.district || "—"}</CardTitle>
              <CardAction>
                <Button variant="ghost" size="sm" nativeButton={false} render={<Link href="/store" />}>
                  변경 <ArrowRight />
                </Button>
              </CardAction>
            </CardHeader>
            <CardContent className="text-sm text-muted-foreground">
              주변 행사장: {store.data?.location.nearby_venues.join(", ") || "없음"}
            </CardContent>
          </Card>
        </div>

        <div className="grid gap-4 @5xl/main:grid-cols-5">
          <Card className="@5xl/main:col-span-2">
            <CardHeader>
              <CardTitle>7일 예상 증감</CardTitle>
              <CardDescription>발주는 매출, 홀 인원은 내방, 주방·배달 인원은 배달 기준</CardDescription>
            </CardHeader>
            <CardContent>
              {adj.loading && !adj.data ? (
                <Skeleton className="h-56 w-full" />
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>날짜</TableHead>
                      <TableHead className="text-right">매출</TableHead>
                      <TableHead className="text-right">배달</TableHead>
                      <TableHead className="text-right">내방</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {adj.data?.days.map((d) => (
                      <TableRow key={d.date}>
                        <TableCell className="w-28">
                          <div className="font-medium">{dayLabel(d.date)}</div>
                          <ImpactBar value={d.total} />
                        </TableCell>
                        <TableCell className="text-right"><Pct value={d.total} /></TableCell>
                        <TableCell className="text-right"><Pct value={d.delivery} /></TableCell>
                        <TableCell className="text-right"><Pct value={d.dine_in} /></TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>

          <Card className="@5xl/main:col-span-3">
            <CardHeader>
              <CardTitle>다가오는 일정</CardTitle>
              <CardDescription>2주 안, 평시보다 영향이 있는 일정만</CardDescription>
              <CardAction>
                <Button variant="ghost" size="sm" nativeButton={false} render={<Link href="/calendar" />}>
                  캘린더 <ArrowRight />
                </Button>
              </CardAction>
            </CardHeader>
            <CardContent className="flex flex-col divide-y">
              {cal.loading && !cal.data && <Skeleton className="h-40 w-full" />}
              {cal.data && upcoming.length === 0 && (
                <p className="py-6 text-center text-sm text-muted-foreground">기록된 일정이 없습니다. 평시처럼 운영하면 됩니다.</p>
              )}
              {upcoming.slice(0, 6).map((e) => (
                <div key={e.id} className="flex items-start gap-4 py-3 first:pt-0 last:pb-0">
                  <div className="w-20 shrink-0 text-sm">
                    <div className="font-medium">{dayLabel(e.start)}</div>
                    <div className="text-muted-foreground">{timeLabel(e)}</div>
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="truncate font-medium">{e.title}</span>
                      <KindBadge kind={e.kind} />
                      {e.status !== "scheduled" && <StatusBadge status={e.status} />}
                    </div>
                    <div className="truncate text-sm text-muted-foreground">{e.location || "장소 미정"}</div>
                  </div>
                  <div className="shrink-0 text-right text-sm">
                    <div>배달 <Pct value={e.delivery_impact_pct} /></div>
                    <div>내방 <Pct value={e.dine_in_impact_pct} /></div>
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>
        </div>

        {(alerts.data?.alerts.length ?? 0) > 0 && (
          <section className="flex flex-col gap-2">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium">최근 알림</h2>
              <Button variant="ghost" size="sm" nativeButton={false} render={<Link href="/alerts" />}>
                전체 <ArrowRight />
              </Button>
            </div>
            <div className="grid gap-2 @3xl/main:grid-cols-2 @6xl/main:grid-cols-4">
              {alerts.data?.alerts.map((a, i) => <AlertTile key={`${a.sent_at}-${i}`} alert={a} />)}
            </div>
          </section>
        )}

        <Card>
          <CardHeader>
            <CardTitle>최근 실행</CardTitle>
            <CardAction>
              <Button variant="ghost" size="sm" nativeButton={false} render={<Link href="/runs" />}>
                전체 <ArrowRight />
              </Button>
            </CardAction>
          </CardHeader>
          <CardContent className="flex flex-col divide-y">
            {runs.data?.runs.length === 0 && <p className="text-sm text-muted-foreground">아직 실행 기록이 없습니다.</p>}
            {runs.data?.runs.map((r) => (
              <div key={r.thread_id} className="flex items-center gap-3 py-2.5 first:pt-0 last:pb-0">
                <OutcomeBadge outcome={r.outcome} />
                <span className="w-40 shrink-0 truncate text-sm font-medium">{r.title || eventLabel(r.event_type)}</span>
                <span className="min-w-0 flex-1 truncate text-sm text-muted-foreground">{plain(r.final_answer)}</span>
              </div>
            ))}
          </CardContent>
        </Card>
      </PageBody>
    </>
  );
}

function ScanButton({ busy, onStarted }: { busy: boolean; onStarted: () => void }) {
  const [starting, setStarting] = useState(false);
  async function start() {
    setStarting(true);
    try {
      await api("/api/live-runs", {
        method: "POST",
        body: JSON.stringify({ type: "event_scout.daily_scan", payload: { trigger: "ui" } }),
      });
      toast("이벤트 스캔을 시작했습니다", { description: "검색에 1~3분 걸립니다. 실행·승인 화면에서 진행을 볼 수 있어요." });
      onStarted();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setStarting(false);
    }
  }
  return (
    <Button onClick={start} disabled={starting || busy}>
      {starting || busy ? <Loader2 className="animate-spin" /> : <Play />}
      {busy ? "실행 중" : "이벤트 스캔"}
    </Button>
  );
}
