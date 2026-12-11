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
# Automatic mode corrects at most this many new glitches per scan; more at once
# point to a sensor problem a person should look at first.
MAX_AUTO_FIXES = 3
# How long to wait for the recorder to show a correction before calling it unverified.
VERIFY_TIMEOUT_S = 30
# All energy statistics are read and corrected in this unit.
ENERGY_UNIT = "kWh"

SERVICE_SCAN = "scan"
SERVICE_FIX = "fix"
SERVICE_UNDO = "undo"
SERVICE_IGNORE = "ignore"
ATTR_ISSUE_ID = "issue_id"
ATTR_FULL = "full"

NOTIFICATION_ID = "statistics_guard"

# A rebuild writes hundreds of rows; give the recorder longer to show them.
REBUILD_VERIFY_TIMEOUT_S = 120
SERVICE_REBUILD = "rebuild"
ATTR_STATISTIC_ID = "statistic_id"
ATTR_ANCHOR = "anchor"
ATTR_PREVIEW_ID = "preview_id"
REBUILD_NOTIFICATION_ID = "statistics_guard_rebuild"
