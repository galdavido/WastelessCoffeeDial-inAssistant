from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def as_float(value: Any) -> float | None:
    """Numeric columns come back as Decimal; the engine and the API speak floats."""
    return None if value is None else float(value)


# The friends instance is multi-user: `owner` is the Tailscale login the row
# belongs to (see core.auth). The single-user dev instance puts every row under
# one owner ("owner" by default), which is also what migration 0005 backfills
# onto pre-multi-user data. Equipment is the exception: a shared hardware-spec
# catalogue everyone can pick from, where `owner` only records who may edit an
# entry (NULL = shared and read-only; see migration 0007).


# 1. Beans table
class Bean(Base):
    __tablename__ = "beans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    owner: Mapped[str] = mapped_column(String, index=True)
    roaster: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String)
    origin: Mapped[str] = mapped_column(String)
    process: Mapped[str] = mapped_column(String)
    roast_level: Mapped[str] = mapped_column(String)
    roast_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # 1 light .. 5 dark; canonicalises the several spellings of "medium-light".
    roast_level_ord: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # {field: {value, source_url, at[, corrected]}} for what core.bean_lookup
    # filled in from the web, and when this coffee was last searched for (0014).
    looked_up: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    looked_up_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Back reference to logs
    logs: Mapped[list[DialInLog]] = relationship(back_populates="bean")


# 2. Equipment table (Grinder and Espresso Machine)
class Equipment(Base):
    __tablename__ = "equipment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # Who added it, and so the only person who may change it. NULL is a shared
    # entry (the seeded hardware), read-only for everyone.
    owner: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    type: Mapped[str] = mapped_column(String)
    brand: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)

    # Hardware capability. These bound every number the engine recommends;
    # without them the engine abstains rather than guessing a click number.
    grind_min_clicks: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    grind_max_clicks: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    grind_step_clicks: Mapped[float | None] = mapped_column(
        Numeric(5, 3), nullable=True
    )
    grind_um_per_click: Mapped[float | None] = mapped_column(
        Numeric(6, 2), nullable=True
    )
    finer_direction: Mapped[str | None] = mapped_column(String, nullable=True)
    burr_type: Mapped[str | None] = mapped_column(String, nullable=True)
    basket_size_g: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    temp_min_c: Mapped[float | None] = mapped_column(Numeric(4, 1), nullable=True)
    temp_max_c: Mapped[float | None] = mapped_column(Numeric(4, 1), nullable=True)
    temp_controllable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    # A capability row without a citation is a guess. Store the URL.
    spec_source: Mapped[str | None] = mapped_column(Text, nullable=True)


class BrewSetup(Base):
    __tablename__ = "brew_setups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    owner: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String, index=True)
    grinder_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"))
    machine_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"))

    grinder: Mapped[Equipment] = relationship(foreign_keys=[grinder_id])
    machine: Mapped[Equipment] = relationship(foreign_keys=[machine_id])


# 2b. Every engine output, persisted so proposed-vs-actual can be back-tested.
class Recommendation(Base):
    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    owner: Mapped[str] = mapped_column(String, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    setup_id: Mapped[int | None] = mapped_column(
        ForeignKey("brew_setups.id"), nullable=True
    )
    bean_id: Mapped[int | None] = mapped_column(ForeignKey("beans.id"), nullable=True)
    # 'engine', or 'ai' for the experimental suggestion card (0012).
    source: Mapped[str] = mapped_column(
        String, nullable=False, server_default="engine", default="engine"
    )
    engine_version: Mapped[str] = mapped_column(String)
    grind_clicks: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    dose_g: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    yield_g: Mapped[float | None] = mapped_column(Numeric(6, 1), nullable=True)
    brew_temp_c: Mapped[float | None] = mapped_column(Numeric(4, 1), nullable=True)
    target_time_s: Mapped[float | None] = mapped_column(Numeric(5, 1), nullable=True)
    basis: Mapped[str | None] = mapped_column(String, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Numeric(3, 2), nullable=True)
    inputs_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    rationale_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String, nullable=True)


