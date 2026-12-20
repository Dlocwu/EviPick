"""输出角色化 MVP 指标汇总（读取 EVIPICK_METRICS_DB 指向的 SQLite 埋点库）。

指标：角色选择率 / 决策完成率 / 角色复选率 / 信任评分均值。
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evipick_agent.runtime.dotenv_loader import load_dotenv
from evipick_agent.persona.metrics import DEFAULT_METRICS_DB, PersonaMetricsStore


def build_report(db_path):
    raw = str(db_path or "").strip()
    if not raw:
        return {
            "db": raw,
            "exists": False,
            "disabled": True,
            "summary": {
                "counts": {},
                "selection_rate": None,
                "decision_completion_rate": None,
                "persona_reselect_rate": None,
                "trust_rating_avg": None,
            },
        }
    path = Path(raw)
    if not path.exists():
        return {
            "db": raw,
            "exists": False,
            "disabled": False,
            "summary": {
                "counts": {},
                "selection_rate": None,
                "decision_completion_rate": None,
                "persona_reselect_rate": None,
                "trust_rating_avg": None,
            },
        }
    store = PersonaMetricsStore(raw)
    try:
        summary = store.summary()
    finally:
        store.close()
    return {"db": raw, "exists": True, "disabled": False, "summary": summary}


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=os.environ.get("EVIPICK_METRICS_DB", DEFAULT_METRICS_DB),
        help="指标 SQLite 路径，默认取 EVIPICK_METRICS_DB 或 .evipick/persona_metrics.sqlite3",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = build_report(args.db)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
