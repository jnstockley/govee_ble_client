"""Device-specific profiles backed by captures and supplied-device checks.

Verification limits vary by operation and firmware; see docs/PROJECT_STATUS.md.
H5179/H7126 are stateless profiles; H7102Client owns an encrypted notification
session and merges state only when the app calls receive().
"""

from .h702a import (
    H702ABulbState,
    H702AClient,
    H702AProfile,
    H702ASleepSettings,
    H702AState,
    H702ATimerSlot,
    H702AWakeSettings,
)
from .h702a_diy_cloud import (
    H702ACloudDiyScene,
    H702ADiySyncError,
    fetch_h702a_diy_scenes,
)
from .h702a_effects import (
    H702ADiyEffect,
    H702AMusicMode,
    H702AScene,
    parse_h702a_scenes,
)
from .h5179 import H5179Notification, H5179Profile
from .h7102 import (
    H7102Client,
    H7102CustomSchedule,
    H7102CustomSegment,
    H7102Notification,
    H7102Profile,
    H7102State,
    H7102WorkMode,
)
from .h7126 import (
    H7126CustomSchedule,
    H7126CustomSegment,
    H7126Mode,
    H7126Notification,
    H7126Profile,
)

__all__ = [
    "H702ABulbState",
    "H702AClient",
    "H702ACloudDiyScene",
    "H702ADiyEffect",
    "H702ADiySyncError",
    "H702AMusicMode",
    "H702AProfile",
    "H702AScene",
    "H702ASleepSettings",
    "H702AState",
    "H702ATimerSlot",
    "H702AWakeSettings",
    "H5179Notification",
    "H5179Profile",
    "H7102Client",
    "H7102CustomSchedule",
    "H7102CustomSegment",
    "H7102Notification",
    "H7102Profile",
    "H7102State",
    "H7102WorkMode",
    "H7126CustomSchedule",
    "H7126CustomSegment",
    "H7126Mode",
    "H7126Notification",
    "H7126Profile",
    "fetch_h702a_diy_scenes",
    "parse_h702a_scenes",
]
