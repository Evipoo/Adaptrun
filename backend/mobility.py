"""
Daily Long-Distance Running Mobility & Stretches Engine (v5.7.1).

Generates evidence-backed 5-10 minute routines tailored to distance runners:
- Dynamic pre-run activation (5 min) vs. post-run / daily recovery stretching (5, 8, or 10 min).
- Automatically adapts focus to today's workout archetype (Long Run / Downhill / Speedwork / Climbs / Recovery),
  recent 7-day elevation/eccentric load (`loss_acwr`, `vert_7d_m`), heavy lower-body strength yesterday,
  and any recent `[niggle]` notes logged via the Post-Run RPE & Niggle Logger.
- Purely display/guidance + optional daily streak check-in; zero effect on readiness, ACWR, or compliance.
"""
import re
from datetime import date, timedelta
from typing import Dict, List, Optional
from .models import SanitizedActivity
from .physiology import is_loss_ramp_exceeded, is_vert_ramp_exceeded

# Evidence-backed library of long-distance running stretches & mobility drills.
# `bilateral=True` means `sec_per_side` is performed on Left then Right (total = 2 * sec_per_side).
POST_RUN_LIBRARY: Dict[str, dict] = {
    "soleus_wall": {
        "id": "soleus_wall",
        "name": "Bent-Knee Wall Soleus & Achilles Stretch",
        "target_area": "Calves / Achilles",
        "bilateral": True,
        "sec_per_side": 45,
        "cue": "Stand facing a wall with back knee gently bent and heel pressed flat to the floor. Drive the knee forward over the toes until you feel a deep, low calf pull above the Achilles.",
        "benefit": "Relieves lower-calf and Achilles stiffness that absorbs 6-8x bodyweight per distance stride.",
        "alternative": {
            "name": "Stair-Edge Bent-Knee Soleus Drop",
            "cue": "Stand on a step edge holding a rail, soften the working knee ~20°, and slowly let that heel sink below step level until a low calf stretch appears.",
            "when_to_use": "Great when no clear wall is available or you want deeper ankle range.",
        },
        "tags": ["achilles", "calf", "long", "hill", "speed", "downhill", "base"],
    },
    "gastroc_wall": {
        "id": "gastroc_wall",
        "name": "Straight-Knee Wall Gastrocnemius Stretch",
        "target_area": "Upper Calves",
        "bilateral": True,
        "sec_per_side": 40,
        "cue": "Keep the back leg fully straight, toes pointing straight ahead, heel grounded, and lean hips smoothly toward the wall without arching the lower back.",
        "benefit": "Restores upper-calf length after hills, threshold intervals, and forefoot push-off.",
        "alternative": {
            "name": "Downward-Dog Single-Leg Calf Pedal",
            "cue": "From a hands-and-feet inverted V, press one heel firmly toward the floor with a straight knee while softly bending the opposite knee.",
            "when_to_use": "Ideal floor alternative with no wall required.",
        },
        "tags": ["calf", "achilles", "hill", "speed", "climb"],
    },
    "couch_hip_flexor": {
        "id": "couch_hip_flexor",
        "name": "Half-Kneeling Hip Flexor & Quad Reach",
        "target_area": "Hip Flexors / Quads",
        "bilateral": True,
        "sec_per_side": 45,
        "cue": "Kneel on a pad in a 90/90 split stance. Tuck pelvis under (squeeze rear glute first), then shift gently forward and reach same-side arm overhead.",
        "benefit": "Counteracts anterior pelvic tilt, hip-flexor shortening, and quad tightness from long mileage and descents.",
        "alternative": {
            "name": "Standing Split-Stance Runner's Lunge Reach",
            "cue": "Step into a tall standing split stance, soften the rear knee slightly, tuck pelvis under by squeezing the rear glute, and reach the same-side arm overhead.",
            "when_to_use": "Knee-friendly standing option when kneeling on the floor is uncomfortable.",
        },
        "tags": ["hip", "quad", "downhill", "long", "speed", "base"],
    },
    "quad_couch_elevated": {
        "id": "quad_couch_elevated",
        "name": "Rear-Foot Elevated Quad Stretch (Wall / Couch)",
        "target_area": "Quads / Knee Extensors",
        "bilateral": True,
        "sec_per_side": 45,
        "cue": "Place rear instep on a low bench/couch behind you, squeeze the glute to keep pelvis neutral, and stay tall. Avoid hyperextending the lower back.",
        "benefit": "Decompresses eccentric quad tension after downhill conditioning, hilly ultras, or heavy strength.",
        "alternative": {
            "name": "Side-Lying (or Standing) Quad Heel-to-Glute Pull",
            "cue": "Lie on your side (or hold a wall standing), draw top heel gently toward glute keeping knees stacked and pelvis tucked without arching your lower back.",
            "when_to_use": "Gentler on sensitive knees and requires no couch or bench.",
        },
        "tags": ["quad", "knee", "downhill", "strength", "long"],
    },
    "figure4_glute": {
        "id": "figure4_glute",
        "name": "Supine Figure-4 Glute & Piriformis Stretch",
        "target_area": "Glutes / Outer Hip",
        "bilateral": True,
        "sec_per_side": 45,
        "cue": "Lie on your back, cross right ankle over left thigh, and draw the left knee gently toward your chest while keeping tailbone and shoulders relaxed on the floor.",
        "benefit": "Releases deep glute medius and piriformis tension that stabilizes single-leg stance over marathon/ultra distances.",
        "alternative": {
            "name": "Seated Chair Figure-4 Forward Fold",
            "cue": "Sit tall on a chair or bench, cross one ankle over the opposite thigh, flex the top foot, and hinge forward from the hips with a flat spine.",
            "when_to_use": "Easy post-run or desk-side option without lying on the floor.",
        },
        "tags": ["glute", "hip", "itb", "long", "downhill", "base", "recovery"],
    },
    "hamstring_active_floss": {
        "id": "hamstring_active_floss",
        "name": "Supine Active Hamstring Stretch (Strap / Towel)",
        "target_area": "Hamstrings",
        "bilateral": True,
        "sec_per_side": 45,
        "cue": "Lie supine, hold behind thigh or loop a towel around the forefoot, keep a micro-bend in the knee, and gently flex/point the ankle 6-8 times before holding steady tension.",
        "benefit": "Restores posterior-chain extensibility after fast turnover, threshold repeats, and climbing without irritating proximal tendons.",
        "alternative": {
            "name": "Standing Heel-Elevated Hamstring Hinge",
            "cue": "Rest one heel on a low curb, step, or chair with a slight knee bend, keep chest proud, and hinge hips straight back until mid-hamstring tension builds.",
            "when_to_use": "Zero-equipment outdoor option when you don't have a towel or floor mat.",
        },
        "tags": ["hamstring", "speed", "hill", "climb", "long", "base"],
    },
    "hip_90_90": {
        "id": "hip_90_90",
        "name": "Seated 90/90 Hip Internal & External Rotations",
        "target_area": "Hip Capsule / ITB",
        "bilateral": False,
        "sec_per_side": 60,
        "cue": "Sit tall with both knees bent at 90°. Smoothly windshield-wiper knees side to side, pausing 3 seconds at each end range while keeping chest lifted.",
        "benefit": "Keeps hip internal/external rotation fluid to prevent knee-tracking drift and ITB irritation.",
        "alternative": {
            "name": "Supine Windshield-Wiper Hip Rotations",
            "cue": "Lie on your back with feet wider than hip-width and knees bent; slowly drop both knees side-to-side, pausing 3 seconds at each side.",
            "when_to_use": "Ideal if sitting upright in 90/90 cramps the outer hips or rounds your lower back.",
        },
        "tags": ["hip", "itb", "knee", "long", "downhill", "strength", "recovery"],
    },
    "ankle_knee_wall": {
        "id": "ankle_knee_wall",
        "name": "Knee-to-Wall Ankle Dorsiflexion Mobilization",
        "target_area": "Ankles / Shins",
        "bilateral": True,
        "sec_per_side": 35,
        "cue": "Set toes 5-8 cm from a wall. Slowly rock the knee forward to touch the wall while keeping the entire heel glued down (8-10 controlled reps per side).",
        "benefit": "Preserves ankle dorsiflexion needed for efficient midfoot loading on climbs and trails.",
        "alternative": {
            "name": "Half-Kneeling Step-Elevated Ankle Rocks",
            "cue": "Set your front foot on a low step or sturdy book in a lunge and rhythmically drive the knee forward over the 2nd/3rd toe while keeping the heel glued down.",
            "when_to_use": "Works anywhere without needing a flat wall.",
        },
        "tags": ["ankle", "shin", "achilles", "climb", "hill", "speed"],
    },
    "plantar_toe_stretch": {
        "id": "plantar_toe_stretch",
        "name": "Plantar Fascia & Big-Toe Extension Stretch",
        "target_area": "Feet / Plantar Fascia",
        "bilateral": False,
        "sec_per_side": 50,
        "cue": "Kneel with toes tucked underneath you and gently sit hips back onto heels until a comfortable arch stretch appears; shift weight forward briefly if intense.",
        "benefit": "Unloads foot intrinsics and plantar fascia after long pavement miles and carbon/high-stack shoes.",
        "alternative": {
            "name": "Seated Cross-Legged Plantar & Big-Toe Pull",
            "cue": "Sit with one ankle crossed over the opposite knee; gently draw all five toes back toward your shin with one hand while gliding your thumb along the arch.",
            "when_to_use": "Knee-friendly alternative if kneeling on tucked toes feels too sharp.",
        },
        "tags": ["plantar", "foot", "long", "base", "recovery"],
    },
    "thoracic_open_book": {
        "id": "thoracic_open_book",
        "name": "Side-Lying Thoracic Open Book",
        "target_area": "Upper Back / Posture",
        "bilateral": True,
        "sec_per_side": 35,
        "cue": "Lie on your side with top knee resting on the floor/roller. Exhale as you rotate top arm across into an open chest twist, following hand with your eyes.",
        "benefit": "Opens upper-back posture and ribcage breathing mechanics after hours of forward arm swing.",
        "alternative": {
            "name": "Quadruped Thread-the-Needle Thoracic Twist",
            "cue": "From all fours, slide one arm under your chest resting the shoulder gently, then sweep that arm open toward the ceiling on a slow exhale (6 reps/side).",
            "when_to_use": "Great floor alternative when side-lying space is tight.",
        },
        "tags": ["posture", "back", "recovery", "base", "long"],
    },
    "adductor_rockback": {
        "id": "adductor_rockback",
        "name": "Quadruped Adductor Rock-Backs",
        "target_area": "Groin / Adductors",
        "bilateral": True,
        "sec_per_side": 35,
        "cue": "From all fours, extend one leg out to the side with foot flat. Slowly rock hips back toward the rear heel while keeping a flat spine, then return forward.",
        "benefit": "Eases inner-thigh tightness after speedwork, wet/cambered roads, or lower-body strength sessions.",
        "alternative": {
            "name": "Standing Wide-Stance Lateral Lunge Hold",
            "cue": "Stand wide with toes pointing forward, sit hips back over one bent knee while keeping the opposite leg straight and foot flat for a smooth inner-thigh stretch.",
            "when_to_use": "Standing outdoor option that avoids kneeling on hard surfaces.",
        },
        "tags": ["groin", "hip", "strength", "speed", "downhill"],
    },
    "legs_up_breathing": {
        "id": "legs_up_breathing",
        "name": "Legs-Up-the-Wall Parasympathetic Reset",
        "target_area": "Full Lower Chain / Nervous System",
        "bilateral": False,
        "sec_per_side": 60,
        "cue": "Rest calves/heels gently against a wall, hands on belly, and breathe 4s inhale / 6s slow exhale to lower post-run heart rate and flush lower-leg fluid.",
        "benefit": "Promotes venous return and parasympathetic recovery after long runs, races, or high-strain days.",
        "alternative": {
            "name": "Calves-on-Chair (90/90) Constructive Rest Breathing",
            "cue": "Lie supine with lower legs resting on a chair or couch at 90° hip/knee angles, breathing 4s inhale / 6s exhale with jaw and shoulders soft.",
            "when_to_use": "More comfortable if hamstrings are too tight for straight legs up a wall.",
        },
        "tags": ["recovery", "long", "downhill", "post_race"],
    },
}

