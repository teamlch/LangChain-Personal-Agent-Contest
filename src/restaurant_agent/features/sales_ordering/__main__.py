"""기능 1 관리 명령.

    uv run python -m restaurant_agent.features.sales_ordering reset

reset: 발주 장부와 소진 보정을 비운다. 이벤트 재생이나 웹 데모를 처음부터 다시 돌리기 전에 쓴다.
(비우지 않으면 앞 판의 발주서가 '이미 넣은 발주'로 남아 추천이 달라진다.)
"""

import sys

from restaurant_agent.features.sales_ordering.data import drafts_dir
from restaurant_agent.features.sales_ordering.orders import reset_order_ledger


def main(argv: list[str]) -> int:
    if argv[:1] != ["reset"]:
        print(__doc__)
        return 2
    cleared = reset_order_ledger()
    print(
        f"발주 장부 {cleared['ledger']}건, 소진 보정 {cleared['usage_adjustments']}건을 지웠습니다 ({drafts_dir()})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
