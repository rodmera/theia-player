"""Public facade re-exporting all Roon-inspired modal screens and shared helpers."""

from __future__ import annotations

from theiaplayer.roon_modals_browse import (
    AlbumTagsModal,
    CreditsExplorerModal,
    FocusModal,
)
from theiaplayer.roon_modals_info import (
    ListeningStatsModal,
    SignalPathModal,
    SpotlightModal,
    _bar,
    _dedupe,
    _fmt,
    _norm_stat,
)

__all__ = [
    "SpotlightModal",
    "ListeningStatsModal",
    "SignalPathModal",
    "FocusModal",
    "CreditsExplorerModal",
    "AlbumTagsModal",
    "_fmt",
    "_dedupe",
    "_norm_stat",
    "_bar",
]
