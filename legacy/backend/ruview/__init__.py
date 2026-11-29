"""RuView Windows-RSSI sensing package (PC-only, netsh, no simulation).

Faithful Python port of the RuView crate `wifi-densepose-wifiscan`, which is
what RuView runs with `--source wifi` on Windows: a multi-BSSID pseudo-CSI
pipeline that produces presence, motion, breathing, posture and signal-quality
readings, plus the 20x20 signal field and 20x4x20 presence cartography maps.
"""

from .pipeline import (
    EnhancedSensingResult,
    MotionLevel,
    PostureClass,
    Verdict,
    WindowsWifiPipeline,
    generate_cartography,
    generate_signal_field,
)
from .registry import BssidRegistry
from .service import RuViewService, get_service, start_service

__all__ = [
    "EnhancedSensingResult",
    "MotionLevel",
    "PostureClass",
    "Verdict",
    "WindowsWifiPipeline",
    "generate_cartography",
    "generate_signal_field",
    "BssidRegistry",
    "RuViewService",
    "get_service",
    "start_service",
]
