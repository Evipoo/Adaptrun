import math
import re
from datetime import date
from typing import Any, Dict, Optional, List
from pydantic import BaseModel, Field, field_validator

VALID_RUN_SPORTS = {"Run", "TrailRun", "VirtualRun"}
VALID_STRENGTH_SPORTS = {"WeightTraining", "StrengthTraining", "Crossfit"}
VALID_STATE_TAGS = {"NORMAL", "SYNC_GAP", "NO_DATA", "INJURY", "ILLNESS", "OFF_SEASON", "TRAVEL"}
INDOOR_NAME_TOKENS = ("treadmill", "indoor", "zwift")
HIGH_INTENSITY_ZONE_KEYS = ("Z4", "Z5", "Z5a", "Z5b", "Z5c", "Z6", "Z7")
SUBJECTIVE_SCALE_1_4 = {1: 0.0, 2: 0.15, 3: 0.50, 4: 1.0}
FEEL_SCALE_1_5 = {1: 0.0, 2: 0.10, 3: 0.25, 4: 0.65, 5: 1.0}


def is_indoor_activity(act) -> bool:
    """True for indoor/treadmill running sessions (VirtualRun or indoor name token)."""
    sport = str(getattr(act, "sport_type", "") or "")
    name = (getattr(act, "name", "") or "").lower()
    return sport == "VirtualRun" or any(tok in name for tok in INDOOR_NAME_TOKENS)


def format_pace(sec: Optional[float]) -> str:
    """Format seconds-per-km as 'M:SS/km'."""
    if sec is None or sec <= 0:
        return "--:--/km"
    m = int(sec // 60)
    s = int(round(sec % 60))
    if s == 60:
        m += 1
        s = 0
    return f"{m}:{s:02d}/km"

_NAME_TOKEN_CACHE: Dict[tuple, "re.Pattern"] = {}

def name_has(name: Optional[str], *tokens: str) -> bool:
    """
    Word-bounded, case-insensitive activity-name keyword match (allows a plural 's').
    Avoids substring false positives such as 'hill' in 'Chilly', 'race' in 'Embrace' or 'arm' in 'warm'.
    """
    key = tuple(tokens)
    pat = _NAME_TOKEN_CACHE.get(key)
    if pat is None:
        pat = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(t.lower()) for t in tokens) + r")(?:s|es)?(?![a-z0-9])")
        _NAME_TOKEN_CACHE[key] = pat
    return bool(pat.search((name or "").lower()))

STRICT_EASY_NAME_TOKENS = ("easy", "recovery", "shakeout", "jog")

_PHASE_TAG_RE = re.compile(
    r"\([^)]*\b(?:base|build|peak|specific|taper|recovery|prep)\b[^)]*\)",
    re.IGNORECASE,
)


def strip_phase_tag(name: Optional[str]) -> str:
    """Strips parenthetical macrocycle phase tags like '(Base)' or '(75m • Base)' before keyword checks."""
    return _PHASE_TAG_RE.sub(" ", name or "").strip()


def is_lthr_calibration_name(name: Optional[str]) -> bool:
    """True for 30m LTHR calibration / time-trial titles such as '[AdaptRun] 30m LTHR Calibration Test'."""
    return name_has(name, "lthr") and name_has(name, "calibration", "30m", "test")


def is_aet_calibration_name(name: Optional[str]) -> bool:
    """True for AeT drift calibration titles such as '[AdaptRun] 60m AeT Drift Test'."""
    return name_has(name, "aet") and name_has(name, "drift", "60m", "calibration", "test")

class ActivityIn(BaseModel):
    activity_id: str
    activity_date: date
    sport_type: str = "Run"             # Run, TrailRun, Ride, Swim, WeightTraining, etc.
    name: str = "Workout"
    duration_min: float = 0.0
    distance_km: float = 0.0
    elevation_gain_m: float = 0.0
    elevation_loss_m: float = 0.0
    avg_hr: Optional[float] = None
    max_hr: Optional[float] = None
    avg_cadence: Optional[float] = None # spm (running)
    avg_pace_sec_km: Optional[float] = None
    gap_sec_km: Optional[float] = None
    max_speed_ms: Optional[float] = None
    raw_tss: Optional[float] = None     # Intervals.icu load / TRIMP / rTSS
    hr_load: Optional[float] = None     # Intervals.icu HR-based training load
    pace_load: Optional[float] = None   # Intervals.icu pace-based training load
    power_load: Optional[float] = None  # Intervals.icu power-based training load
    efficiency_factor: Optional[float] = None  # Intervals.icu icu_efficiency_factor
    avg_altitude_m: Optional[float] = None     # Intervals.icu average_altitude (m)
    pa_hr_decoupling: Optional[float] = None
    is_interval_or_race: bool = False
    time_in_zones_min: Optional[Dict[str, float]] = None  # {"Z1": 10.0, "Z2": 30.0, ...}
    best_efforts: Optional[List[Dict[str, float]]] = None # [{"duration_sec": 240.0, "distance_m": 1160.0}, ...]
    work_reps: Optional[List[Dict[str, Any]]] = None      # Structured quality WORK intervals summary
    rpe: Optional[float] = None         # 1-10
    expected_rpe: Optional[float] = None
    failed_workout: bool = False
    injury_flag: bool = False
    temp_c: Optional[float] = None
    dew_point_c: Optional[float] = None
    wbgt_c: Optional[float] = None
    wbgt_max_c: Optional[float] = None
    wbgt_variant: Optional[str] = None
    start_lat: Optional[float] = None
    start_lon: Optional[float] = None
    start_hour: Optional[int] = Field(default=None, ge=0, le=23)  # Local start hour (0-23) from start_date_local
    gear_id: Optional[str] = None       # Optional shoe/gear identifier (display-only)
    gear_name: Optional[str] = None     # Optional shoe/gear display name (display-only)

