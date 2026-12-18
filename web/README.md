# 사장님 화면 (`web/`)

Next.js + [shadcn/ui](https://ui.shadcn.com) 기본 테마(neutral, 흑백). 데이터는 Python API 가 줍니다.

## 실행

```bash
# 1) API (프로젝트 루트에서)
uv run restaurant-agent serve          # http://127.0.0.1:8000

# 2) 화면 (Node 20+)
cd web
npm install
npm run dev                            # http://localhost:3000
```

`/api/*` 요청은 `next.config.ts` 의 rewrites 로 API 에 넘어갑니다. API 포트가 다르면 `API_URL=http://127.0.0.1:8001 npm run dev`.

## 화면

| 경로 | 내용 |
|------|------|
| `/` 대시보드 | 7일 예상 증감(매출·배달·내방), 다가오는 일정, 승인 대기, 최근 실행, 이벤트 스캔 버튼 |
| `/calendar` | 공용 캘린더 (월 달력). 일정 칩에 마우스를 올리면 요약, 누르면 근거·준비 사항·출처 |
| `/schedule` | 근무표. 직원 × 요일 표, 공지 전 초안, 인원이 모자란 칸, 긴급 결근, 대기 중인 직원 요청 (`GET /api/schedule`, 읽기 전용) |
| `/runs` | 기능별 예제 이벤트 실행, **승인/거절**, 실행 기록 |
| `/alerts` | 승인 후 보낸 알림 |
| `/store` | 매장 위치 바꾸기 (가상 매장 시연) |

## 개발 규칙

- 컴포넌트는 shadcn 으로 추가: `npx shadcn@latest add <이름>` (`src/components/ui/`, 직접 고치지 않기)
- 색은 테마 변수(`bg-primary`, `text-muted-foreground` …)만. 임의 색상 쓰지 않기 → 흑백 유지
- API 타입은 `src/lib/api.ts` 에 모아 두고 `src/restaurant_agent/web/api.py` 와 맞춥니다
- 기능 화면을 추가하면 `src/app/<경로>/page.tsx` 와 `src/components/app-sidebar.tsx` 의 `NAV` 에 한 줄
- 커밋 전: `npm run lint && npx tsc --noEmit`
