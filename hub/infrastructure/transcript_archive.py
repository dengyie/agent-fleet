"""Compatibility exports for the shared encrypted transcript archive."""
from fleet_core.session.transcript_archive import (
    ArchiveError as ArchiveError,
    MangoDriveStore as MangoDriveStore,
    ObjectStore as ObjectStore,
    TranscriptArchive as TranscriptArchive,
    TranscriptArchiveIndex as TranscriptArchiveIndex,
    _ExpiredMangoToken as _ExpiredMangoToken,
)
from fleet_core.session.errors import TranscriptError as TranscriptError
