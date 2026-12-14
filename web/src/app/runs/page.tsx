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
  type ToolCall,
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
            <ToolCallList calls={r.tool_calls} />
            <p className="mt-3 font-mono text-xs text-muted-foreground">thread {r.thread_id}</p>
          </TableCell>
        </TableRow>
      )}
    </>
  );
}

const CALL_STATUS: Record<string, { label: string; variant: "secondary" | "outline" | "destructive" }> = {
  rejected: { label: "거절", variant: "outline" },
  error: { label: "오류", variant: "destructive" },
  interrupted: { label: "승인 대기", variant: "outline" },
  running: { label: "중단", variant: "outline" },
};

/** 도구 호출명 → 사장님이 읽을 짧은 이름 */
const TOOL_LABEL: Record<string, string> = {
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
  // 근무표
  load_staff_roster: "직원 명단 조회",
  load_staff_requests: "근무 요청 조회",
  load_manager_constraints: "근무 조건 조회",
  load_current_schedule: "현재 근무표 조회",
  estimate_staffing_needs: "필요 인원 계산",
  generate_shift_draft: "근무표 초안 작성",
  validate_schedule: "근무표 점검",
  publish_schedule: "근무표 공지",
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
              <span className="shrink-0 font-medium">{TOOL_LABEL[c.name] ?? c.name}</span>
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
        <CardContent>
          <AgentText text={run.record.final_answer} />
          <ToolCallList calls={run.record.tool_calls} />
        </CardContent>
      )}
    </Card>
  );
}
