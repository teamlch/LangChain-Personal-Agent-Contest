"use client";

import { CalendarClock, Check, Copy, Loader2, Megaphone, MessageCircle, ShoppingBasket, Users, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { DeliverableGrid } from "@/components/deliverables";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { type Briefing, FEATURE_LABEL, api } from "@/lib/api";

const FEATURE_ICON: Record<string, React.ReactNode> = {
  event_scout: <CalendarClock />,
  shift_scheduler: <Users />,
  sales_ordering: <ShoppingBasket />,
  store_twin: <Users />,
};

/**
 * 사장님 아침 브리핑: 화면을 돌아다니지 않아도 '오늘 할 일'을 한 장으로.
 * 결정할 일은 한 문장 + 그 자리에서 승인/거절, 보낼 문자는 바로 복사, 전체는 카톡 한 통으로 복사.
 */
export function BriefingCard({ data, reload }: { data: Briefing | null; reload: () => void }) {
  const [showKakao, setShowKakao] = useState(false);
  if (!data) return <Skeleton className="h-48 w-full" />;
  const calm = data.asks.length === 0 && data.ready.length === 0 && data.heads_up.length === 0;

  return (
    <Card>
      <CardHeader>
        <CardDescription>오늘의 브리핑</CardDescription>
        <CardTitle className="text-xl leading-snug">{data.greeting}</CardTitle>
        <p className="text-base font-medium">{data.headline}</p>
        <div className="mt-1 flex flex-wrap gap-1.5">
          <Button variant="outline" size="sm" onClick={() => setShowKakao((v) => !v)}>
            <MessageCircle /> {showKakao ? "카톡 미리보기 닫기" : "카톡으로 받으면"}
          </Button>
          <CopyAll text={data.text} />
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-5">
        {showKakao && <KakaoPreview text={data.text} store={data.store_name} />}

        {data.asks.length > 0 && (
          <section className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">결정하실 일</h3>
            {data.asks.map((a) => (
              <AskRow key={a.run_id} ask={a} onDone={reload} />
            ))}
          </section>
        )}

        {data.ready.length > 0 && (
          <section className="flex flex-col gap-2">
            <div>
              <h3 className="text-sm font-medium">보낼 문자</h3>
              <p className="text-xs text-muted-foreground">승인해서 만들어진 문장이에요. 눌러서 복사해 거래처·직원에게 보내세요.</p>
            </div>
            <DeliverableGrid items={data.ready} compact />
          </section>
        )}

        {data.heads_up.length > 0 && (
          <section className="flex flex-col gap-1.5">
            <h3 className="text-sm font-medium">미리 알아 둘 일</h3>
            <ul className="flex flex-col gap-1 text-sm">
              {data.heads_up.map((h) => (
                <li key={`${h.date}-${h.title}`} className="flex gap-2">
                  <CalendarClock className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                  {h.sentence}
                </li>
              ))}
            </ul>
          </section>
        )}

        {calm && <p className="text-sm text-muted-foreground">새로 생기는 일은 에이전트가 먼저 알아채서 여기에 올려 둘게요.</p>}
      </CardContent>
    </Card>
  );
}

function AskRow({ ask, onDone }: { ask: Briefing["asks"][number]; onDone: () => void }) {
  const [sending, setSending] = useState<"approve" | "reject" | null>(null);
  const [done, setDone] = useState<string | null>(null);

  async function decide(approve: boolean) {
    setSending(approve ? "approve" : "reject");
    try {
      await api(`/api/live-runs/${ask.run_id}/decision`, {
        method: "POST",
        body: JSON.stringify({ approve: ask.lines.map(() => approve) }),
      });
      setDone(approve ? "승인했어요. 처리되면 '보낼 문자'에 올라와요." : "거절했어요. 다시 묻지 않을게요.");
      toast(approve ? "승인했습니다" : "거절했습니다");
      onDone();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(null);
    }
  }

  return (
    <div className="flex flex-col gap-3 rounded-xl p-3 ring-1 ring-foreground/10 @2xl/main:flex-row @2xl/main:items-center">
      <span className="hidden shrink-0 text-muted-foreground @2xl/main:block [&_svg]:size-5">
        {FEATURE_ICON[ask.feature] ?? <Megaphone />}
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        {ask.lines.map((l, i) => (
          <div key={i} className="flex flex-col gap-0.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-medium leading-snug">{l.sentence}</span>
              {l.cost && <Badge variant="outline">쓰는 돈 {l.cost}</Badge>}
              {l.protect && <Badge variant="outline">아끼는 돈 {l.protect}</Badge>}
            </div>
            {l.detail && <span className="text-sm text-muted-foreground">{l.detail}</span>}
          </div>
        ))}
        <span className="text-xs text-muted-foreground">
          {FEATURE_LABEL[ask.feature] ?? "비서"}
          {ask.title ? ` · ${ask.title}` : ""} ·{" "}
          <Link href="/runs" className="underline underline-offset-2">
            자세히
          </Link>
        </span>
      </div>
      {done ? (
        <span className="shrink-0 text-sm text-muted-foreground">{done}</span>
      ) : (
        <div className="flex shrink-0 gap-1.5">
          <Button size="lg" disabled={sending !== null} onClick={() => decide(true)}>
            {sending === "approve" ? <Loader2 className="animate-spin" /> : <Check />} 승인
          </Button>
          <Button size="lg" variant="outline" disabled={sending !== null} onClick={() => decide(false)}>
            {sending === "reject" ? <Loader2 className="animate-spin" /> : <X />} 거절
          </Button>
        </div>
      )}
    </div>
  );
}

/** 카톡 대화방처럼: 사장님이 이 브리핑을 카톡으로 받으면 이렇게 보인다. */
function KakaoPreview({ text, store }: { text: string; store: string }) {
  return (
    <div className="mx-auto w-full max-w-sm rounded-2xl bg-[#b2c7da] p-3 dark:bg-slate-700">
      <div className="mb-2 text-center text-xs text-slate-700 dark:text-slate-200">{store || "사장님"} 비서</div>
      <div className="flex gap-2">
        <div className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-white text-sm font-semibold text-slate-800">
          비서
        </div>
        <div className="flex min-w-0 flex-col gap-1">
          <span className="text-xs text-slate-700 dark:text-slate-200">사장님 비서</span>
          <pre className="rounded-lg rounded-tl-none bg-white p-2.5 font-sans text-[13px] leading-relaxed whitespace-pre-wrap text-slate-900">
            {text}
          </pre>
        </div>
      </div>
    </div>
  );
}

function CopyAll({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button
      size="sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          toast("브리핑 전체를 복사했습니다. 카톡에 붙여 넣으세요.");
          setTimeout(() => setDone(false), 1500);
        } catch {
          toast.error("복사하지 못했습니다. '카톡으로 받으면'을 눌러 본문을 직접 복사해 주세요.");
        }
      }}
    >
      {done ? <Check /> : <Copy />} 전체 복사
    </Button>
  );
}
