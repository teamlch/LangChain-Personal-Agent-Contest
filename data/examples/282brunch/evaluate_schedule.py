"""근무표 평가기: 에이전트가 만든 주간 근무표를 같은 기준으로 채점한다 (pandas만 필요).
실행: python3 evaluate_schedule.py weekly_inputs/2026-12-07 weekly_inputs/2026-12-07/owner_schedule_actual.csv
근무표 CSV 형식은 09_schedule_output_format.csv 참고 (사장 E00 행도 포함).
"""

import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).parent
WEEK = Path(sys.argv[1])
SCHED = Path(sys.argv[2])


def L(p):
    return pd.read_csv(p, encoding="utf-8-sig")


staff = L(HERE / "08_staff_master.csv").set_index("직원ID")
skill = L(HERE / "08_staff_skills.csv")
pref = L(HERE / "08_staff_preferences.csv").set_index("직원ID")
pair = L(HERE / "08_staff_pairing.csv")
cert = L(HERE / "08_staff_certifications.csv")
train = L(HERE / "09_training_plan.csv")
week = L(HERE / "09_week_index.csv").set_index("주시작").loc[WEEK.name]
av = L(WEEK / "availability.csv")
need = L(WEEK / "demand_forecast.csv")
carry = L(WEEK / "carryover.csv").set_index("직원ID")
s = L(SCHED).rename(columns={"계획출근": "출근", "계획퇴근": "퇴근"})
if "상태" in s:
    s = s[~s["상태"].isin(["결근", "휴무"])]
s["휴게시작"] = s["휴게시작"].fillna("")


def m(x):
    return int(x[:2]) * 60 + int(x[3:5])


s["st"], s["en"] = s["출근"].map(m), s["퇴근"].map(m)
s["h"] = (s["en"] - s["st"] - s["휴게분"]) / 60
V = []


def bad(rule, who, day, detail):
    V.append((rule, who, day, detail))


# ---------- 필수 규칙
avi = av.set_index(["직원ID", "날짜"])
hc = cert[cert["서류"].str.startswith("건강진단")].set_index("직원ID")["만료일"]
lv = skill.groupby(["직원ID", "포지션"])["레벨"].max()
for r in s.itertuples():
    if r.직원ID == "E00":
        continue
    e = staff.loc[r.직원ID]
    if (r.직원ID, r.날짜) not in avi.index or not avi.loc[(r.직원ID, r.날짜), "가능"]:
        bad("가용시간/휴무", r.직원ID, r.날짜, "가능하지 않은 날")
    else:
        a = avi.loc[(r.직원ID, r.날짜)]
        if r.출근 < a["가능시작"] or r.퇴근 > a["가능종료"]:
            bad(
                "가용시간/휴무",
                r.직원ID,
                r.날짜,
                f"{r.출근}~{r.퇴근} / 가능 {a['가능시작']}~{a['가능종료']}",
            )
    if r.직원ID in hc and r.날짜 > hc[r.직원ID]:
        bad("보건증 만료", r.직원ID, r.날짜, hc[r.직원ID])
    need_b = 60 if r.h >= 8 else (30 if r.h >= 4 else 0)
    if r.휴게분 < need_b:
        bad("휴게시간", r.직원ID, r.날짜, f"{r.h:g}h 근무, 휴게 {r.휴게분}분")
    if r.h > 8:
        bad("1일 8시간", r.직원ID, r.날짜, f"{r.h:g}h")
    if e["미성년"] and (r.h > 7 or r.주포지션 == "주방핫"):
        bad("미성년", r.직원ID, r.날짜, f"{r.h:g}h, {r.주포지션}")
    if lv.get((r.직원ID, r.주포지션), 0) == 0:
        bad("숙련 0 배치", r.직원ID, r.날짜, r.주포지션)
for eid, g in s[s["직원ID"] != "E00"].groupby("직원ID"):
    H = g["h"].sum()
    cap = staff.loc[eid, "주당상한시간"]
    if H > cap:
        bad("주당 상한", eid, "", f"{H:g}h > {cap:g}h")
    if (
        (staff.loc[eid, "계약주당시간"] or 0) < 15
        and staff.loc[eid, "고용형태"] != "일용직"
        and H >= 15
    ):
        bad("초단시간 15h", eid, "", f"{H:g}h")
for d, g in s.groupby("날짜"):
    first, last = g["st"].min(), g["en"].max()
    if (
        not g[(g["st"] <= 420)]["직원ID"]
        .map(lambda x: x == "E00" or staff.loc[x, "오픈가능"])
        .any()
    ):
        bad("오픈 담당", "", d, "07:00 오픈 가능자 없음")
    if (
        not g[(g["en"] >= 900)]["직원ID"]
        .map(lambda x: x == "E00" or staff.loc[x, "마감가능"])
        .any()
    ):
        bad("마감 담당", "", d, "15:00 마감 가능자 없음")