PRE_RUN_DYNAMIC_LIBRARY: List[dict] = [
    {
        "id": "dyn_leg_swings_fb",
        "name": "Forward / Back Leg Swings",
        "target_area": "Hamstrings / Hip Flexors",
        "bilateral": True,
        "sec_per_side": 30,
        "cue": "Hold a wall or post lightly; swing leg smoothly through a pain-free arc (12-15 reps/side) keeping core tall and pelvis steady.",
        "benefit": "Primes sagittal-plane hip extension and hamstring elasticity before starting your run.",
        "alternative": {
            "name": "Walking Hamstring Scoops (Toy Soldiers)",
            "cue": "Step forward with heel down and toes up, sweeping hands lightly past the shin as you hinge, alternating sides for 12-14 smooth steps.",
            "when_to_use": "Best when warming up outdoors with no wall or railing to hold.",
        },
    },
    {
        "id": "dyn_leg_swings_lat",
        "name": "Lateral (Side-to-Side) Leg Swings",
        "target_area": "Adductors / Glute Med",
        "bilateral": True,
        "sec_per_side": 25,
        "cue": "Face the wall, swing one leg smoothly across the body and out to the side (10-12 reps/side) without twisting the torso.",
        "benefit": "Activates lateral hip stabilizers for level pelvis control from kilometer 1.",
        "alternative": {
            "name": "Standing Side-to-Side Lateral Lunge Glides",
            "cue": "Take a wide stance and glide smoothly from left to right bending one knee while keeping the opposite leg straight and torso tall.",
            "when_to_use": "No-support outdoor alternative for waking up adductors and outer hips.",
        },
    },
    {
        "id": "dyn_ankle_rocks",
        "name": "Calf Raises & Ankle Mobility Rocks",
        "target_area": "Calves / Achilles / Ankles",
        "bilateral": False,
        "sec_per_side": 45,
        "cue": "Alternate 10 slow double-leg calf raises with 10 gentle heel-to-toe rocks to warm the Achilles tendon and plantar fascia.",
        "benefit": "Lubricates the ankle joint and loads the Achilles gently before pavement impact.",
        "alternative": {
            "name": "Heel-to-Toe Walks & Light Ankle Pogo Hops",
            "cue": "Walk 10 paces on heels (toes pulled up), 10 paces on balls of feet, then finish with 15 quick, low springy ankle bounces.",
            "when_to_use": "Great dynamic moving warmup before tempo, track, or race starts.",
        },
    },
    {
        "id": "dyn_worlds_greatest",
        "name": "World's Greatest Lunge + Rotation",
        "target_area": "Hips / Thoracic / Hamstrings",
        "bilateral": True,
        "sec_per_side": 35,
        "cue": "Step into a long runner's lunge, plant opposite hand, rotate inside arm skyward on an exhale, then gently straighten front leg for 2 seconds.",
        "benefit": "Warms hip flexors, glutes, hamstrings, and thoracic rotation in one fluid flow.",
        "alternative": {
            "name": "Standing Reverse Lunge + Overhead Twist",
            "cue": "Step back into a controlled lunge, reach both arms overhead, and gently rotate torso toward the front knee before stepping tall.",
            "when_to_use": "Keeps hands off wet, cold, or gritty pavement outdoors.",
        },
    },
    {
        "id": "dyn_glute_march",
        "name": "High-Knee March to Butt-Kick Transition",
        "target_area": "Glutes / Cadence / Quads",
        "bilateral": False,
        "sec_per_side": 45,
        "cue": "20s tall high-knee march with quick midfoot landings, then 25s relaxed butt kicks at ~175-180 spm rhythm.",
        "benefit": "Elevates heart rate gradually and cues quick, light running cadence.",
        "alternative": {
            "name": "Light A-Skips & Quick-Feet Cadence Taps",
            "cue": "Alternate 20s crisp, low-impact A-skips with 25s rapid midfoot cadence taps in place at ~180 spm.",
            "when_to_use": "Adds slightly more elastic spring before intervals or strides.",
        },
    },
    {
        "id": "dyn_glute_bridge",
        "name": "Single-Leg Glute Bridge March (Optional)",
        "target_area": "Glutes / Posterior Chain",
        "bilateral": False,
        "sec_per_side": 45,
        "cue": "Lift hips into a bridge, squeeze glutes, and alternate slow 2-second knee lifts without letting either hip drop.",
        "benefit": "Wakes up glute drive before hills, threshold intervals, or morning runs after sitting.",
        "alternative": {
            "name": "Standing Wall-Lean Glute Drive March",
            "cue": "Lean hands against a wall at ~45°, keep body straight, and drive alternating knees up while squeezing the standing glute at full extension.",
            "when_to_use": "Standing no-mat alternative right before heading out the door.",
        },
    },
]

