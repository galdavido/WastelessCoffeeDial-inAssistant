from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .parsing import parse_grind_clicks

# Names typed by a person: a coffee, a roaster, a grinder, a setup. The cap is
# far above anything real and only stops a runaway paste reaching the table.
Name = Annotated[str, Field(max_length=200)]
# Goes out to search engines and into a prompt, so it is kept short.
ProductName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
]


# Limits far outside anything real. They catch a slipped decimal separator or a
# timer left running with a message that says so, where the database would refuse
# the number with a bare error, or the engine would take it for a measurement.
PositiveGrams = Annotated[float, Field(allow_inf_nan=False, gt=0, le=200)]
Grams = Annotated[float, Field(allow_inf_nan=False, ge=0, le=2000)]
Seconds = Annotated[float, Field(allow_inf_nan=False, ge=0, le=3600)]
# Its column holds three digits and a tenth.
PrepSeconds = Annotated[float, Field(allow_inf_nan=False, ge=0, le=999)]
Clicks = Annotated[float, Field(allow_inf_nan=False, ge=-9999, le=9999)]


def _dial_can_show(value: str) -> str:
    clicks = parse_grind_clicks(value)
    if clicks is not None and abs(clicks) > 9999:
        raise ValueError("That is not a grind setting")
    return value


GrindSetting = Annotated[str, Field(max_length=100), AfterValidator(_dial_can_show)]


def _not_in_the_future(value: date) -> date:
    # A day of slack: the phone may already be on tomorrow's date.
    if value > date.today() + timedelta(days=1):
        raise ValueError("Roast date cannot be in the future")
    return value


RoastDate = Annotated[date, AfterValidator(_not_in_the_future)]


TasteAxis = Literal["very_sour", "sour", "balanced", "bitter", "very_bitter"]
Rating = Annotated[int, Field(ge=1, le=5)]


class FeedbackRequest(BaseModel):
    coffee_data: dict[str, Any]
    actual_grind: GrindSetting | None = None
    dose_g: PositiveGrams | None = None
    image_name: str | None = None
    # Measured outcome. All optional, and absent means unmeasured -- never
    # substituted with a default, because calibration reads these as truth.
    yield_g: Grams | None = None
    # A float, even though the column is whole seconds: the wizard's timer
    # reports tenths, and an int here rejected every timed shot outright.
    # Rounding to the second happens on the way into the row.
    time_s: Seconds | None = None
    taste_axis: TasteAxis | None = None
    astringent: bool | None = None
    # Optional 1-5 score; an older cached client sends none.
    rating: Rating | None = None
    # Nothing came out. Any outcome sent beside it is not stored.
    choked: bool = False
    brew_temp_c: Annotated[float, Field(allow_inf_nan=False, ge=0, le=150)] | None = (
        None
    )
    # Pre-infusion duration and the rest before the pull. Covariates, not
    # part of time_s -- see docs/science.md#preinfusion.
    preinfusion_s: PrepSeconds | None = None
    pause_s: PrepSeconds | None = None
    # What was on screen when the shot was pulled: the engine's recipe and, if
    # it was asked for, the AI's. Both are stored; neither is "the one followed".
    recommendation_id: int | None = None
    ai_recommendation_id: int | None = None


class ShotOutcomeInput(BaseModel):
    """How a logged shot came out, corrected.

    It replaces the whole outcome, so every field has to be there: one left
    out would otherwise be wiped without anybody asking for it.
    """

    yield_g: Grams | None
    time_s: Seconds | None
    taste_axis: TasteAxis | None
    astringent: bool | None
    rating: Rating | None
    choked: bool


class RecommendationRequest(BaseModel):
    """Ask for a recipe, either for a scanned bag or one already saved.

    `bean_id` is what makes fine-tuning possible: the engine then works from
    the real Bean row, so roast date and roast level are populated and the
    resulting recommendation is stored against a real bean.
    """

    coffee_data: dict[str, Any] | None = None
    bean_id: int | None = None
    dose_g: PositiveGrams | None = None
    # Gemini writes the prose only for the first recipe on a coffee (a scan,
    # or opening it from the library). Dose changes, setup switches and the
    # refresh after a shot send False and get the deterministic template:
    # every number is the same either way, and those are the waits that
    # matter most. Defaults to True so an older cached client keeps working.
    explain: bool = True

    @model_validator(mode="after")
    def _needs_a_subject(self) -> RecommendationRequest:
        if self.coffee_data is None and self.bean_id is None:
            raise ValueError("coffee_data or bean_id is required")
        return self


class AiSuggestionRequest(BaseModel):
    """Which coffee to ask about: one in the library, or a scanned bag."""

    coffee_data: dict[str, Any] | None = None
    bean_id: int | None = None

    @model_validator(mode="after")
    def _needs_a_subject(self) -> AiSuggestionRequest:
        if self.coffee_data is None and self.bean_id is None:
            raise ValueError("coffee_data or bean_id is required")
        return self


