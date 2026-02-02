from __future__ import annotations

DEFAULT_SUPPORTED_EXTENSIONS: set[str] = {
    "flac",
    "mp3",
    "m4a",
    "ogg",
    "opus",
    "wav",
    "wv",
    "aiff",
    "aif",
    "ape",
}

KNOWN_AUDIO_EXTENSIONS: set[str] = DEFAULT_SUPPORTED_EXTENSIONS | {
    "aac",
    "ac3",
    "alac",
    "dff",
    "dsf",
    "m4b",
    "mp2",
    "mp4",
    "mpc",
    "oga",
    "ogv",
    "wma",
    "tak",
    "spx",
}

TAG_THRESHOLD: float = 0.50
