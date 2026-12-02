"""Deprecated: this SDK is now `entrove`. Import from `entrove` instead; this alias will be removed in a later release.

Every name from `entrove` is here too, and the pre-rename names (`Rhyme`, `AsyncRhyme`, `RhymeClient`,
`AsyncRhymeClient`, `RhymeError`) are the same objects as their `Entrove` counterparts, so `isinstance` checks and
`except RhymeError` keep working.
"""

import warnings

import entrove
from entrove import *  # noqa: F403
from entrove import AsyncEntrove as AsyncRhyme
from entrove import AsyncEntroveClient as AsyncRhymeClient
from entrove import Entrove as Rhyme
from entrove import EntroveClient as RhymeClient
from entrove import EntroveError as RhymeError

warnings.warn(
    "The `rhyme` package is now `entrove`: import from `entrove` (Rhyme → Entrove, RhymeError → EntroveError)",
    DeprecationWarning,
    stacklevel=2,
)

__all__ = ["AsyncRhyme", "AsyncRhymeClient", "Rhyme", "RhymeClient", "RhymeError"]
__all__ += entrove.__all__