# ---------- 커버리지 (30분 슬롯 × 포지션)
POS = ["주방핫", "주방콜드", "카운터", "배달포장", "프렙", "마감"]
short = 0
peak_ok = []
rows = []
for r in need.itertuples():
    t = m(r.슬롯)
    g = s[s["날짜"] == r.날짜]
    on = g[
        (g["st"] <= t)
        & (g["en"] > t)
        & ~(
            (g["휴게시작"] != "")
            & (g["휴게시작"].map(lambda x: m(x) if x else -1) <= t)
            & (g["휴게시작"].map(lambda x: m(x) if x else -1) + g["휴게분"] > t)
        )
    ]
    for p in POS:
        have = (on["주포지션"] == p).sum() + (
            0.5 * (on.get("보조포지션", pd.Series(dtype=str)) == p).sum()
            if "보조포지션" in on
            else 0
        )
        gap = max(0, getattr(r, f"필요_{p}") - have)
        short += gap
    if "10:00" <= r.슬롯 <= "12:30":
        for p in ("주방핫", "카운터"):
            peak_ok.append(
                any(lv.get((x, p), 0) >= 3 for x in on.loc[on["주포지션"] == p, "직원ID"])
            )

# ---------- 직원 만족·공정성
wh = s[s["직원ID"] != "E00"].groupby("직원ID")["h"].sum()
out_range = sum(
    max(0, pref.loc[e, "희망주당시간_최소"] - h) + max(0, h - pref.loc[e, "희망주당시간_최대"])
    for e, h in wh.items()
    if e in pref.index
)
weekend = s[pd.to_datetime(s["날짜"]).dt.dayofweek >= 5].groupby("직원ID").size()
bp = {
    tuple(sorted((a, b)))
    for a, b, x in zip(pair["직원ID_A"], pair["직원ID_B"], pair["궁합점수"], strict=False)
    if x <= -1
}
conflict = 0
for _d, g in s.groupby("날짜"):
    ids = g.set_index("직원ID")[["st", "en"]]
    for a, b in bp:
        if (
            a in ids.index
            and b in ids.index
            and ids.loc[a, "st"] < ids.loc[b, "en"]
            and ids.loc[b, "st"] < ids.loc[a, "en"]
        ):
            conflict += 1
pref_pos = sum(
    r.주포지션 in (pref.loc[r.직원ID, "선호포지션1"], pref.loc[r.직원ID, "선호포지션2"])
    for r in s.itertuples()
    if r.직원ID in pref.index
) / max(1, (s["직원ID"] != "E00").sum())
tr_ok = 0
for t in train.itertuples():
    a, b = s[s["직원ID"] == t.직원ID], s[s["직원ID"] == t.교육자]
    tr_ok += sum(
        1
        for r in a.itertuples()
        for q in b[b["날짜"] == r.날짜].itertuples()
        if r.st < q.en and q.st < r.en
    )

# ---------- 인건비
w = s[s["직원ID"] != "E00"].copy()
w["시급"] = w["직원ID"].map(carry["시급"])
base = (w["h"] * w["시급"]).sum()
juhyu = sum(
    min(8, staff.loc[e, "계약주당시간"] / 40 * 8) * carry.loc[e, "시급"]
    for e in wh.index
    if (staff.loc[e, "계약주당시간"] or 0) >= 15
)
hol = str(week.get("공휴일", ""))
hol_days = [x.split()[0] for x in hol.split(", ") if x and x != "nan"]
holpay = (w[w["날짜"].isin(hol_days)]["h"] * w[w["날짜"].isin(hol_days)]["시급"]).sum() * 0.5
cost = base + juhyu + holpay

res = [
    ("필수 규칙 위반", len(V), "0이어야 함"),
    ("필요 인원 부족(인·30분)", round(short, 1), "낮을수록 좋음"),
    (
        "피크 숙련자 확보율",
        f"{sum(peak_ok) / max(1, len(peak_ok)):.0%}",
        "주방핫·카운터 레벨3 이상",
    ),
    ("희망시간 범위 이탈(시간)", round(out_range, 1), "낮을수록 좋음"),
    ("궁합 -1 쌍 동시근무(회)", conflict, "주 2회 이하 권장"),
    ("선호 포지션 배치율", f"{pref_pos:.0%}", ""),
    ("교육 페어 근무(회)", tr_ok, "09_training_plan"),
    (
        "주말근무 최다-최소(주말가능자)",
        int(weekend.max() - weekend.min()) if len(weekend) else 0,
        "",
    ),
    ("예상 인건비(원)", f"{cost:,.0f}", f"예산 {week['인건비_예산']:,.0f}원"),
]
print(f"\n=== {WEEK.name} 주 근무표 평가: {SCHED.name} ===")
print(pd.DataFrame(res, columns=["지표", "값", "기준"]).to_string(index=False))
if V:
    print("\n[필수 규칙 위반]")
    print(pd.DataFrame(V, columns=["규칙", "직원", "날짜", "내용"]).to_string(index=False))