class SanitizedActivity(ActivityIn):
    cadence_lock_flagged: bool = False
    gps_spike_flagged: bool = False
    max_speed_spike_flagged: bool = False
    avg_speed_corrupted_flagged: bool = False
    pa_hr_valid: bool = False
    pa_hr_heat_confounded: bool = False  # Outdoor YELLOW+ WBGT run with Pa:Hr drift > alert (thermal, not fatigue)
    sanitized_tss: float = 0.0
    mechanical_load: float = 0.0
    neuromuscular_load: float = 0.0
    is_lower_body_strength: bool = False
    sanitizer_notes: List[str] = Field(default_factory=list)

class WellnessDay(BaseModel):
    day: date
    hrv_rmssd: Optional[float] = None
    rhr: Optional[float] = None
    sleep_hours: Optional[float] = None
    feel: Optional[int] = Field(default=None, ge=1, le=5)  # Intervals.icu 1-5 scale (1=strong/best, 5=weak/worst)
    soreness: Optional[int] = None      # 1-4 scale (4=severe)
    fatigue: Optional[int] = None       # 1-4 scale (4=severe)
    mood: Optional[int] = None          # 1-4 scale
    sleep_quality: Optional[int] = None # 1-4 scale
    state_tag: str = "NORMAL"           # NORMAL, SYNC_GAP, INJURY, ILLNESS, OFF_SEASON, TRAVEL
    notes: str = ""

    @field_validator("hrv_rmssd", "rhr", "sleep_hours")
    @classmethod
    def _reject_non_finite_vitals(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not math.isfinite(float(v)):
            raise ValueError("Vital metric must be a finite number.")
        return v

class PrescriptionRecord(BaseModel):
    day: date
    workout_type: str                   # REST, EASY_AEROBIC, THRESHOLD, VO2MAX, LONG_RUN, etc.
    title: str
    target_duration_min: float = 0.0
    target_zone: str = "Z2"             # Primary target zone (Z1..Z5)
    target_quality_min: float = 0.0     # Expected time in Z4/Z5 for quality sessions
    modality: str = "HYBRID"
    target_pace_sec_km: Optional[float] = None
    target_hr_max: Optional[float] = None
    indoor_treadmill: bool = False

class RaceGoal(BaseModel):
    race_id: str
    name: str
    race_date: date
    distance_km: float
    priority: str = "A"                 # A, B, C
    elevation_gain_m: float = 0.0       # Total course ascent (m) for hilly/ultra periodization & GAP prediction
    elevation_loss_m: Optional[float] = None  # Total course descent (m); None defaults to elevation_gain_m (loop)
    terrain: str = "ROAD"               # ROAD | TRAIL
    target_peak_km: Optional[float] = None  # Optional athlete-chosen peak weekly volume (km/wk); None = Auto
    target_pace_sec_km: Optional[float] = None
    ambition: str = "STRONG"            # FINISH | STRONG | TIME: sets the peak week for the daily allowance plan
    goal_time_min: Optional[float] = None  # Optional goal finish time; replaces ambition for half and marathon volume
    is_qualifier: bool = False          # Seeding qualifier B-race flag (triggers qualifier mini-taper + recovery)

    def effective_elevation_loss_m(self) -> float:
        if self.elevation_loss_m is not None:
            return max(0.0, float(self.elevation_loss_m))
        return max(0.0, float(self.elevation_gain_m or 0.0))

class DailyOverride(BaseModel):
    day: date
    state_tag: str
    notes: str = ""

class BacktestRequest(BaseModel):
    risk_tolerance: Optional[str] = None
    lead_window_days: int = 3
    run_grid_search: bool = True
    walk_forward: bool = True
    train_window_days: int = 180
    test_window_days: int = 90
    step_days: int = 90