class DoseUpdate(BaseModel):
    dose_g: PositiveGrams


class GearInput(BaseModel):
    grinder_id: int
    machine_id: int


class GearLookupInput(BaseModel):
    type: Literal["grinder", "espresso_machine"]
    brand: ProductName
    model: ProductName


# In Celsius, and a Fahrenheit number is refused rather than believed.
BrewerTemp = Annotated[float, Field(allow_inf_nan=False, ge=50, le=110)]


class EquipmentInput(BaseModel):
    """An equipment entry, and what the hardware can physically do.

    The capabilities are all optional. Where the engine has no capability
    data it abstains from recommending a value rather than guessing one, so a
    blank field is a safe answer -- but spec_source should carry a citation
    whenever the numbers are filled in, since an uncited capability row is a
    guess.
    """

    type: Literal["grinder", "espresso_machine"]
    brand: Name
    model: Name
    grind_min_clicks: Clicks | None = None
    grind_max_clicks: Clicks | None = None
    grind_step_clicks: (
        Annotated[float, Field(allow_inf_nan=False, gt=0, le=90)] | None
    ) = None
    grind_um_per_click: (
        Annotated[float, Field(allow_inf_nan=False, gt=0, le=1000)] | None
    ) = None
    finer_direction: Literal["lower_is_finer", "higher_is_finer"] | None = None
    burr_type: Name | None = None
    basket_size_g: Annotated[float, Field(allow_inf_nan=False, ge=5, le=60)] | None = (
        None
    )
    temp_min_c: BrewerTemp | None = None
    temp_max_c: BrewerTemp | None = None
    temp_controllable: bool | None = None
    spec_source: Annotated[str, Field(max_length=2000)] | None = None

    @model_validator(mode="after")
    def _ranges_run_upwards(self) -> EquipmentInput:
        low, high = self.grind_min_clicks, self.grind_max_clicks
        if low is not None and high is not None and low >= high:
            raise ValueError("The lowest number on the dial must be below the highest")
        # These may be equal: some machines have one temperature.
        cool, hot = self.temp_min_c, self.temp_max_c
        if cool is not None and hot is not None and cool > hot:
            raise ValueError("The min temp cannot be above the max temp")
        return self


class LogDetailsInput(BaseModel):
    grind_setting: GrindSetting | None = None
    # Zero means it was not measured, as in resolve_log_values.
    dose_g: Annotated[float, Field(allow_inf_nan=False, ge=0, le=200)] | None = None
    yield_g: Grams | None = None
    # Float for the same reason as FeedbackRequest.time_s: a typed "27.5"
    # must not be a validation error.
    time_s: Seconds | None = None
    rating: int | None = None
    tasting_notes: Annotated[str, Field(max_length=4000)] | None = None


class BeanRecordInput(BaseModel):
    roaster: Name
    name: Name
    origin: Name
    process: Name
    roast_level: Name
    # Typed by hand, so it is how a misread from the bag scan gets corrected.
    # Left out entirely (an older cached client), the stored date is kept.
    roast_date: RoastDate | None = None
    log: LogDetailsInput | None = None


class NewCoffeeInput(BeanRecordInput):
    """A coffee added by hand.

    With ``ask``, a coffee already in the library is reported instead of being
    stored twice. The default adds it, which is what a cached client that does
    not know the question expects.
    """

    if_exists: Literal["ask", "add"] = "add"


class RoastDateInput(BaseModel):
    roast_date: RoastDate


class EmailInput(BaseModel):
    email: Annotated[str, Field(max_length=320)]


class CodeInput(BaseModel):
    challenge_id: Annotated[str, Field(max_length=64)]
    # Longer than the six digits, for the spaces that come with pasting.
    code: Annotated[str, Field(max_length=32)]


# --- Bug reports -------------------------------------------------------------

# Postgres cannot store a NUL character, and no phone types one.
_NO_NUL = r"^[^\x00]*$"
ShortText = Annotated[str, Field(max_length=100, pattern=_NO_NUL)]


class _ReportPart(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReportEvent(_ReportPart):
    """One thing that happened in the app before the report."""

    at: datetime
    kind: Literal["screen", "request", "error"]
    text: Annotated[str, Field(max_length=300, pattern=_NO_NUL)]


class ReportDetails(_ReportPart):
    """What the app adds by itself. The form shows all of it before sending."""

    app_version: int | None
    server_version: int | None
    engine_version: ShortText | None
    user_agent: Annotated[str, Field(max_length=500, pattern=_NO_NUL)]
    screen_size: ShortText
    language: ShortText
    installed: bool
    online: bool
    screen: ShortText
    dialog: ShortText | None
    bean_id: int | None
    recommendation_id: int | None
    events: Annotated[list[ReportEvent], Field(max_length=20)]


class BugReportInput(_ReportPart):
    id: UUID
    text: Annotated[str, Field(max_length=4000, pattern=_NO_NUL)]
    details: ReportDetails

    @field_validator("text")
    @classmethod
    def _says_something(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("say what happened")
        return value
