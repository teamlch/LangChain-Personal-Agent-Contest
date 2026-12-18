"use client";

import { CalendarDays, Bell, LayoutDashboard, ListChecks, PlayCircle, Store, Users } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";
import { useEffect } from "react";

import { type LiveRun, STORE_UPDATED, type Store as StoreT, useApi } from "@/lib/api";

const NAV = [
  { href: "/", label: "오늘", icon: LayoutDashboard },
  { href: "/calendar", label: "캘린더", icon: CalendarDays },
  { href: "/schedule", label: "근무표", icon: Users },
  { href: "/runs", label: "실행·승인", icon: PlayCircle, badge: "approvals" as const },
  { href: "/trail", label: "판단 기록", icon: ListChecks },
  { href: "/alerts", label: "알림", icon: Bell },
  { href: "/store", label: "매장 설정", icon: Store },
];

export function AppSidebar() {
  const pathname = usePathname();
  const { data: store, reload } = useApi<StoreT>("/api/store");
  useEffect(() => {
    window.addEventListener(STORE_UPDATED, reload);
    return () => window.removeEventListener(STORE_UPDATED, reload);
  }, [reload]);
  const { data: live } = useApi<{ runs: LiveRun[] }>("/api/live-runs", 3000);
  const waiting = live?.runs.filter((r) => r.status === "waiting_approval").length ?? 0;

  return (
    <Sidebar>
      <SidebarHeader>
        <div className="flex items-center gap-2 px-2 py-1.5">
          <div className="flex size-8 items-center justify-center rounded-md bg-primary text-sm font-semibold text-primary-foreground">
            사
          </div>
          <div className="grid leading-tight">
            <span className="truncate text-sm font-semibold">{store?.restaurant_name ?? "사장님 에이전트"}</span>
            <span className="truncate text-xs text-muted-foreground">
              {store ? `${store.cuisine} · ${store.location.address}` : "불러오는 중"}
            </span>
          </div>
        </div>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>메뉴</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {NAV.map((item) => (
                <SidebarMenuItem key={item.href}>
                  <SidebarMenuButton
                    isActive={item.href === "/" ? pathname === "/" : pathname.startsWith(item.href)}
                    render={<Link href={item.href} />}
                  >
                    <item.icon />
                    <span>{item.label}</span>
                  </SidebarMenuButton>
                  {item.badge === "approvals" && waiting > 0 && <SidebarMenuBadge>{waiting}</SidebarMenuBadge>}
                </SidebarMenuItem>
              ))}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter>
        <p className="px-2 text-xs text-muted-foreground">2026 LangChain Personal Agent</p>
      </SidebarFooter>
    </Sidebar>
  );
}
