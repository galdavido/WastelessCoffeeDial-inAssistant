"""Shots that choked: the machine pushed and nothing came out.

Such a shot has no time and no weight, so the grind law cannot read it, but it
says one thing for certain: that setting was too fine for this coffee
(docs/science.md#choked). Pure, like ``brewing``: no database.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from .brewing import (
    GrinderCaps,
    Recipe,
    beta_prior,
    finer_by,
    is_finer,
    rewrite_grind_note,
    snap_to_step,
    value_of,
)


@dataclass(frozen=True)
class Pull:
    """One shot of a coffee, reduced to whether anything came out."""

    grind_clicks: float
    choked: bool


def _coarsest_choked(pulls: Sequence[Pull], caps: GrinderCaps) -> float | None:
    """The coarsest setting that choked and has not run since, newest first."""
    ran: list[float] = []
    coarsest: float | None = None
    for pull in pulls:
        clicks = pull.grind_clicks
        if not pull.choked:
            ran.append(clicks)
        elif all(is_finer(clicks, later, caps) for later in ran) and (
            coarsest is None or is_finer(coarsest, clicks, caps)
        ):
            coarsest = clicks
    return coarsest


def _finest_allowed(
    choked_at: float,
    pulls: Sequence[Pull],
    caps: GrinderCaps,
    beta: float,
    measured: bool,
) -> float:
    """The finest setting still worth a try after a choke at ``choked_at``.

    ``measured`` says the grind was worked out from this coffee's own shots.
    """
    ran_coarser = [
        pull.grind_clicks
        for pull in pulls
        if not pull.choked and is_finer(choked_at, pull.grind_clicks, caps)
    ]
    if measured and ran_coarser:
        moves = 1
    else:
        # How far too fine it was is unknown: the largest move the engine makes
        # on the evidence of one shot.
        clicks = value_of("max_move_fraction") / abs(beta)
        moves = max(1, math.ceil(clicks / caps.move_clicks))
    allowed = finer_by(choked_at, -float(moves), caps)
    for ran in ran_coarser:
        # A setting that is known to run is never closed.
        if is_finer(ran, allowed, caps):
            allowed = ran

    allowed = snap_to_step(allowed, caps)
    if not is_finer(choked_at, allowed, caps):
        allowed = snap_to_step(choked_at - caps.finer_sign * caps.step_clicks, caps)
    if caps.min_clicks is not None:
        allowed = max(allowed, caps.min_clicks)
    if caps.max_clicks is not None:
        allowed = min(allowed, caps.max_clicks)
    return allowed


def keep_off_choked(
    recipe: Recipe, caps: GrinderCaps, pulls: Sequence[Pull], beta: float | None
) -> Recipe:
    """The recipe, kept coarser than where this coffee choked.

    ``pulls`` is this coffee on this gear, newest first. Runs after the other
    guardrails, and only ever makes the grind coarser.
    """
    choked_at = _coarsest_choked(pulls, caps)
    if choked_at is None:
        return recipe
    if recipe.grind_clicks is None:
        note = (
            f"it choked at {choked_at:g}, so start clearly coarser than {choked_at:g}"
        )
        return replace(recipe, notes=(*recipe.notes, note))

    allowed = _finest_allowed(
        choked_at,
        pulls,
        caps,
        beta or beta_prior(caps),
        measured=recipe.anchor_clicks is not None,
    )
    if not is_finer(recipe.grind_clicks, allowed, caps):
        return recipe
    reason = (
        f"this coffee choked at {choked_at:g} and nothing came out, so the grind "
        f"stays at {allowed:g} or coarser"
    )
    held_by = f"it choked at {choked_at:g}"
    notes = list(recipe.notes)
    grind_note = recipe.grind_note
    if recipe.step is not None:
        # The step was to a setting that is now closed, so it is not taken.
        notes = [note for note in notes if note != grind_note]
        grind_note = reason
    else:
        notes, grind_note = rewrite_grind_note(
            notes, recipe, allowed, recipe.grind_clicks, held_by, caps
        )
    return replace(
        recipe,
        grind_clicks=allowed,
        step=None,
        guardrails_hit=(*recipe.guardrails_hit, "grind_choked"),
        notes=(*notes, reason),
        grind_note=grind_note,
    )
