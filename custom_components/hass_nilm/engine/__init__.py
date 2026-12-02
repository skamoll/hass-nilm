"""Pure-Python Non-Intrusive Load Monitoring (NILM) engine with zero HA dependencies."""

from .detectors import (
    BaseApplianceDetector,
    CyclingDetector,
    MultiphaseDetector,
    StepDetector,
    build_detector,
    match_program_fingerprint,
)
from .engine import NilmLineEngine
from .filters import MedianFilter
from .known_loads import KnownLoad, known_load_power, parse_known_loads
from .models import (
    UNKNOWN_PROGRAM,
    ApplianceProfile,
    ApplianceStatus,
    Archetype,
    CompletedCycle,
    LineFrame,
    LineSample,
    PhaseSpec,
    ProgramFingerprint,
    SourceLineConfig,
    SubmeterReading,
)
from .replay import ReferenceCheck, ReplayReport, ReplayRun, reference_check, replay_line
from .residual import ResidualResult, ResidualTracker
from .scanner import CycleCluster, ScanReport, StepCluster, scan_power_series

__all__ = [
    "known_load_power",
    "parse_known_loads",
    "UNKNOWN_PROGRAM",
    "ApplianceProfile",
    "ApplianceStatus",
    "Archetype",
    "BaseApplianceDetector",
    "CompletedCycle",
    "CycleCluster",
    "CyclingDetector",
    "KnownLoad",
    "LineFrame",
    "LineSample",
    "MedianFilter",
    "MultiphaseDetector",
    "NilmLineEngine",
    "PhaseSpec",
    "ProgramFingerprint",
    "ReferenceCheck",
    "ReplayReport",
    "ReplayRun",
    "ResidualResult",
    "ResidualTracker",
    "ScanReport",
    "SourceLineConfig",
    "StepCluster",
    "StepDetector",
    "SubmeterReading",
    "build_detector",
    "match_program_fingerprint",
    "reference_check",
    "replay_line",
    "scan_power_series",
]
