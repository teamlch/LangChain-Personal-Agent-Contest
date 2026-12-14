"use client";

import { Loader2, MapPin } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ApiErrorAlert } from "@/components/common";
import { PageBody, PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { STORE_UPDATED, type Store, type StoreLocation, api, useApi } from "@/lib/api";

const SOURCE_LABEL: Record<Store["location_source"], string> = {
  env: ".env 의 STORE_REGION",
  local: "이 PC 에서 바꾼 위치",
  profile: "공용 프로필 (기본)",
};

const PRESETS = ["경기 성남시 분당구 구미동", "서울 마포구 상암동", "서울 송파구 잠실동", "서울 구로구 고척동", "경기 고양시 일산서구 대화동", "부산 연제구 거제동"];

export default function StorePage() {
  const { data: store, error, reload } = useApi<Store>("/api/store");
  const [draft, setAddress] = useState<string | null>(null); // null = 저장된 값 그대로
  const address = draft ?? store?.location.address ?? "";
  const [venues, setVenues] = useState("");
  const [saving, setSaving] = useState(false);

  async function reset() {
    setSaving(true);
    try {
      await api("/api/store/location", { method: "DELETE" });
      toast("프로필의 기본 위치로 되돌렸습니다");
      setAddress(null);
      reload();
      window.dispatchEvent(new Event(STORE_UPDATED));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  async function save(next = address) {
    setSaving(true);
    try {
      const res = await api<{ location: StoreLocation }>("/api/store/location", {
        method: "PUT",
        body: JSON.stringify({ address: next, venues: venues.split(",").map((v) => v.trim()).filter(Boolean) }),
      });
      toast("매장 위치를 바꿨습니다", { description: `주변 행사장: ${res.location.nearby_venues.join(", ") || "없음"}` });
      setVenues("");
      setAddress(null);
      reload();
      window.dispatchEvent(new Event(STORE_UPDATED));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <PageHeader title="매장 설정" description="데모 매장은 가상입니다. 위치를 바꾸면 주변 행사장과 이벤트 탐색 범위가 함께 바뀝니다." />
      <PageBody>
        <ApiErrorAlert error={error} />
        {store?.location_source === "env" && (
          <Alert>
            <MapPin />
            <AlertTitle>.env 의 STORE_REGION 이 위치를 덮어쓰고 있습니다</AlertTitle>
            <AlertDescription>여기서 저장해도 STORE_REGION 을 비우기 전까지는 그 값이 쓰입니다.</AlertDescription>
          </Alert>
        )}

        <div className="grid gap-4 @3xl/main:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle>매장 위치</CardTitle>
              <CardDescription>&quot;시 구 동&quot; 형식. 같은 구의 경기장·공연장이 자동으로 주변 행사장이 됩니다.</CardDescription>
            </CardHeader>
            <CardContent className="flex flex-col gap-4">
              <div className="grid gap-2">
                <Label htmlFor="address">주소</Label>
                <Input id="address" value={address} onChange={(e) => setAddress(e.target.value)} placeholder="경기 성남시 분당구 구암동" />
              </div>
              <div className="grid gap-2">
                <Label htmlFor="venues">주변 행사장 직접 추가 (선택, 쉼표로 구분)</Label>
                <Input id="venues" value={venues} onChange={(e) => setVenues(e.target.value)} placeholder="탄천종합운동장, 성남아트센터" />
              </div>
              <div className="flex flex-wrap gap-1.5">
                {PRESETS.map((p) => (
                  <Button key={p} variant="outline" size="xs" onClick={() => setAddress(p)}>
                    {p}
                  </Button>
                ))}
              </div>
            </CardContent>
            <CardFooter className="gap-2">
              <Button onClick={() => save()} disabled={saving || address.trim().length < 2}>
                {saving && <Loader2 className="animate-spin" />} 저장
              </Button>
              {store?.location_source === "local" && (
                <Button variant="outline" onClick={reset} disabled={saving}>
                  기본 위치로
                </Button>
              )}
              <span className="ml-auto text-xs text-muted-foreground">내 PC 에만 저장 (data/private/, git 제외)</span>
            </CardFooter>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>현재 위치</CardTitle>
              <CardDescription>에이전트가 판단에 쓰는 값</CardDescription>
            </CardHeader>
            <CardContent>
              {!store ? (
                <Skeleton className="h-32 w-full" />
              ) : (
                <dl className="grid grid-cols-[6rem_1fr] gap-x-4 gap-y-2 text-sm">
                  <dt className="text-muted-foreground">주소</dt>
                  <dd className="font-medium">{store.location.address}</dd>
                  <dt className="text-muted-foreground">시 / 구 / 동</dt>
                  <dd>
                    {store.location.city} / {store.location.district || "—"} / {store.location.neighborhood || "—"}
                  </dd>
                  <dt className="text-muted-foreground">출처</dt>
                  <dd>{SOURCE_LABEL[store.location_source]}</dd>
                  <dt className="text-muted-foreground">주변 행사장</dt>
                  <dd className="flex flex-wrap gap-1.5">
                    {store.location.nearby_venues.length === 0 && <span className="text-muted-foreground">없음 (현장 효과는 같은 동네 행사만)</span>}
                    {store.location.nearby_venues.map((v) => (
                      <Badge key={v} variant="secondary">{v}</Badge>
                    ))}
                  </dd>
                </dl>
              )}
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardHeader>
            <CardTitle>사장님 프로필</CardTitle>
            <CardDescription>
              프로필 파일(OWNER_PROFILE_PATH)에서 읽습니다. 위치 외 값은 지금은 파일에서 고칩니다.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {store && (
              <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2 text-sm">
                <dt className="text-muted-foreground">사장님</dt>
                <dd>{store.owner_name}</dd>
                <dt className="text-muted-foreground">매장</dt>
                <dd>{store.restaurant_name} ({store.cuisine})</dd>
                <dt className="text-muted-foreground">목표</dt>
                <dd>{store.goal}</dd>
                <dt className="text-muted-foreground">대표 메뉴</dt>
                <dd>{store.signature_menu.join(", ") || "—"}</dd>
                {Object.entries(store.preferences)
                  .filter(([k]) => k !== "nearby_venues")
                  .map(([k, v]) => (
                    <div key={k} className="contents">
                      <dt className="font-mono text-xs text-muted-foreground">{k}</dt>
                      <dd className="font-mono text-xs">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
                    </div>
                  ))}
              </dl>
            )}
          </CardContent>
        </Card>
      </PageBody>
    </>
  );
}
