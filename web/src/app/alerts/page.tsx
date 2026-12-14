"use client";

import { ApiErrorAlert } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { type Alert, dateTime, useApi } from "@/lib/api";

export default function AlertsPage() {
  const { data, error } = useApi<{ alerts: Alert[] }>("/api/alerts", 10000);
  const alerts = data?.alerts ?? [];
  return (
    <>
      <PageHeader title="알림" description="사장님이 승인해서 보낸 알림. 지금은 실제 메신저 대신 기록만 남깁니다." />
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
        <div className="flex max-w-3xl flex-col gap-3">
          {alerts.map((a, i) => (
            <Card key={`${a.sent_at}-${i}`}>
              <CardHeader>
                <CardTitle>{a.title ?? "(제목 없음)"}</CardTitle>
                <CardDescription>{a.sent_at ? dateTime(a.sent_at) : ""}</CardDescription>
              </CardHeader>
              <CardContent className="whitespace-pre-wrap text-sm">{a.body}</CardContent>
            </Card>
          ))}
        </div>
      </PageBody>
    </>
  );
}
