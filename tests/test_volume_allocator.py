"""The single-run cap scales with risk tolerance."""


from backend.config import EngineConfig, VALID_RISK_TOLERANCES
from backend.selector import effective_single_session_cap_km


def test_effective_single_session_cap_scales_with_risk_tolerance():
    caps = [
        effective_single_session_cap_km(20.0, EngineConfig(risk_tolerance=rt))
        for rt in VALID_RISK_TOLERANCES
    ]
    assert caps == sorted(caps) and len(set(caps)) == 5
    # Exact 1.15x preserved at NORMAL
    assert effective_single_session_cap_km(20.0, EngineConfig(risk_tolerance="NORMAL")) == 23.0
    # Floor preserved
    assert effective_single_session_cap_km(5.0, EngineConfig(risk_tolerance="VERY_LOW")) == 10.0


