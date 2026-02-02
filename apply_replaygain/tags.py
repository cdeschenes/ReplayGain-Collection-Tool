from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from pathlib import Path

from mutagen import File as MutagenFile, MutagenError
from mutagen.id3 import ID3, TXXX
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Tags

from apply_replaygain.constants import TAG_THRESHOLD

log = logging.getLogger(__name__)


def has_album_replaygain(audio_files: Sequence[Path]) -> bool:
    if not audio_files:
        return False

    tagged_count = sum(1 for f in audio_files if file_has_album_replaygain(f))
    required = max(1, math.ceil(len(audio_files) * TAG_THRESHOLD))
    return tagged_count >= required


def file_has_album_replaygain(audio_path: Path) -> bool:
    try:
        audio = MutagenFile(audio_path)
    except (MutagenError, Exception):
        return False

    if audio is None:
        return False

    if isinstance(audio, MP3):
        return _mp3_has_album_gain(audio)
    if isinstance(audio, MP4):
        return _mp4_has_album_gain(audio.tags)
    tags = getattr(audio, "tags", None)
    if not tags or not hasattr(tags, "keys"):
        return False
    return _mapping_has_album_gain(tags)


def _mp3_has_album_gain(audio: MP3) -> bool:
    tags: ID3 | None = audio.tags
    if tags is None:
        return False
    album_gain = False
    album_peak = False
    for frame in tags.getall("TXXX"):
        if not isinstance(frame, TXXX):
            continue
        if not frame.desc:
            continue
        desc = frame.desc.strip().upper()
        if desc == "REPLAYGAIN_ALBUM_GAIN" and frame.text:
            album_gain = True
        elif desc == "REPLAYGAIN_ALBUM_PEAK" and frame.text:
            album_peak = True
    if album_gain and album_peak:
        return True
    if tags.getall("RVA2"):
        return True
    return False


def _mapping_has_album_gain(tags: object) -> bool:
    try:
        keys = [str(key).lower() for key in tags.keys()]  # type: ignore[attr-defined]
    except Exception:
        return False

    has_r128 = any("r128_album_gain" in key for key in keys)
    rg_gain = any("replaygain_album_gain" in key for key in keys)
    rg_peak = any("replaygain_album_peak" in key or "r128_album_peak" in key for key in keys)
    return has_r128 or (rg_gain and rg_peak)


def _mp4_has_album_gain(tags: MP4Tags | None) -> bool:
    if not tags:
        return False
    lower_map = {key.lower(): value for key, value in tags.items()}
    gain_keys = [
        key for key in lower_map if "replaygain_album_gain" in key or "r128_album_gain" in key
    ]
    if not gain_keys:
        return False
    peak_keys = [
        key for key in lower_map if "replaygain_album_peak" in key or "r128_album_peak" in key
    ]
    return bool(peak_keys) or any("r128_album_gain" in key for key in gain_keys)