_NIGGLE_RULES = [
    (("achilles", "soleus"), "soleus_wall", "Achilles / lower calf"),
    (("calf", "calves", "gastroc"), "gastroc_wall", "Calves"),
    (("hamstring", "hammy", "glute-ham"), "hamstring_active_floss", "Hamstrings"),
    (("quad", "quads", "patella", "knee"), "quad_couch_elevated", "Quads / knee"),
    (("itb", "it band", "outer knee", "glute", "piriformis"), "figure4_glute", "Glutes / outer hip (ITB)"),
    (("hip", "hip flexor", "psoas"), "couch_hip_flexor", "Hip flexors"),
    (("plantar", "arch", "heel", "foot", "feet"), "plantar_toe_stretch", "Feet / plantar fascia"),
    (("ankle", "shin", "tibialis"), "ankle_knee_wall", "Ankles / shins"),
    (("groin", "adductor"), "adductor_rockback", "Adductors / groin"),
]


_MOBILITY_IGNORE_BRACKETS = {
    "adaptrun", "treadmill", "indoor", "zwift", "garmin", "strava", "race",
    "warmup", "cooldown", "wu", "cd", "z1", "z2", "z3", "z4", "z5",
    "easy", "tempo", "threshold", "vo2", "vo2max", "long", "recovery", "hills",
}


