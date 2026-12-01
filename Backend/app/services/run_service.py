"""Canonical pipeline stage definitions shared by runtime and seed utilities."""

STAGE_DEFS = [
    ("discover", "Discover", 1),
    ("assess", "Assess", 2),
    ("generate", "Generate", 3),
    ("build", "Build", 4),
    ("refresh", "Refresh", 5),
    ("compare", "Compare", 6),
    ("replay", "Replay", 7),
    ("detect", "Detect", 8),
    ("repair", "Repair", 9),
    ("retest", "Retest", 10),
    ("certify", "Certify", 11),
]