from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)


def discover_albums(root: Path, include_ext: set[str]) -> list[Path]:
    albums: list[Path] = []
    if not root.exists():
        return albums

    for artist_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for album_dir in sorted(p for p in artist_dir.iterdir() if p.is_dir()):
            if any(
                p.is_file() and p.suffix and p.suffix[1:].lower() in include_ext
                for p in album_dir.rglob("*")
            ):
                albums.append(album_dir)
    return albums


def collect_audio_files(album_dir: Path, include_ext: set[str]) -> list[Path]:
    files = sorted(
        path
        for path in album_dir.rglob("*")
        if path.is_file() and path.suffix and path.suffix[1:].lower() in include_ext
    )
    return files


def ensure_album_paths(paths: list[Path] | None, music_root: Path) -> list[Path]:
    from apply_replaygain.config import ConfigError

    if not paths:
        return []
    albums: list[Path] = []
    for album in paths:
        resolved = album.expanduser().resolve()
        if not resolved.exists():
            raise ConfigError(f"Album path does not exist: {resolved}")
        if not resolved.is_dir():
            raise ConfigError(f"Album path is not a directory: {resolved}")
        try:
            resolved.relative_to(music_root)
        except ValueError:
            pass
        albums.append(resolved)
    return albums