def _extract_recent_niggles(
    activities: Optional[List[SanitizedActivity]],
    today: date,
    lookback_days: int = 7,
) -> List[dict]:
    """Scans recent 7-day bracketed niggle notes (and injury-flagged titles) using word boundaries."""
    cutoff = today - timedelta(days=lookback_days)
    bracket_re = re.compile(r"\[([^\]]+)\]")
    hits: List[dict] = []
    seen_ids = set()
    for a in (activities or []):
        if a.activity_date < cutoff:
            continue
        raw_name = a.name or ""
        if not raw_name:
            continue
        notes = [
            b.strip().lower()
            for b in bracket_re.findall(raw_name)
            if b.strip() and b.strip().lower() not in _MOBILITY_IGNORE_BRACKETS and not b.strip().lower().startswith("adaptrun")
        ]
        if a.injury_flag and not notes:
            notes = [raw_name.lower()]
        if not notes:
            continue
        search_txt = " ".join(notes)
        for keywords, stretch_id, area_label in _NIGGLE_RULES:
            if stretch_id in seen_ids:
                continue
            if any(re.search(rf"\b{re.escape(kw)}\b", search_txt) for kw in keywords):
                seen_ids.add(stretch_id)
                hits.append({
                    "stretch_id": stretch_id,
                    "area": area_label,
                    "source_date": a.activity_date.isoformat(),
                    "source_name": raw_name,
                })
    return hits


def compute_mobility_streak(completed_dates: Optional[List[str]], today: Optional[date] = None) -> dict:
    """Computes consecutive daily mobility streak and 7-day completion count."""
    ref = today or date.today()
    valid_dates = set()
    for d_str in (completed_dates or []):
        try:
            valid_dates.add(date.fromisoformat(str(d_str)[:10]))
        except ValueError:
            continue

    completed_today = ref in valid_dates
    # Streak counts consecutive days ending today (or yesterday if today not yet checked off)
    cursor = ref if completed_today else (ref - timedelta(days=1))
    streak = 0
    while cursor in valid_dates:
        streak += 1
        cursor -= timedelta(days=1)

    last_7 = sum(1 for offset in range(7) if (ref - timedelta(days=offset)) in valid_dates)
    return {
        "completed_today": completed_today,
        "streak_days": streak,
        "completed_last_7d": last_7,
        "total_completed": len(valid_dates),
        "recent_dates": sorted([d.isoformat() for d in valid_dates])[-14:],
    }


def _format_step(item: dict, scale: float = 1.0, why: Optional[str] = None, priority_flag: bool = False) -> dict:
    base_sec = int(round((int(item["sec_per_side"]) * scale) / 5.0) * 5)
    base_sec = max(20, min(90, base_sec))
    bilateral = bool(item.get("bilateral", False))
    total_sec = base_sec * 2 if bilateral else base_sec
    dur_label = f"{base_sec}s / side" if bilateral else f"{total_sec}s"
    return {
        "id": item["id"],
        "name": item["name"],
        "target_area": item["target_area"],
        "bilateral": bilateral,
        "sec_per_side": base_sec,
        "total_sec": total_sec,
        "duration_label": dur_label,
        "cue": item["cue"],
        "benefit": item["benefit"],
        "why": why or item["benefit"],
        "priority": bool(priority_flag),
        "alternative": dict(item["alternative"]) if isinstance(item.get("alternative"), dict) else None,
    }


FOCUS_AREA_PRESETS: Dict[str, dict] = {
    "calves": {
        "title": "Calves & Achilles Relief",
        "badge": "CALVES / ACHILLES",
        "rationale": "Targeted soleus, gastrocnemius, Achilles, and ankle-dorsiflexion decompression.",
        "ordered_ids": [
            "soleus_wall", "gastroc_wall", "ankle_knee_wall", "plantar_toe_stretch",
            "hamstring_active_floss", "couch_hip_flexor", "figure4_glute", "legs_up_breathing",
        ],
    },
    "hips_quads": {
        "title": "Hip Flexors & Quads Release",
        "badge": "HIPS / QUADS",
        "rationale": "Targeted hip-flexor, eccentric quad, and anterior pelvic decompression.",
        "ordered_ids": [
            "couch_hip_flexor", "quad_couch_elevated", "hip_90_90", "adductor_rockback",
            "figure4_glute", "thoracic_open_book", "soleus_wall", "legs_up_breathing",
        ],
    },
    "hamstrings": {
        "title": "Hamstrings & Posterior Chain",
        "badge": "HAMSTRINGS",
        "rationale": "Targeted hamstring flossing, glute release, and lower-leg posterior-chain decompression.",
        "ordered_ids": [
            "hamstring_active_floss", "figure4_glute", "gastroc_wall", "soleus_wall",
            "couch_hip_flexor", "adductor_rockback", "hip_90_90", "legs_up_breathing",
        ],
    },
    "glutes_itb": {
        "title": "Glutes, Outer Hip & ITB",
        "badge": "GLUTES / ITB",
        "rationale": "Targeted deep glute, piriformis, hip-capsule rotation, and outer-hip release.",
        "ordered_ids": [
            "figure4_glute", "hip_90_90", "couch_hip_flexor", "adductor_rockback",
            "quad_couch_elevated", "hamstring_active_floss", "thoracic_open_book", "legs_up_breathing",
        ],
    },
    "feet_ankles": {
        "title": "Feet, Plantar Fascia & Ankles",
        "badge": "FEET / ANKLES",
        "rationale": "Targeted plantar fascia, toe extension, ankle mobility, and lower-calf release.",
        "ordered_ids": [
            "plantar_toe_stretch", "ankle_knee_wall", "soleus_wall", "gastroc_wall",
            "hamstring_active_floss", "figure4_glute", "couch_hip_flexor", "legs_up_breathing",
        ],
    },
}