# 3. The "Shot" logs table (This connects the coffee and equipment)
class DialInLog(Base):
    __tablename__ = "dial_in_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    owner: Mapped[str] = mapped_column(String, index=True)
    bean_id: Mapped[int] = mapped_column(ForeignKey("beans.id"))
    grinder_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"))
    machine_id: Mapped[int] = mapped_column(ForeignKey("equipment.id"))
    grind_setting: Mapped[str] = mapped_column(
        String
    )  # legacy; superseded by grind_clicks
    dose_g: Mapped[float] = mapped_column(Float)  # Input weight
    # Nullable since 0002: an unmeasured shot is recorded as unmeasured.
    # Never invent a value here -- calibration reads these as ground truth.
    yield_g: Mapped[float | None] = mapped_column(Float, nullable=True)  # Output weight
    time_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tasting_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )

    # Engine columns (0002).
    setup_id: Mapped[int | None] = mapped_column(
        ForeignKey("brew_setups.id"), nullable=True
    )
    grind_clicks: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    taste_axis: Mapped[str | None] = mapped_column(String, nullable=True)
    astringent: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    brew_temp_c: Mapped[float | None] = mapped_column(Numeric(4, 1), nullable=True)
    # Pre-infusion duration, and the rest between cutting it and pulling.
    # Kept out of time_s on purpose: the grind law governs pressurised flow,
    # so folding these in would corrupt it. They are covariates, not part of
    # the shot time.
    preinfusion_s: Mapped[float | None] = mapped_column(Numeric(4, 1), nullable=True)
    pause_s: Mapped[float | None] = mapped_column(Numeric(4, 1), nullable=True)
    # Nothing came out (0019): no time, weight or taste, so never 'measured'.
    # The setting still says something -- see core.choked.
    choked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Optional forever: no code path may require a refractometer.
    tds_pct: Mapped[float | None] = mapped_column(Numeric(4, 2), nullable=True)
    # 'measured' | 'partial' | 'synthetic' | 'imported'.
    # Only 'measured' rows may feed calibration, so a row that nobody
    # classified defaults to 'partial' (migration 0008), never to 'measured'.
    data_quality: Mapped[str] = mapped_column(
        String, nullable=False, server_default="partial", default="partial"
    )
    # What was proposed for this shot; what was set is in the columns above.
    # The engine's recipe, and (0013) the AI's independent proposal.
    recommendation_id: Mapped[int | None] = mapped_column(
        ForeignKey("recommendations.id"), nullable=True
    )
    ai_recommendation_id: Mapped[int | None] = mapped_column(
        ForeignKey("recommendations.id"), nullable=True
    )

    # These lines tell Python what the ForeignKey IDs belong to
    bean: Mapped[Bean] = relationship(back_populates="logs")
    grinder: Mapped[Equipment] = relationship(foreign_keys=[grinder_id])
    machine: Mapped[Equipment] = relationship(foreign_keys=[machine_id])
    setup: Mapped[BrewSetup | None] = relationship(foreign_keys=[setup_id])


# 3b. Whose each bag photo is (0015). The file itself is on disk.
class Upload(Base):
    __tablename__ = "uploads"

    image_name: Mapped[str] = mapped_column(String, primary_key=True)
    # NULL: released by its owner, waiting for the file to be removed.
    owner: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )


class GearLookup(Base):
    """One search for what a product can do, shared by everyone who asks."""

    __tablename__ = "gear_lookups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Who asked, for the daily limit. NULL once their account is deleted.
    owner: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String)
    # The names without case, accents and spacing: what makes two asks the same.
    brand_key: Mapped[str] = mapped_column(String)
    model_key: Mapped[str] = mapped_column(String)
    brand: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)  # queued, running, done, failed
    # Times it was started since it was last asked for.
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # {field: {value, source_url, single_source}}
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# 4. Simple key-value settings table for app preferences.
# Settings are per-owner: active_setup_id and default_dose_g were global
# singletons before multi-user, so the unique key is (owner, key), not key
# alone.
class AppSetting(Base):
    __tablename__ = "app_settings"
    __table_args__ = (
        UniqueConstraint("owner", "key", name="uq_app_settings_owner_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    owner: Mapped[str] = mapped_column(String, index=True)
    key: Mapped[str] = mapped_column(String, index=True)
    value: Mapped[str] = mapped_column(String)


# 5. Accounts mode only (0016). `owner` elsewhere is "acct:<accounts.id>", so
# the e-mail address is kept here and on its short-lived codes, nowhere else.
class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuthChallenge(Base):
    """One code that was mailed: to whom, what for, and how it has been used."""

    __tablename__ = "auth_challenges"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    purpose: Mapped[str] = mapped_column(String)
    email: Mapped[str] = mapped_column(String)
    code_hash: Mapped[str] = mapped_column(String)
    ip_hash: Mapped[str] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# 6. Bug reports sent from inside the app. Accounts mode only.
class BugReport(Base):
    __tablename__ = "bug_reports"

    # Picked by the app, so that sending the same report again is no new one.
    id: Mapped[str] = mapped_column(String, primary_key=True)
    owner: Mapped[str] = mapped_column(String, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    text: Mapped[str] = mapped_column(Text)
    details_json: Mapped[str] = mapped_column(Text)
    # NULL: not mailed yet; the daily run tries again.
    mailed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class BugReportImage(Base):
    __tablename__ = "bug_report_images"

    report_id: Mapped[str] = mapped_column(
        ForeignKey("bug_reports.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False
    )
    image: Mapped[bytes] = mapped_column(LargeBinary)
