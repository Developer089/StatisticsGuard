"""Constants for Statistics Guard."""

DOMAIN = "statistics_guard"

CONF_MODE = "mode"
CONF_MAX_POWER_KW = "max_power_kw"
CONF_SCAN_INTERVAL_HOURS = "scan_interval_hours"
CONF_ENTITIES = "entities"

MODE_MANUAL = "manual"
MODE_AUTO = "auto"

DEFAULT_MODE = MODE_MANUAL
DEFAULT_MAX_POWER_KW = 100.0
DEFAULT_SCAN_INTERVAL_HOURS = 1

# A regular scan looks this far back; the very first scan covers the whole history.
LOOKBACK_DAYS = 3
# All energy statistics are read and corrected in this unit.
ENERGY_UNIT = "kWh"

SERVICE_SCAN = "scan"
SERVICE_FIX = "fix"
SERVICE_UNDO = "undo"
SERVICE_IGNORE = "ignore"
ATTR_ISSUE_ID = "issue_id"
ATTR_FULL = "full"

NOTIFICATION_ID = "statistics_guard"
