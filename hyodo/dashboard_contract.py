"""Wire identifiers shared by the dashboard evidence producer and its readers."""

from enum import Enum

EVIDENCE_SCHEMA_VERSION = "hyodo.dashboard-evidence/v2"


class GateStatus(str, Enum):
    """Enumerate the possible outcomes for an individual verification gate."""

    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"
    UNSUPPORTED = "UNSUPPORTED"
    UNOBSERVED_TOOL_UNAVAILABLE = "UNOBSERVED_TOOL_UNAVAILABLE"
