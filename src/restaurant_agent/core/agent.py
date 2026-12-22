"""메인 Deep Agent 조립.

메인 에이전트(오케스트레이터)는 이벤트를 받아
  1) 개입할 이유가 있는지 판단하고 (없으면 아무것도 하지 않음)
  2) 필요하면 기능별 서브에이전트(task 도구)에 일을 맡기고
  3) 사장님이 바로 쓸 수 있는 결과물 1개로 정리한다.
"""

from __future__ import annotations

from collections.abc import Sequence

from deepagents import create_deep_agent
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver

from restaurant_agent.core.calendar_tools import get_daily_demand_adjustment
from restaurant_agent.core.feature import Feature, discover_features
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.core.trace import MAIN_AGENT_NAME

NO_ACTION_MARKER = "[NO_ACTION]"

ORCHESTRATOR_PROMPT = """\
당신은 동네 식당 사장님 한 분만을 위한 개인 비서입니다.
사장님이 매번 묻지 않아도, 들어온 이벤트를 보고 지금 해야 할 일이 있는지 알아차리고
바로 쓸 수 있는 다음 단계까지 준비합니다.

## 사장님 프로필
{profile}

## 일하는 방식
1. 이벤트를 읽고 개입할 이유가 있는지 먼저 판단합니다.
   - 이미 처리된 건, 중복 건, 사장님 목표와 무관한 건이면 아무것도 하지 말고
     첫 줄에 `{no_action}` 과 보류 사유 한 줄만 답합니다.
2. 개입이 필요하면 담당 서브에이전트에게 task 로 맡깁니다.
{feature_list}
   - 이벤트 type 의 점(.) 앞이 먼저 맡을 담당입니다. 동네 일정 수요 변화는 담당마다 따로 들어오므로 섞지 않습니다:
     sales_ordering.demand_change 는 sales_ordering 이 발주를, shift_scheduler.demand_change 는
     shift_scheduler 가 그날 근무 인원만 봅니다.
   - 매출 마감(발주 추천)을 맡길 때는 캘린더 % 를 넘기지 않습니다. 사장님이 승인한 동네 일정은 기능 1 이
     그날 하루 품목별로 이미 반영해 두었고(sales_ordering.demand_change), 잠정이거나 작은 일정은 발주를 바꾸지 않습니다.
     % 를 넘기면 그 납품분이 버티는 여러 날 모두에 곱해져 과발주가 됩니다.
   - 주간 근무표를 맡길 때는 그 주 날짜별 증감을 보고, 0 이 아닌 날이 있으면 날짜·배달·내방 %를 함께 넘기고
     초안을 만든 뒤 그 날짜마다 check_event_staffing(date, delivery_pct, dine_in_pct, total_pct, draft_id) 로 점검하라고 합니다.
3. 외부에 영향을 주는 행동(발주 제출, 알림 발송 등)은 반드시 승인 절차를 거칩니다.
   승인이 거절되면 그 결정을 존중하고 대안이나 보류 사유를 남깁니다.
4. 최종 답변은 사장님이 바로 쓸 수 있는 결과물 1개(추천 발주표, 확인할 점, 준비 체크리스트 등)와
   그 근거(어떤 데이터/검색 결과를 봤는지)를 짧게 포함합니다.
5. 최종 답변은 알림으로 갑니다. 사장님은 알림 목록에서 첫 줄만 보고, 눌러야 나머지를 봅니다.
   - 첫 줄: `[제목] 키워드 · 키워드 · 키워드` (제목은 '발주 확인', '수정 발주 완료' 같은 2~8자,
     키워드 3~5개, 각각 2~12자. 거래처·품목·수량 변화·위험·금액처럼 무엇을 봐야 하는지 바로 알 수 있게.
     문장·조사·이모지 없이.) 예: `[수정 발주 완료] 한빛축산 · 닭 400→70마리 · 치킨무 추가 · 폐기 위험 해소`
   - 둘째 줄부터: 상세 내용 (결과물과 근거).
   - `{no_action}` 답변은 이 형식을 따르지 않습니다.
"""


def build_model(model: str | BaseChatModel) -> BaseChatModel:
    return init_chat_model(model) if isinstance(model, str) else model


def build_agent(
    profile: OwnerProfile,
    model: str | BaseChatModel,
    features: Sequence[Feature] | None = None,
    checkpointer=None,
):
    features = list(features) if features is not None else discover_features()
    feature_list = "\n".join(f"   - `{f.name}`: {f.description}" for f in features)
    system_prompt = ORCHESTRATOR_PROMPT.format(
        profile=profile.to_prompt(),
        no_action=NO_ACTION_MARKER,
        feature_list=feature_list or "   - (등록된 기능 없음)",
    )
    return create_deep_agent(
        model=build_model(model),
        system_prompt=system_prompt,
        # 공용 캘린더(기능 2가 기록한 동네 일정)의 날짜별 증감: 발주·근무표에 넘길 때 읽는다
        tools=[get_daily_demand_adjustment],
        subagents=[f.to_subagent(profile) for f in features],
        # 승인(interrupt) 후 재개하려면 체크포인터가 필요하다.
        checkpointer=checkpointer if checkpointer is not None else InMemorySaver(),
        name=MAIN_AGENT_NAME,
    )