def get_mobility_library(mode: str = "post_run") -> List[dict]:
    """Returns all formatted drills in the Post-Run or Pre-Run library for the Add/Swap picker."""
    mode_norm = "pre_run" if str(mode or "").strip().lower() in ("pre_run", "pre", "warmup", "dynamic") else "post_run"
    if mode_norm == "pre_run":
        return [_format_step(it, scale=1.0, why=it["benefit"]) for it in PRE_RUN_DYNAMIC_LIBRARY]
    return [_format_step(it, scale=1.0, why=it["benefit"]) for it in POST_RUN_LIBRARY.values()]


def build_daily_mobility_plan(
    adaptation: Optional[dict],
    today_metrics: Optional[dict] = None,
    activities: Optional[List[SanitizedActivity]] = None,
    mode: str = "post_run",
    target_minutes: int = 8,
    completed_dates: Optional[List[str]] = None,
    today: Optional[date] = None,
    focus_area: str = "auto",
) -> dict:
    """
    Builds a 5-10 minute long-distance running mobility & stretching plan adapted to
    today's workout archetype, downhill/vertical load, heavy strength yesterday, and logged niggles.
    """
    ref_day = today or date.today()
    mode_norm = "pre_run" if str(mode or "").strip().lower() in ("pre_run", "pre", "warmup", "dynamic") else "post_run"
    focus_raw = str(focus_area or "auto").strip().lower()
    focus_norm = focus_raw if focus_raw in FOCUS_AREA_PRESETS else "auto"
    tgt_min = max(5, min(10, int(target_minutes or 8)))

    ad = adaptation or {}
    m = today_metrics or {}
    wtype = str(ad.get("adapted_type") or ad.get("planned_type") or "EASY_AEROBIC").upper()
    if wtype == "COMPLETED_RUN" and ad.get("locked_prescription"):
        wtype = str(ad["locked_prescription"].get("workout_type") or "EASY_AEROBIC").upper()
    status = str(ad.get("status") or "AS_PLANNED").upper()
    loss_7d = float(m.get("loss_7d_m") or 0.0)
    prior_wk_loss = float(m.get("prior_wk_loss_m") or 0.0)
    loss_elevated = is_loss_ramp_exceeded(m)
    vert_7d = float(m.get("vert_7d_m") or 0.0)
    vert_elevated = is_vert_ramp_exceeded(m)
    heavy_str = bool(m.get("heavy_strength_yesterday", False))
    rtr_active = bool((ad.get("rtr_gate") or {}).get("active") or m.get("rtr_gate_active", False))
    post_race = bool((ad.get("post_race_gate") or {}).get("active") or m.get("post_race_recovery_active", False))
    soreness = m.get("soreness")

    niggle_hits = _extract_recent_niggles(activities, ref_day, lookback_days=7)
    streak = compute_mobility_streak(completed_dates, today=ref_day)

    if mode_norm == "pre_run":
        # Dynamic 5-minute activation (never static deep stretching right before running)
        use_all = tgt_min >= 7 or wtype in ("THRESHOLD", "VO2MAX", "HILL_REPS", "SUSTAINED_CLIMB", "RACE_EXECUTION")
        raw_list = PRE_RUN_DYNAMIC_LIBRARY if use_all else PRE_RUN_DYNAMIC_LIBRARY[:5]
        scale = 1.0 if tgt_min <= 6 else 1.15
        items = [
            _format_step(it, scale=scale, why="Dynamic movement prep — boosts blood flow & stride mechanics without reducing tendon stiffness.")
            for it in raw_list
        ]
        total_sec = sum(x["total_sec"] for x in items)
        return {
            "date": ref_day.isoformat(),
            "mode": "pre_run",
            "mode_label": "Pre-Run Dynamic Activation",
            "focus_title": "Dynamic Runner Warmup (Zero Static Holds)",
            "focus_badge": "PRE-RUN",
            "focus_area": "auto",
            "rationale": "Dynamic leg swings, ankle rocks, and hip openers prime running economy and tendon elasticity before you start.",
            "target_minutes": tgt_min,
            "estimated_total_sec": total_sec,
            "estimated_total_min": round(total_sec / 60.0, 1),
            "workout_context": wtype,
            "niggle_alerts": niggle_hits,
            "safety_note": "Keep swings controlled and rhythmic — save longer static holds for after your run or evening recovery.",
            "stretches": items,
            "streak": streak,
        }

    # Post-Run / Daily Recovery Mobility (5, 8, or 10 minutes)
    if focus_norm in FOCUS_AREA_PRESETS:
        preset = FOCUS_AREA_PRESETS[focus_norm]
        focus_title = preset["title"]
        focus_badge = preset["badge"]
        rationale = preset["rationale"]
        ordered_ids = list(preset["ordered_ids"])
    elif post_race or rtr_active or status in ("REST_OVERRIDE", "POST_RACE_RECOVERY", "RETURN_TO_RUN_GATE") or wtype == "REST":
        focus_title = "Gentle Recovery & Parasympathetic Reset"
        focus_badge = "RECOVERY"
        rationale = "Gentle, low-tension holds plus venous flush to restore joint range without loading recovering tissue."
        ordered_ids = [
            "figure4_glute", "couch_hip_flexor", "soleus_wall", "hip_90_90",
            "thoracic_open_book", "plantar_toe_stretch", "legs_up_breathing", "hamstring_active_floss",
        ]
    elif wtype in ("DOWNHILL_CONDITIONING", "B2B_FATIGUE_RUN", "LONG_RUN", "RACE_PACE_LONG", "RACE_EXECUTION") or loss_elevated:
        focus_title = "Long-Run & Eccentric Quad / Calf Decompression"
        focus_badge = "LONG / ECCENTRIC"
        rationale = (
            f"Tailored for {wtype.replace('_', ' ').title()}"
            + (f" and elevated 7d descent ({loss_7d:.0f}m vs {prior_wk_loss:.0f}m/wk prior avg)" if loss_elevated else "")
            + ": targets quads, hip flexors, outer hips, soleus, and plantar fascia."
        )
        ordered_ids = [
            "quad_couch_elevated", "couch_hip_flexor", "soleus_wall", "figure4_glute",
            "hip_90_90", "hamstring_active_floss", "plantar_toe_stretch", "legs_up_breathing",
        ]
    elif wtype in ("THRESHOLD", "VO2MAX", "HILL_REPS", "SUSTAINED_CLIMB", "TEMPO_Z3") or vert_elevated or vert_7d >= 600.0:
        focus_title = "Speedwork & Climbing Posterior-Chain Release"
        focus_badge = "QUALITY / HILLS"
        rationale = (
            f"Tailored for {wtype.replace('_', ' ').title()}: releases high-tension calves, Achilles, hamstrings, "
            "hip flexors, and ankle dorsiflexion after fast turnover or climbing."
        )
        ordered_ids = [
            "soleus_wall", "gastroc_wall", "hamstring_active_floss", "couch_hip_flexor",
            "ankle_knee_wall", "figure4_glute", "adductor_rockback", "thoracic_open_book",
        ]
    else:
        focus_title = "Daily Long-Distance Runner Maintenance"
        focus_badge = "DAILY BASE"
        rationale = "Balanced 5-10 minute maintenance covering the 6 highest-leverage mobility zones for distance runners."
        ordered_ids = [
            "soleus_wall", "couch_hip_flexor", "figure4_glute", "hamstring_active_floss",
            "hip_90_90", "plantar_toe_stretch", "thoracic_open_book", "ankle_knee_wall",
        ]

    if heavy_str:
        rationale += " Heavy lower-body strength yesterday detected — prioritizing quad/adductor/hip decompression."
        for sid in ("quad_couch_elevated", "adductor_rockback"):
            if sid in ordered_ids:
                ordered_ids.remove(sid)
            ordered_ids.insert(1, sid)

    # Pin any logged niggle-matched stretches to the top
    priority_ids = set()
    niggle_why: Dict[str, str] = {}
    for nh in reversed(niggle_hits):
        sid = nh["stretch_id"]
        if sid in POST_RUN_LIBRARY:
            if sid in ordered_ids:
                ordered_ids.remove(sid)
            ordered_ids.insert(0, sid)
            priority_ids.add(sid)
            niggle_why[sid] = f"Prioritized from your recent note ({nh['source_date']}: {nh['area']}) — keep tension gentle, zero sharp pain."

    if soreness is not None and int(soreness) >= 3 and "legs_up_breathing" in POST_RUN_LIBRARY:
        if "legs_up_breathing" not in ordered_ids[:6]:
            ordered_ids.insert(4, "legs_up_breathing")

    # Fit selected count & hold duration cleanly to requested 5 / 8 / 10 minute budget
    if tgt_min <= 5:
        n_items, scale = 4, 0.85
    elif tgt_min <= 8:
        n_items, scale = 6, 0.95
    else:
        n_items, scale = 8, 1.00

    chosen_ids = ordered_ids[:n_items]
    items = []
    for sid in chosen_ids:
        raw = POST_RUN_LIBRARY[sid]
        items.append(_format_step(
            raw,
            scale=scale,
            why=niggle_why.get(sid) or raw["benefit"],
            priority_flag=(sid in priority_ids),
        ))

    total_sec = sum(x["total_sec"] for x in items)
    return {
        "date": ref_day.isoformat(),
        "mode": "post_run",
        "mode_label": "Post-Run / Daily Recovery Mobility",
        "focus_title": focus_title,
        "focus_badge": focus_badge,
        "focus_area": focus_norm,
        "rationale": rationale,
        "target_minutes": tgt_min,
        "estimated_total_sec": total_sec,
        "estimated_total_min": round(total_sec / 60.0, 1),
        "workout_context": wtype,
        "niggle_alerts": niggle_hits,
        "safety_note": "Hold at mild, comfortable tension (4-5/10) while breathing slowly — never bounce or push into sharp joint/tendon pain.",
        "stretches": items,
        "streak": streak,
    }


