"use client";

import { CalendarClock, Check, Loader2, Play, ShoppingBasket, Users, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { AgentText, ApiErrorAlert, OutcomeBadge } from "@/components/common";
import { DeliverableGrid } from "@/components/deliverables";
import { PageBody, PageHeader } from "@/components/page-header";
import { ActionView, Tile } from "@/components/tiles";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  FEATURE_LABEL,
  type LiveRun,
  type RunRecord,
  type Scenario,
  type ToolCall,
  api,
  dateTime,
  eventLabel,
  plain,
  toolLabel,
  useApi,
} from "@/lib/api";

const FEATURE_ORDER = ["event_scout", "shift_scheduler", "sales_ordering"];
const FEATURE_ICON: Record<string, React.ReactNode> = {
  event_scout: <CalendarClock />,
  shift_scheduler: <Users />,
  sales_ordering: <ShoppingBasket />,
};

export default function RunsPage() {
  const live = useApi<{ runs: LiveRun[] }>("/api/live-runs", 2000);
  const history = useApi<{ runs: RunRecord[] }>("/api/runs?limit=30", 5000);
  const scenarios = useApi<{ scenarios: Scenario[] }>("/api/scenarios");
  const active = live.data?.runs.filter((r) => r.status !== "done") ?? [];
  const finished = live.data?.runs.filter((r) => r.status === "done").slice(0, 3) ?? [];
  const made = (history.data?.runs ?? [])
    .flatMap((r) => (r.deliverables ?? []).map((d) => ({ ...d, at: r.recorded_at })))
    .slice(0, 6);
  const groups = FEATURE_ORDER.map((f) => ({
    feature: f,
    items: scenarios.data?.scenarios.filter((s) => s.feature === f) ?? [],
  })).filter((g) => g.items.length > 0);

  return (
    <>
      <PageHeader title="실행·승인" description="에이전트는 정해진 시각과 들어온 일에 맞춰 스스로 일합니다. 밖으로 나가는 일(알림·발주·근무표 공지)은 여기서 승인합니다." />
      <PageBody>
        <ApiErrorAlert error={live.error ?? scenarios.error} />

        {active.length > 0 && (
          <section className="flex flex-col gap-3">
            <h2 className="text-sm font-medium">진행 중</h2>
            {active.map((r) => (
              <LiveRunCard key={r.id} run={r} onChange={live.reload} />
            ))}
          </section>
        )}

        {made.length > 0 && (
          <section className="flex flex-col gap-3">
            <div>
              <h2 className="text-sm font-medium">승인해서 만들어진 것</h2>
              <p className="text-sm text-muted-foreground">눌러서 복사하면 거래처·직원에게 바로 보낼 수 있습니다.</p>
            </div>
            <DeliverableGrid items={made} />
          </section>
        )}

        <section className="flex flex-col gap-4">
          <div>
            <h2 className="text-sm font-medium">데모 상황</h2>
            <p className="text-sm text-muted-foreground">282브런치(구미동, 07:40~14:30, 월요일 휴무)에서 일어날 법한 일입니다. 카드를 눌러 &lsquo;이 일이 일어나게&rsquo; 하면 받은편지함에 들어가고, 에이전트가 알아서 처리합니다.</p>
          </div>
          {groups.map((g) => (
            <div key={g.feature} className="flex flex-col gap-2">
              <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground [&_svg]:size-3.5">
                {FEATURE_ICON[g.feature]}
                {FEATURE_LABEL[g.feature] ?? g.feature}
              </div>
              <div className="grid grid-cols-1 gap-2 @2xl/main:grid-cols-2 @5xl/main:grid-cols-4">
                {g.items.map((s) => (
                  <ScenarioTile key={s.id} scenario={s} onStarted={live.reload} />
                ))}
              </div>
            </div>
          ))}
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
                    <TableHead className="w-56">상황</TableHead>
                    <TableHead>에이전트 답변</TableHead>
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
                    <HistoryRow key={`${r.thread_id}-${r.recorded_at}`} record={r} />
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

function ScenarioTile({ scenario: s, onStarted }: { scenario: Scenario; onStarted: () => void }) {
  const [open, setOpen] = useState(false);
  const [starting, setStarting] = useState(false);
  async function start() {
    setStarting(true);
    try {
      const res = await api<{ enabled: boolean; running: boolean }>("/api/inbox", {
        method: "POST",
        body: JSON.stringify({ ...s.event, title: s.title, label: s.label || "데모" }),
      });
      if (res.enabled && res.running) {
        toast(`'${s.title}' 이(가) 들어왔습니다`, { description: "에이전트가 몇 초 안에 알아서 처리합니다. 위 '진행 중'에서 볼 수 있어요." });
      } else {
        toast.warning(`'${s.title}' 을(를) 받은편지함에 넣었습니다`, { description: "자동 실행이 꺼져 있어 대기 중입니다. 대시보드에서 켜 주세요." });
      }
      setOpen(false);
      onStarted();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setStarting(false);
    }
  }
  return (
    <>
      <Tile
        icon={FEATURE_ICON[s.feature]}
        title={s.title}
        meta={s.situation}
        muted={!s.ready}
        badges={
          <>
            {!s.ready && <Badge variant="outline">준비 중</Badge>}
            {s.tags.map((t) => (
              <Badge key={t} variant="secondary">{t}</Badge>
            ))}
          </>
        }
        onClick={() => setOpen(true)}
      />
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{s.title}</DialogTitle>
            <DialogDescription>{FEATURE_LABEL[s.feature] ?? s.feature}{s.label ? ` · ${s.label}에서 들어오는 일` : ""}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1">
            <div className="text-xs font-medium text-muted-foreground">상황</div>
            <p>{s.situation}</p>
          </div>
          <div className="flex flex-col gap-1">
            <div className="text-xs font-medium text-muted-foreground">에이전트가 할 일</div>
            <p>{s.expect}</p>
          </div>
          {s.tags.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {s.tags.map((t) => (
                <Badge key={t} variant="secondary">{t}</Badge>
              ))}
            </div>
          )}
          <DialogFooter>
            {!s.ready && <span className="mr-auto self-center text-xs text-muted-foreground">{s.note || "이 기능은 아직 만드는 중이라 실행할 수 없습니다."}</span>}
            <Button onClick={start} disabled={!s.ready || starting}>
              {starting ? <Loader2 className="animate-spin" /> : <Play />}
              이 일이 일어나게 하기
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function runTitle(r: { title?: string; event_type: string }) {
  return r.title || eventLabel(r.event_type);
}

function HistoryRow({ record: r }: { record: RunRecord }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <TableRow className="cursor-pointer" onClick={() => setOpen(true)}>
        <TableCell className="text-muted-foreground">{dateTime(r.recorded_at)}</TableCell>
        <TableCell><OutcomeBadge outcome={r.outcome} /></TableCell>
        <TableCell className="font-medium">{runTitle(r)}</TableCell>
        <TableCell className="max-w-0 truncate text-muted-foreground">{plain(r.final_answer)}</TableCell>
        <TableCell className="text-right tabular-nums">{r.approvals.length}</TableCell>
      </TableRow>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              {runTitle(r)} <OutcomeBadge outcome={r.outcome} />
            </DialogTitle>
            <DialogDescription>{dateTime(r.recorded_at)}</DialogDescription>
          </DialogHeader>
          {(r.deliverables?.length ?? 0) > 0 && (
            <div className="flex flex-col gap-1.5">
              <div className="text-xs font-medium text-muted-foreground">승인해서 만들어진 것</div>
              <DeliverableGrid items={r.deliverables ?? []} compact />
            </div>
          )}
          <AgentText text={r.final_answer} />
          {r.approvals.length > 0 && (
            <div className="flex flex-col gap-1">
              <div className="text-xs font-medium text-muted-foreground">사장님 승인</div>
              <div className="flex flex-wrap gap-1.5">
                {r.approvals.map((a, i) => (
                  <Badge key={i} variant={a.decision.type === "approve" ? "default" : "outline"}>
                    {toolLabel(a.action.name)}: {a.decision.type === "approve" ? "승인" : "거절"}
                  </Badge>
                ))}
              </div>
            </div>
          )}
          <ToolCallList calls={r.tool_calls} />
        </DialogContent>
      </Dialog>
    </>
  );
}

const CALL_STATUS: Record<string, { label: string; variant: "secondary" | "outline" | "destructive" }> = {
  rejected: { label: "거절", variant: "outline" },
  error: { label: "오류", variant: "destructive" },
  interrupted: { label: "승인 대기", variant: "outline" },
  running: { label: "중단", variant: "outline" },
};

/** 호출이 무엇에 대한 것인지 한눈에: 입력 중 대표 값 하나 */
const SUMMARY_KEYS = ["query", "title", "category", "keywords", "url", "supplier", "item", "event_id", "draft_id", "order_id", "target_date", "week_start", "start_date", "date_str"];

function callSummary(c: ToolCall): string {
  if (c.name === "task") return FEATURE_LABEL[String(c.args.subagent_type)] ?? String(c.args.subagent_type ?? "");
  for (const k of SUMMARY_KEYS) {
    const v = c.args[k];
    if (v === undefined || v === null || v === "") continue;
    const text = Array.isArray(v) ? v.join(", ") : String(v);
    if (k === "url") {
      try {
        return new URL(text).hostname;
      } catch {
        return text;
      }
    }
    return text;
  }
  return "";
}

function agentLabel(agent?: string) {
  if (!agent || agent === "main") return null;
  if (agent === "followup") return "실행 뒤 승인";
  return FEATURE_LABEL[agent] ?? agent;
}

/** 도구 호출 순서: 누가 무엇을 불렀는지 한 줄씩. */
function ToolCallList({ calls }: { calls: ToolCall[] }) {
  if (calls.length === 0) return <p className="mt-3 text-xs text-muted-foreground">도구 호출 없음</p>;
  return (
    <div className="mt-4 flex flex-col gap-1">
      <div className="text-xs font-medium text-muted-foreground">도구 호출 {calls.length}건</div>
      <ol className="flex flex-col">
        {calls.map((c, i) => {
          const st = c.status ? CALL_STATUS[c.status] : undefined;
          const who = agentLabel(c.agent);
          const summary = callSummary(c);
          return (
            <li key={i} className="flex items-center gap-2 py-1 text-sm">
              <span className="w-5 shrink-0 text-right text-xs tabular-nums text-muted-foreground">{i + 1}</span>
              {who && <span className="shrink-0 text-xs text-muted-foreground">└ {who}</span>}
              <span className="shrink-0 font-medium">{toolLabel(c.name)}</span>
              <span className="shrink-0 font-mono text-xs text-muted-foreground">{c.name}</span>
              {summary && <span className="min-w-0 truncate text-muted-foreground">· {summary}</span>}
              {st && <Badge variant={st.variant} className="shrink-0">{st.label}</Badge>}
            </li>
          );
        })}
      </ol>
    </div>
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
          <span>{run.title || eventLabel(run.event.type)}</span>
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
            <p className="text-sm">에이전트가 아래 일을 하려고 합니다. 승인해야 실제로 실행됩니다.</p>
            {run.pending.map((p, i) => (
              <ActionView key={i} action={p} />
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
          <p className="text-sm">실행 중 문제가 생겼습니다. 잠시 뒤 다시 실행해 보세요.</p>
          <details className="mt-2 text-xs text-muted-foreground">
            <summary className="cursor-pointer">개발자용 오류 내용</summary>
            <pre className="mt-1 overflow-auto rounded-md bg-muted p-3 font-mono whitespace-pre-wrap">{run.error}</pre>
          </details>
        </CardContent>
      )}

      {run.status === "done" && run.record && (
        <CardContent className="flex flex-col gap-3">
          <DeliverableGrid items={run.record.deliverables ?? []} compact />
          <AgentText text={run.record.final_answer} />
          <ToolCallList calls={run.record.tool_calls} />
        </CardContent>
      )}
    </Card>
  );
}
