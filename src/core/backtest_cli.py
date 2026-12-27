"""`wcda-backtest`: run the eval harness against the real database.

Read-only. Prints a report and writes nothing.

On a database with no measured shots -- which is the state until the shot
log has been used a few dozen times -- every metric prints INSUFFICIENT DATA
and the command exits 0. That is the correct result, not a failure.

``--compare`` adds a side-by-side ln(T_r) score of the engine against simple
baselines and, when scikit-learn is installed (``pip install -e '.[ml]'``),
the statistical challengers in ``core.challengers``.
"""

from __future__ import annotations

import argparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from database.database import SessionLocal
from database.models import Bean, BrewSetup, DialInLog, Recommendation, as_float

from .auth import single_user_owner
from .brewing import GrinderCaps, target_for
from .engine import grinder_caps, machine_caps
from .eval_harness import Outcome, backtest, compare_models, outcome_table
from .retrieval import fetch_calibration_shots, to_shot_record
from .time_models import (
    AnchoredTimeModel,
    BeanMeanTimeModel,
    EngineTimeModel,
    PriorOnlyTimeModel,
    TimeModel,
)


def comparison_models(caps: GrinderCaps) -> list[TimeModel]:
    """The engine, its baselines and -- if installed -- the challengers."""
    models: list[TimeModel] = [
        EngineTimeModel(caps),
        PriorOnlyTimeModel(caps),
        AnchoredTimeModel(caps, all_shots=False, name="last_shot"),
        AnchoredTimeModel(caps, all_shots=True, name="all_shots"),
        BeanMeanTimeModel(),
    ]
    try:
        from .challengers import challengers
    except ImportError:
        print(
            "  note: scikit-learn is not installed, so only the engine and its "
            "baselines are compared (pip install -e '.[ml]' adds the rest)."
        )
    else:
        models += challengers()
    return models


def linked_outcomes(db: Session, owner: str, setup_id: int) -> list[Outcome]:
    """Every shot on this setup beside each proposal stored for it.

    A shot can appear for the engine and for the AI. An AI proposal nobody saw
    is counted apart: it can match a shot but cannot have led to it.
    """
    found: list[Outcome] = []
    for link in (DialInLog.recommendation_id, DialInLog.ai_recommendation_id):
        rows = db.execute(
            select(DialInLog, Bean, Recommendation)
            .join(Bean, DialInLog.bean_id == Bean.id)
            .join(Recommendation, link == Recommendation.id)
            .where(DialInLog.owner == owner, DialInLog.setup_id == setup_id)
        ).tuples()
        for log, bean, rec in rows:
            unseen = (rec.inputs_json or {}).get("shown") is False
            found.append(
                Outcome(
                    f"{rec.source} (unseen)" if unseen else rec.source,
                    as_float(rec.grind_clicks),
                    to_shot_record(log, bean),
                )
            )
    return found


def run(
    setup_id: int | None = None, owner: str | None = None, compare: bool = False
) -> int:
    # Every row is owner-scoped, so the CLI needs an identity too. There is no
    # request to take one from: default to the single-user owner, which is who
    # this database belongs to on a `single` instance, and let --owner name a
    # different login when pointed at the multi-user database.
    owner = (owner or single_user_owner()).strip().lower()
    db = SessionLocal()
    try:
        setups = (
            [db.get(BrewSetup, setup_id)]
            if setup_id
            else db.query(BrewSetup).filter(BrewSetup.owner == owner).all()
        )
        setups = [s for s in setups if s is not None and s.owner == owner]
        if not setups:
            print(f"No brew setups found for owner {owner!r}.")
            return 1

        for setup in setups:
            caps = grinder_caps(setup.grinder)
            machine = machine_caps(setup.machine)
            shots = fetch_calibration_shots(db, owner, setup.id)

            print("=" * 60)
            print(f"{setup.name}  -- {len(shots)} measured shots")
            print("=" * 60)
            if not caps.has_range:
                print(
                    "  note: this grinder has no recorded range, so the engine "
                    "abstains from naming a grind setting here."
                )
            report = backtest(shots, target_for(), caps, machine)
            print(report.render())
            print(outcome_table(linked_outcomes(db, owner, setup.id), caps.move_clicks))
            if compare:
                print()
                models = comparison_models(caps)
                for scheme in ("loo", "walk_forward"):
                    print(compare_models(shots, models, scheme).render())
            print()

        print(
            "Metrics marked INSUFFICIENT DATA need more logged shots. Each shot "
            "with a grind, a time and a weight counts toward them."
        )
        return 0
    finally:
        db.close()


def cli() -> None:
    parser = argparse.ArgumentParser(
        prog="wcda-backtest",
        description="Measure the recommendation engine against your own logs.",
    )
    parser.add_argument(
        "--setup-id", type=int, default=None, help="only back-test this setup"
    )
    parser.add_argument(
        "--owner",
        default=None,
        help="whose logs to back-test (default: the single-user owner)",
    )
    parser.add_argument(
        "--compare",
        action="store_true",
        help="also score the engine against baselines and statistical models",
    )
    args = parser.parse_args()
    raise SystemExit(run(args.setup_id, args.owner, args.compare))


if __name__ == "__main__":
    cli()
