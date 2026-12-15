"use client";

import { ApiErrorAlert } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { AlertTile } from "@/components/tiles";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { type Alert, useApi } from "@/lib/api";

export default function AlertsPage() {
  const { data, error } = useApi<{ alerts: Alert[] }>("/api/alerts", 10000);
  const alerts = data?.alerts ?? [];
  return (
    <>
      <PageHeader title="알림" description="사장님이 승인해서 보낸 알림입니다. 카드를 누르면 전문과 관련 일정을 볼 수 있어요." />
      <PageBody>
        <ApiErrorAlert error={error} />
        {data && alerts.length === 0 && (
          <Empty className="border">
            <EmptyHeader>
              <EmptyTitle>보낸 알림이 없습니다</EmptyTitle>
              <EmptyDescription>알릴 만한 일이 없으면 에이전트는 조용히 있습니다.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        )}
        <div className="grid gap-3 @2xl/main:grid-cols-2 @5xl/main:grid-cols-3">
          {alerts.map((a, i) => (
            <AlertTile key={`${a.sent_at}-${i}`} alert={a} />
          ))}
        </div>
      </PageBody>
    </>
  );
}