STRENGTH_EXERCISES: Dict[str, dict] = {
    "sl_rdl": {
        "id": "sl_rdl",
        "name": "Single-Leg Romanian Deadlift (Dumbbell / Bodyweight)",
        "target_area": "Hamstrings / Glutes / Balance",
        "sets_build": "3 × 8 / side",
        "sets_taper": "2 × 6 / side",
        "cue": "Hinge cleanly at the hips with a soft standing knee, keep hips square to the floor, and drive up by squeezing the glute.",
        "benefit": "Builds posterior-chain tendon resilience and single-leg stability for late-race economy.",
    },
    "split_squat": {
        "id": "split_squat",
        "name": "Rear-Foot Elevated (Bulgarian) Split Squat",
        "target_area": "Quads / Glutes / Eccentric Control",
        "sets_build": "3 × 8 / side",
        "sets_taper": "2 × 6 / side",
        "cue": "Lower slowly (3s eccentric) keeping front knee tracking over 2nd toe, torso upright, and drive smoothly out of the bottom.",
        "benefit": "Directly protects quads against eccentric breakdown on marathon and hilly ultra descents.",
    },
    "soleus_calf_raise": {
        "id": "soleus_calf_raise",
        "name": "Seated / Bent-Knee Soleus Calf Raise",
        "target_area": "Soleus / Achilles Tendon",
        "sets_build": "3 × 12 / side",
        "sets_taper": "2 × 10 / side",
        "cue": "Keep knee bent ~30° throughout, rise onto big-toe mound, pause 1s at top, and lower for a controlled 3s count.",
        "benefit": "Strengthens the primary propulsion muscle of distance running and shields the Achilles tendon.",
    },
    "copenhagen_adductor": {
        "id": "copenhagen_adductor",
        "name": "Short-Lever Copenhagen Adductor Plank",
        "target_area": "Adductors / Pelvis",
        "sets_build": "2 × 25s / side",
        "sets_taper": "2 × 15s / side",
        "cue": "Rest top knee on a low bench, lift hips into a straight line, and hold steady without sagging the pelvis.",
        "benefit": "Stabilizes pelvic drop and groin loading across high-mileage road and trail blocks.",
    },
    "tibialis_raise": {
        "id": "tibialis_raise",
        "name": "Wall Tibialis Anterior Raises",
        "target_area": "Shins / Anterior Lower Leg",
        "sets_build": "2 × 20 reps",
        "sets_taper": "2 × 12 reps",
        "cue": "Lean hips against a wall with heels 30-40 cm out; pull toes maximally toward shins and lower slowly.",
        "benefit": "Protects shins and foot-strike control during high volume and downhill running.",
    },
    "step_down": {
        "id": "step_down",
        "name": "Controlled Eccentric Step-Down",
        "target_area": "Quads / Knee Tracking / Glute Med",
        "sets_build": "3 × 10 / side",
        "sets_taper": "2 × 6 / side",
        "cue": "Stand on a 15-20 cm step, tap opposite heel lightly to floor over 3 seconds while keeping knee aligned over toes.",
        "benefit": "Specific eccentric prehab for downhill marathons, Two Oceans, and Comrades Down.",
    },
    "hip_airplane": {
        "id": "hip_airplane",
        "name": "Supported Single-Leg Hip Hinge & Clamshell Band",
        "target_area": "Glute Medius / ITB Stability",
        "sets_build": "2 × 12 / side",
        "sets_taper": "2 × 8 / side",
        "cue": "Keep pelvis level and drive slow, controlled abduction against a light mini-band without rolling the hip back.",
        "benefit": "Reinforces lateral hip stability to prevent late-run knee valgus and ITB flare-ups.",
    },
    "dead_bug": {
        "id": "dead_bug",
        "name": "Slow-Tempo Dead Bug Core Bracing",
        "target_area": "Core / Running Posture",
        "sets_build": "2 × 10 / side",
        "sets_taper": "2 × 8 / side",
        "cue": "Press lower back gently into the floor while extending opposite arm and leg on a slow exhale.",
        "benefit": "Maintains efficient trunk posture when fatigue sets in past 30 km.",
    },
}


