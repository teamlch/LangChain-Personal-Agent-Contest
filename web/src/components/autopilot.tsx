"use client";

import { Bot, CalendarClock, FastForward, Inbox, Loader2, Pause, Play, Square } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { OutcomeBadge } from "@/components/common";
import { Tile } from "@/components/tiles";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { type Autopilot, type AutopilotItem, api, dateTime, eventLabel } from "@/lib/api";

/** 자동 실행 패널: 에이전트가 혼자 일하는 모습 (켜짐·다음 할 일·최근 활동·빨리감기 데모). */
export function AutopilotPanel({ data, reload }: { data: Autopilot | null; reload: () => void }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  async function call(path: string, init: RequestInit, message: string) {
    setBusy(true);
    try {
      await api(path, init);
      toast(message);
      reload();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  if (!data) return null;
  const demo = data.mode === "demo";
  const status = !data.enabled ? "꺼짐" : demo ? (data.demo_done ? "데모 끝" : "빨리감기 데모") : "켜짐";

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Bot className="size-4" /> 자동 실행
          <Badge variant={data.enabled ? "default" : "outline"}>{status}</Badge>
          {data.busy && (
            <span className="flex items-center gap-1 text-xs font-normal text-muted-foreground">
              <Loader2 className="size-3 animate-spin" /> 일하는 중
            </span>
          )}
        </CardTitle>
        <CardDescription>
          {demo ? "가상 시각 " : "지금 "}
          <span className="font-medium text-foreground">{dateTime(data.now)}</span>
          {" · "}
          시키지 않아도 정해진 시각과 들어온 일에 맞춰 에이전트가 스스로 일하고, 밖으로 나가는 일만 승인을 받습니다.
        </CardDescription>
        <CardAction className="flex gap-2">
          {demo ? (
            <Button variant="outline" size="sm" disabled={busy} onClick={() => call("/api/autopilot/demo", { method: "DELETE" }, "데모를 끝내고 평소대로 돌아갑니다")}>
              <Square /> 데모 끝내기
            </Button>
          ) : (
            <Button variant="outline" size="sm" disabled={busy} onClick={() => call("/api/autopilot/demo", { method: "POST" }, "282브런치의 이틀(12/16~17)을 빨리감기로 흘려보냅니다")}>
              <FastForward /> 빨리감기 데모
            </Button>
          )}
          <Button
            size="sm"
            variant={data.enabled ? "outline" : "default"}
            disabled={busy}
            onClick={() =>
              call("/api/autopilot", { method: "POST", body: JSON.stringify({ enabled: !data.enabled }) }, data.enabled ? "자동 실행을 껐습니다" : "자동 실행을 켰습니다")
            }
          >
            {data.enabled ? <Pause /> : <Play />}
            {data.enabled ? "끄기" : "켜기"}
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="grid gap-4 @3xl/main:grid-cols-5">
        <div className="flex flex-col gap-2 @3xl/main:col-span-2">
          <div className="text-xs font-medium text-muted-foreground">다음 할 일</div>
          {data.upcoming.length === 0 && <p className="text-sm text-muted-foreground">{demo ? "데모의 일을 모두 처리했습니다." : "예정된 일이 없습니다."}</p>}
          <ol className="flex flex-col divide-y">
            {data.upcoming.map((u) => (
              <li key={`${u.event_id}-${u.at}`} className="flex items-center gap-3 py-1.5 text-sm">
                <span className="w-28 shrink-0 text-muted-foreground tabular-nums">{dateTime(u.at)}</span>
                <SourceIcon item={u} />
                <span className="min-w-0 truncate">{u.title || eventLabel(u.event_type)}</span>
              </li>
            ))}
          </ol>
        </div>
        <div className="flex flex-col gap-2 @3xl/main:col-span-3">
          <div className="text-xs font-medium text-muted-foreground">최근 활동 (누르면 실행·승인 화면)</div>
          {data.activity.length === 0 && <p className="text-sm text-muted-foreground">아직 한 일이 없습니다.</p>}
          <div className="grid gap-2 @5xl/main:grid-cols-2">
            {data.activity.slice(0, 6).map((a, i) => (
              <Tile
                key={`${a.event_id}-${a.at}-${i}`}
                icon={<SourceIcon item={a} />}
                title={a.title || eventLabel(a.event_type)}
                meta={`${dateTime(a.at)} · ${a.label}`}
                badges={<ActivityBadge item={a} />}
                onClick={() => router.push("/runs")}
              />
            ))}
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

function SourceIcon({ item }: { item: AutopilotItem }) {
  return item.source === "schedule" ? (
    <CalendarClock className="size-4 shrink-0 text-muted-foreground" aria-label="정기 일정" />
  ) : (
    <Inbox className="size-4 shrink-0 text-muted-foreground" aria-label="들어온 일" />
  );
}

function ActivityBadge({ item }: { item: AutopilotItem }) {
  if (item.outcome) return <OutcomeBadge outcome={item.outcome} />;
  if (item.status === "running") return <Badge variant="secondary">처리 중</Badge>;
  if (item.status === "waiting_approval") return <Badge>승인 대기</Badge>;
  if (item.status === "error") return <Badge variant="destructive">오류</Badge>;
  return null;
}
