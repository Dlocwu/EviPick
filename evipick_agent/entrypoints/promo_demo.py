from __future__ import annotations

import json

from ..core.promo_solver import (
    Coupon,
    FullReduce,
    Item,
    solve,
)


def main() -> None:
    solutions = solve(
        must_buy=[Item("目标耳机", 26900, wanted=True)],
        fillers=[
            Item("耳机收纳包", 1900),
            Item("替换耳罩", 3900, wanted=True),
            Item("清洁套装", 1200),
        ],
        tiers=[FullReduce(30000, 3000)],
        coupons=[Coupon("full_reduce", 2000, threshold_cents=28000)],
    )
    print(
        json.dumps(
            {
                "scenario": "凑单优惠独立技术演示；不属于当前 Agent 主链路",
                "solutions": [item.to_dict() for item in solutions],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