def build_strength_prehab_plan(
    macrocycle_phase: str = "Build",
    day_constraints: Optional[dict] = None,
    course_profile: str = "FLAT",
    today_metrics: Optional[dict] = None,
    activities: Optional[List[SanitizedActivity]] = None,
    completed_dates: Optional[List[str]] = None,
    today: Optional[date] = None,
    date_overrides: Optional[dict] = None,
    adaptation: Optional[dict] = None,
) -> dict:
    """
    Phase-aware 15-20 min Runner Strength & Prehab Companion (v5.8.0).
    - Auto-schedules recommended lift days on Hard/Speedwork days ("keep hard days hard") or >=48h
      before pinned Speedwork / Long Run days so strength never triggers next-day interference.
    - Scales sets/frequency automatically across Base/Build/Peak (2x/wk), Taper (1x/wk maintenance),
      and Recovery/Race Week (0x/wk / core & prehab only).
    """
    ref_day = today or date.today()
    phase_l = (macrocycle_phase or "Build").lower()
    is_taper = "taper" in phase_l
    is_race_wk = "race week" in phase_l
    is_recovery = "recovery" in phase_l or "deload" in phase_l
    m = today_metrics or {}
    rtr_or_injured = bool(m.get("rtr_gate_active")) or str(m.get("state_tag", "NORMAL")).upper() in ("INJURY", "ILLNESS")

    # Determine optimal lift days of week (0=Mon..6=Sun)
    dow_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    dc = day_constraints or {}
    role_of = lambda d: str((dc.get(str(d)) or {}).get("role", "AUTO")).upper()

    # Best lift days: (1) afternoon of PIN_SPEEDWORK ("keep hard days hard") provided tomorrow isn't pinned hard/long,
    # (2) any available non-Long-Run day whose NEXT day is NOT PIN_SPEEDWORK and NOT PIN_LONG_RUN.
    recommended_dows: List[int] = []
    for d in range(7):
        nxt = (d + 1) % 7
        if role_of(d) == "PIN_SPEEDWORK" and role_of(nxt) not in ("PIN_SPEEDWORK", "PIN_LONG_RUN"):
            recommended_dows.append(d)
    for d in range(7):
        if d in recommended_dows:
            continue
        if role_of(d) in ("PIN_LONG_RUN", "UNAVAILABLE"):
            continue
        nxt = (d + 1) % 7
        if role_of(nxt) in ("PIN_SPEEDWORK", "PIN_LONG_RUN"):
            continue
        # Space at least 2 days from existing recommended lift day
        if any(min((d - ex) % 7, (ex - d) % 7) < 2 for ex in recommended_dows):
            continue
        recommended_dows.append(d)

    if is_race_wk or rtr_or_injured:
        target_sessions_wk = 0
        chosen_dows: List[int] = []
        lift_days = []
        phase_label = "Race Week / Medical Hold — Skip Heavy Lower-Body Lifting"
        est_min = 10
        chosen_ids = ["dead_bug", "hip_airplane", "tibialis_raise"]
        use_taper_sets = True
    elif is_taper:
        target_sessions_wk = 1
        chosen_dows = sorted(recommended_dows[:1])
        lift_days = [dow_names[d] for d in chosen_dows]
        phase_label = "Taper Maintenance (1×/wk • Light Neural Activation)"
        est_min = 12
        chosen_ids = ["soleus_calf_raise", "sl_rdl", "dead_bug", "hip_airplane"]
        use_taper_sets = True
    elif is_recovery:
        target_sessions_wk = 1
        chosen_dows = sorted(recommended_dows[:1])
        lift_days = [dow_names[d] for d in chosen_dows]
        phase_label = "Deload / Recovery Prehab (1×/wk • Low Fatigue)"
        est_min = 15
        chosen_ids = ["soleus_calf_raise", "hip_airplane", "tibialis_raise", "dead_bug", "copenhagen_adductor"]
        use_taper_sets = True
    else:
        target_sessions_wk = 2
        chosen_dows = sorted(recommended_dows[:2])
        lift_days = [dow_names[d] for d in chosen_dows]
        c_prof = str(course_profile or "FLAT").upper()
        if c_prof in ("DOWNHILL", "UNDULATING"):
            phase_label = "Build / Peak Eccentric Quad & Tendon Armor (2×/wk)"
            chosen_ids = ["split_squat", "step_down", "soleus_calf_raise", "sl_rdl", "tibialis_raise", "copenhagen_adductor"]
        else:
            phase_label = "Build / Peak Runner Strength & Tendon Resilience (2×/wk)"
            chosen_ids = ["sl_rdl", "split_squat", "soleus_calf_raise", "copenhagen_adductor", "hip_airplane", "dead_bug"]
        est_min = 18
        use_taper_sets = False

    # Check if today is a recommended lift day (honoring ad-hoc date_overrides, readiness REST_OVERRIDE, soreness, and niggles)
    today_dow = ref_day.weekday()
    ov_map = date_overrides if isinstance(date_overrides, dict) else {}

    def _role_for_date(target_d: date) -> str:
        ov = ov_map.get(target_d.isoformat())
        if isinstance(ov, dict) and ov.get("role"):
            return str(ov["role"]).upper()
        return role_of(target_d.weekday())

    today_role = _role_for_date(ref_day)
    tomorrow_role = _role_for_date(ref_day + timedelta(days=1))
    ad_status = str((adaptation or {}).get("status") or "").upper()
    soreness_val = m.get("soreness")
    high_soreness = soreness_val is not None and int(soreness_val) >= 3
    high_eccentric_strain = is_loss_ramp_exceeded(m)

    # Detect recent [niggle] notes from last 14 days to prioritize targeted prehab exercise
    recent_niggle_tokens: List[str] = []
    if activities:
        cutoff_niggle = ref_day - timedelta(days=14)
        for act in activities:
            if getattr(act, "activity_date", None) and act.activity_date >= cutoff_niggle:
                nm = str(getattr(act, "name", "") or "").lower()
                if "[" in nm and "]" in nm:
                    recent_niggle_tokens.append(nm)
    niggle_blob = " ".join(recent_niggle_tokens)
    niggle_priority = None
    if any(k in niggle_blob for k in ("calf", "achilles", "soleus")):
        niggle_priority = "soleus_calf_raise"
    elif any(k in niggle_blob for k in ("knee", "quad", "patella", "itb")):
        niggle_priority = "step_down"
    elif any(k in niggle_blob for k in ("hamstring", "glute", "hip")):
        niggle_priority = "sl_rdl"
    elif any(k in niggle_blob for k in ("shin", "ankle", "foot", "plantar")):
        niggle_priority = "tibialis_raise"
    if niggle_priority and niggle_priority in STRENGTH_EXERCISES:
        chosen_ids = [niggle_priority] + [cid for cid in chosen_ids if cid != niggle_priority]
        chosen_ids = chosen_ids[:6]

    lift_safe_today = (today_dow in chosen_dows) and target_sessions_wk > 0 and today_role not in ("UNAVAILABLE", "PIN_LONG_RUN")
    if ad_status == "REST_OVERRIDE" or high_soreness:
        why_pause = "REST_OVERRIDE active" if ad_status == "REST_OVERRIDE" else f"elevated soreness ({soreness_val}/4)"
        today_timing_note = f"Pause heavy lower-body lifting today ({why_pause}) — stick to gentle mobility/core only."
        lift_safe_today = False
    elif today_role == "UNAVAILABLE":
        today_timing_note = "Today is marked UNAVAILABLE (schedule override) — shift strength to your next open lift day."
        lift_safe_today = False
    elif tomorrow_role in ("PIN_SPEEDWORK", "PIN_LONG_RUN"):
        today_timing_note = f"Avoid heavy legs today — tomorrow is pinned ({tomorrow_role.replace('PIN_', '')}). Keep core/prehab light."
        lift_safe_today = False
    elif high_eccentric_strain:
        today_timing_note = "Downhill eccentric load is elevated (Loss ACWR >= 1.45) — skip heavy squats/lunges today and favor isometric tendon work."
        lift_safe_today = False
    elif target_sessions_wk == 0:
        today_timing_note = "Heavy lower-body strength paused during Race Week / medical recovery."
    elif lift_safe_today:
        today_timing_note = f"Great day to lift ({dow_names[today_dow]}): pair 4–6h after your run ('keep hard days hard') so easy days stay truly easy."
    else:
        today_timing_note = f"Best lift days this week: {', '.join(lift_days) or 'Flexible'} (protects 48h recovery before quality & long runs)."

    # Count strength sessions completed in the current Mon–Sun week (manual check-ins OR synced WeightTraining)
    wk_mon = ref_day - timedelta(days=ref_day.weekday())
    valid_manual = set()
    for d_str in (completed_dates or []):
        try:
            valid_manual.add(date.fromisoformat(str(d_str)[:10]))
        except ValueError:
            continue
    synced_str_days = {
        a.activity_date for a in (activities or [])
        if a.activity_date >= wk_mon and a.activity_date <= ref_day and a.is_lower_body_strength
    }
    this_week_days = {d for d in valid_manual if wk_mon <= d <= ref_day} | synced_str_days
    completed_today = (ref_day in valid_manual) or (ref_day in synced_str_days)

    exercises = []
    for eid in chosen_ids:
        ex = STRENGTH_EXERCISES[eid]
        exercises.append({
            "id": ex["id"],
            "name": ex["name"],
            "target_area": ex["target_area"],
            "prescription": ex["sets_taper"] if use_taper_sets else ex["sets_build"],
            "cue": ex["cue"],
            "benefit": ex["benefit"],
        })

    return {
        "date": ref_day.isoformat(),
        "macrocycle_phase": macrocycle_phase,
        "phase_label": phase_label,
        "target_sessions_per_week": target_sessions_wk,
        "completed_this_week": len(this_week_days),
        "completed_today": completed_today,
        "recommended_days": lift_days,
        "lift_safe_today": lift_safe_today,
        "timing_note": today_timing_note,
        "estimated_minutes": est_min,
        "exercises": exercises,
    }
