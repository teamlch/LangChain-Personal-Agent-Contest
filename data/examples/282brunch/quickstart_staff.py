"""근무표 자동생성 출발점 예제 (pandas만 필요).
실행: python3 quickstart_staff.py 2026-12-19
그 날짜에 '배치 가능한 직원'과 포지션별 최고 숙련도, 시간대별 필요 인원을 한 화면에 보여준다.
여기서부터 배정 로직(최적화·규칙)을 붙이면 된다.
"""

import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent
DAY = pd.Timestamp(sys.argv[1] if len(sys.argv) > 1 else "2026-12-19")
WD = "월화수목금토일"[DAY.weekday()]


def load(n):
    return pd.read_csv(HERE / n, encoding="utf-8-sig")


staff = load("08_staff_master.csv")
avail = load("08_staff_availability.csv")
leave = load("08_leave_requests.csv")
cert = load("08_staff_certifications.csv")
skill = load("08_staff_skills.csv")
req = load("08_staffing_requirement.csv")
ext = load("05_external_daily.csv")

if WD == "월":
    sys.exit(f"{DAY.date()}는 월요일 정기휴무입니다.")

# 1) 배치 가능 여부: 재직 · 가용시간 · 승인된 휴무 · 보건증
staff = staff[staff["재직상태"] == "재직"].copy()
a = avail[
    (avail["요일"] == WD)
    & (pd.to_datetime(avail["적용시작"]) <= DAY)
    & (avail["적용종료"].isna() | (pd.to_datetime(avail["적용종료"]) >= DAY))
]
win = a[a["유형"] == "가능"].groupby("직원ID").agg(시작=("시작", "min"), 종료=("종료", "max"))
off = set(leave[(leave["대상일"] == str(DAY.date())) & (leave["상태"] == "승인")]["직원ID"])
hc = cert[cert["서류"].str.startswith("건강진단")].set_index("직원ID")["만료일"]

rows = []
for _, e in staff.iterrows():
    eid = e["직원ID"]
    why = ""
    if eid in off:
        why = "휴무 승인"
    elif eid not in win.index:
        why = "가용시간 없음"
    elif eid in hc and pd.Timestamp(hc[eid]) < DAY:
        why = "보건증 만료"
    rows.append(
        dict(
            직원ID=eid,
            이름=e["이름"],
            형태=e["고용형태"],
            주포지션=e["주포지션"],
            가능시간=f"{win.loc[eid, '시작']}~{win.loc[eid, '종료']}" if eid in win.index else "",
            배치=("가능" if not why else f"불가({why})"),
            미성년=e["미성년"],
            주당상한=e["주당상한시간"],
        )
    )
cand = pd.DataFrame(rows)
print(f"\n=== {DAY.date()}({WD}) 배치 가능 직원 ===")
print(cand.to_string(index=False))

# 2) 포지션별 최고 숙련도 (배치 가능한 사람 중)
ok = cand[cand["배치"] == "가능"]["직원ID"]
sk = (
    skill[skill["직원ID"].isin(ok)]
    .sort_values(["레벨", "속도지수"], ascending=False)
    .drop_duplicates(["포지션", "직원ID"])
)
best = sk.groupby("포지션").apply(
    lambda g: (
        g.sort_values(["레벨", "속도지수"], ascending=False)
        .head(3)
        .apply(lambda r: f"{r['이름']}(Lv{r['레벨']})", axis=1)
        .str.cat(sep=", ")
    ),
    include_groups=False,
)
print("\n=== 포지션별 상위 숙련자 ===")
print(best.to_string())

# 3) 시간대별 필요 인원
hol = ext.set_index("날짜")["공휴일"].get(str(DAY.date()))
dtype = "일·공휴일" if (WD == "일" or isinstance(hol, str)) else ("토" if WD == "토" else "평일")
cols = [c for c in req.columns if c.startswith("필요_")]
print(f"\n=== 필요 인원 ({dtype}) ===")
print(req[req["일유형"] == dtype][["슬롯"] + cols].to_string(index=False))
