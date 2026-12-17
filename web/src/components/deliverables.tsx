"use client";

import { Bell, Check, Copy, Megaphone, ShoppingBasket, UserPlus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Tile } from "@/components/tiles";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { type Deliverable, dateTime } from "@/lib/api";

const KIND: Record<string, { label: string; icon: React.ReactNode }> = {
  alert: { label: "사장님 알림", icon: <Bell /> },
  order: { label: "발주 문자", icon: <ShoppingBasket /> },
  notice: { label: "직원 공지", icon: <Megaphone /> },
  call: { label: "일손 요청", icon: <UserPlus /> },
};

/** 승인 후 만들어진 결과물 카드들. 누르면 복사해서 보낼 본문이 모달로 열린다. */
export function DeliverableGrid({ items, compact }: { items: (Deliverable & { at?: string })[]; compact?: boolean }) {
  if (items.length === 0) return null;
  return (
    <div className={compact ? "grid gap-2 @2xl/main:grid-cols-2" : "grid gap-2 @2xl/main:grid-cols-2 @5xl/main:grid-cols-3"}>
      {items.map((d, i) => (
        <DeliverableTile key={`${d.title}-${i}`} item={d} />
      ))}
    </div>
  );
}

function DeliverableTile({ item: d }: { item: Deliverable & { at?: string } }) {
  const [open, setOpen] = useState(false);
  const kind = KIND[d.kind] ?? { label: "결과물", icon: <Check /> };
  return (
    <>
      <Tile
        icon={kind.icon}
        title={d.title}
        meta={`${d.at ? `${dateTime(d.at)} · ` : ""}받는 곳: ${d.to}`}
        badges={<Badge variant="secondary">{kind.label}</Badge>}
        onClick={() => setOpen(true)}
      />
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              {d.title} <Badge variant="secondary">{kind.label}</Badge>
            </DialogTitle>
            <DialogDescription>
              받는 곳: {d.to}
              {d.kind !== "alert" && " · 아직 자동 발송 연동 전이라, 복사해서 문자·카톡으로 보내면 됩니다."}
            </DialogDescription>
          </DialogHeader>
          <pre className="max-h-72 overflow-auto rounded-md bg-muted p-3 font-sans text-sm whitespace-pre-wrap">{d.text}</pre>
          <div className="flex justify-end">
            <CopyButton text={d.text} />
          </div>
          {d.detail && (
            <details className="text-xs text-muted-foreground">
              <summary className="cursor-pointer">원문 보기 (발주서)</summary>
              <pre className="mt-1 max-h-72 overflow-auto rounded-md bg-muted p-3 font-mono whitespace-pre-wrap">{d.detail}</pre>
            </details>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}

function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button
      size="sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          toast("복사했습니다");
          setTimeout(() => setDone(false), 1500);
        } catch {
          toast.error("복사하지 못했습니다. 본문을 직접 선택해 복사해 주세요.");
        }
      }}
    >
      {done ? <Check /> : <Copy />} 복사
    </Button>
  );
}
