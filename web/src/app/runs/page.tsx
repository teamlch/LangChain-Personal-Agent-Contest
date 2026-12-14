"use client";

import { Check, Loader2, Play, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { AgentText, ApiErrorAlert, OutcomeBadge } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  type AgentEvent,
  type Feature,
  FEATURE_LABEL,
  type LiveRun,
  type RunRecord,
  api,
  dateTime,
  plain,
  useApi,
} from "@/lib/api";

export default function RunsPage() {
  const live = useApi<{ runs: LiveRun[] }>("/api/live-runs", 2000);
  const history = useApi<{ runs: RunRecord[] }>("/api/runs?limit=30", 5000);
  const features = useApi<{ features: Feature[] }>("/api/features");
  const active = live.data?.runs.filter((r) => r.status !== "done") ?? [];
  const finished = live.data?.runs.filter((r) => r.status === "done").slice(0, 3) ?? [];

  return (
    <>
      <PageHeader title="실행·승인" description="에이전트를 실행하고, 밖으로 나가는 행동(발주 전송, 알림)은 여기서 승인합니다." />
      <PageBody>
        <ApiErrorAlert error={live.error ?? features.error} />

        {active.length > 0 && (
          <section className="flex flex-col gap-3">
            <h2 className="text-sm font-medium">진행 중</h2>
            {active.map((r) => (
              <LiveRunCard key={r.id} run={r} onChange={live.reload} />
            ))}
          </section>
        )}

        <section className="flex flex-col gap-3">
          <h2 className="text-sm font-medium">예제 이벤트로 실행</h2>
          <div className="grid gap-4 @3xl/main:grid-cols-3">
            {features.data?.features.map((f) => (
              <FeatureCard key={f.name} feature={f} onStarted={live.reload} />
            ))}
          </div>
        </section>

        {finished.length > 0 && (
          <section className="flex flex-col gap-3">
            <h2 className="text-sm font-medium">방금 끝난 실행</h2>
            {finished.map((r) => (
              <LiveRunCard key={r.id} run={r} onChange={live.reload} />
            ))}
          </section>
        )}

        <section className="flex flex-col gap-3">
          <h2 className="text-sm font-medium">실행 기록</h2>
          <Card>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-36">시각</TableHead>
                    <TableHead className="w-24">결과</TableHead>
                    <TableHead className="w-56">이벤트</TableHead>
                    <TableHead>최종 답변</TableHead>
                    <TableHead className="w-20 text-right">승인</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {history.data?.runs.length === 0 && (
                    <TableRow>
                      <TableCell colSpan={5} className="py-6 text-center text-muted-foreground">
                        아직 실행 기록이 없습니다.
                      </TableCell>
                    </TableRow>
                  )}
                  {history.data?.runs.map((r) => (
                    <HistoryRow key={r.thread_id} record={r} />
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </section>
      </PageBody>
    </>
  );
}

function HistoryRow({ record: r }: { record: RunRecord }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <TableRow className="cursor-pointer" onClick={() => setOpen(!open)} data-state={open ? "selected" : undefined}>
        <TableCell className="text-muted-foreground">{dateTime(r.recorded_at)}</TableCell>
        <TableCell><OutcomeBadge outcome={r.outcome} /></TableCell>
        <TableCell className="font-mono text-xs">{r.event_type}</TableCell>
        <TableCell className="max-w-0 truncate text-muted-foreground">{plain(r.final_answer)}</TableCell>
        <TableCell className="text-right tabular-nums">{r.approvals.length}</TableCell>
      </TableRow>
      {open && (
        <TableRow className="hover:bg-transparent">
          <TableCell colSpan={5} className="whitespace-normal bg-muted/40 py-4">
            <AgentText text={r.final_answer} />
            {r.approvals.length > 0 && (
              <div className="mt-3 flex flex-wrap gap-1.5">
                {r.approvals.map((a, i) => (
                  <Badge key={i} variant={a.decision.type === "approve" ? "default" : "outline"} className="font-mono">
                    {a.action.name}: {a.decision.type === "approve" ? "승인" : "거절"}
                  </Badge>
                ))}
              </div>
            )}
            <p className="mt-3 font-mono text-xs text-muted-foreground">
              thread {r.thread_id} · 도구 호출 {r.tool_calls.map((c) => c.name).join(", ") || "없음"}
            </p>
          </TableCell>
        </TableRow>
      )}
    </>
  );
}

function FeatureCard({ feature, onStarted }: { feature: Feature; onStarted: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  async function start(e: AgentEvent) {
    setBusy(e.id);
    try {
      await api("/api/live-runs", { method: "POST", body: JSON.stringify({ type: e.type, payload: e.payload }) });
      toast(`${FEATURE_LABEL[feature.name] ?? feature.name} 실행을 시작했습니다`);
      onStarted();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  }
  const examples = feature.example_events.filter((e, i, all) => all.findIndex((x) => x.type === e.type) === i);
  return (
    <Card>
      <CardHeader>
        <CardTitle>{FEATURE_LABEL[feature.name] ?? feature.name}</CardTitle>
        <CardDescription className="line-clamp-3">{feature.description}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-wrap gap-1.5">
        {feature.approval_required.map((t) => (
          <Badge key={t} variant="outline" className="font-mono">승인: {t}</Badge>
        ))}
      </CardContent>
      <CardFooter className="mt-auto flex flex-wrap gap-2">
        {examples.length === 0 && <span className="text-sm text-muted-foreground">예제 이벤트 없음</span>}
        {examples.map((e) => (
          <Button key={e.id} variant="outline" size="sm" disabled={busy !== null} onClick={() => start(e)}>
            {busy === e.id ? <Loader2 className="animate-spin" /> : <Play />}
            {e.type.split(".")[1]}
          </Button>
        ))}
      </CardFooter>
    </Card>
  );
}

function LiveRunCard({ run, onChange }: { run: LiveRun; onChange: () => void }) {
  const [sending, setSending] = useState(false);
  async function decide(approve: boolean) {
    setSending(true);
    try {
      await api(`/api/live-runs/${run.id}/decision`, {
        method: "POST",
        body: JSON.stringify({ approve: run.pending.map(() => approve) }),
      });
      toast(approve ? "승인했습니다" : "거절했습니다");
      onChange();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  }

  return (
    <Card className={run.status === "waiting_approval" ? "ring-2 ring-primary" : undefined}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          {run.status === "running" && <Loader2 className="size-4 animate-spin" />}
          <span className="font-mono text-sm">{run.event.type}</span>
        </CardTitle>
        <CardDescription>{dateTime(run.started_at)} 시작</CardDescription>
        <CardAction>
          {run.status === "running" && <Badge variant="secondary">실행 중</Badge>}
          {run.status === "waiting_approval" && <Badge>승인 대기</Badge>}
          {run.status === "error" && <Badge variant="destructive">오류</Badge>}
          {run.status === "done" && run.record && <OutcomeBadge outcome={run.record.outcome} />}
        </CardAction>
      </CardHeader>

      {run.status === "waiting_approval" && (
        <>
          <CardContent className="flex flex-col gap-3">
            {run.pending.map((p, i) => (
              <div key={i} className="rounded-lg border p-3">
                <div className="mb-2 text-sm font-medium">
                  에이전트가 <span className="font-mono">{p.name}</span> 을(를) 실행하려고 합니다
                </div>
                <pre className="max-h-64 overflow-auto rounded-md bg-muted p-3 font-mono text-xs whitespace-pre-wrap">
                  {JSON.stringify(p.args, null, 2)}
                </pre>
              </div>
            ))}
          </CardContent>
          <CardFooter className="gap-2">
            <Button onClick={() => decide(true)} disabled={sending}>
              <Check /> 승인
            </Button>
            <Button variant="outline" onClick={() => decide(false)} disabled={sending}>
              <X /> 거절
            </Button>
          </CardFooter>
        </>
      )}

      {run.status === "error" && (
        <CardContent>
          <pre className="overflow-auto rounded-md bg-muted p-3 font-mono text-xs whitespace-pre-wrap">{run.error}</pre>
        </CardContent>
      )}

      {run.status === "done" && run.record && (
        <CardContent><AgentText text={run.record.final_answer} /></CardContent>
      )}
    </Card>
  );
}
