#!/usr/bin/env python3
"""
apply_replaygain.py

Scan a music library, detect albums lacking ReplayGain metadata, and invoke the
external `rsgain` CLI to apply album-level ReplayGain tags. Configuration is
loaded from a .env file and can be overridden via CLI arguments.
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import shlex
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from subprocess import CompletedProcess, run
from typing import Iterable, List, Optional, Sequence, Set, Tuple

from dotenv import load_dotenv
from mutagen import File as MutagenFile, MutagenError
from mutagen.id3 import ID3, TXXX, RVA2
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Tags
from tqdm import tqdm


DEFAULT_SUPPORTED_EXTENSIONS: Set[str] = {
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

KNOWN_AUDIO_EXTENSIONS: Set[str] = set(
    DEFAULT_SUPPORTED_EXTENSIONS
    | {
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
)

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
CONSOLE_FORMAT = "%(message)s"


class ConfigError(Exception):
    """Raised when configuration is invalid."""


@dataclass
class Config:
    rsgain_path: str
    music_root: Path
    log_file: Path
    include_ext: Set[str]
    workers: int
    dry_run: bool
    rsgain_args: Optional[List[str]]
    default_args: List[str]
    default_subcommand: Optional[str]
    requires_file_list: bool
    defaulted_workers: bool
    warnings: List[str]


@dataclass
class AlbumResult:
    album: Path
    status: str
    reason: Optional[str] = None
    command: Optional[List[str]] = None
    returncode: Optional[int] = None


@dataclass
class ProgressReporter:
    progress: "tqdm"
    lock: threading.Lock

    def update_current(self, album: Path) -> None:
        display = str(album)
        if len(display) > 64:
            display = f"...{display[-61:]}"
        with self.lock:
            self.progress.set_postfix_str(f"processing: {display}", refresh=True)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply ReplayGain to album directories using rsgain."
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview commands without executing rsgain.")
    parser.add_argument("--workers", type=int, help="Override worker count.")
    parser.add_argument(
        "--albums",
        nargs="+",
        type=Path,
        help="Process only the specified album directories.",
    )
    parser.add_argument(
        "--force-reanalyze",
        action="store_true",
        help="Run rsgain even if album appears to have ReplayGain tags.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Print example commands and exit.",
    )
    return parser.parse_args(argv)


def parse_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    normalized = value.strip().lower()
    if not normalized:
        return default
    return normalized in {"1", "true", "yes", "on"}


def parse_workers(value: Optional[str]) -> Optional[int]:
    if value is None or not value.strip():
        return None
    try:
        parsed = int(value.strip())
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def resolve_rsgain_location(location: str) -> str:
    expanded = Path(location).expanduser()
    if expanded.exists():
        if not expanded.is_file():
            raise ConfigError(f"RSGAIN_LOCATION points to a non-file: {expanded}")
        if not os.access(expanded, os.X_OK):
            raise ConfigError(f"RSGAIN_LOCATION is not executable: {expanded}")
        return str(expanded)

    found = shutil.which(location)
    if found:
        return found
    raise ConfigError(f"Could not locate rsgain executable '{location}'.")


def fetch_rsgain_help(rsgain_path: str) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    try:
        completed = run(
            [rsgain_path, "--help"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        warnings.append(f"Failed to execute '{rsgain_path} --help': {exc}")
        return "", warnings

    help_text = (completed.stdout or completed.stderr or "").lower()
    if completed.returncode not in (0, 1):
        warnings.append(
            f"'rsgain --help' exited with {completed.returncode}; output may be incomplete."
        )
    return help_text, warnings


def fetch_rsgain_subcommand_help(rsgain_path: str, subcommand: str) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    try:
        completed = run(
            [rsgain_path, subcommand, "--help"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        warnings.append(
            f"Failed to execute '{rsgain_path} {subcommand} --help': {exc}"
        )
        return "", warnings

    help_text = (completed.stdout or completed.stderr or "").lower()
    if completed.returncode not in (0, 1):
        warnings.append(
            f"'{rsgain_path} {subcommand} --help' exited with {completed.returncode}; output may be incomplete."
        )
    return help_text, warnings


def detect_supported_extensions(help_text: str) -> Set[str]:
    if not help_text:
        return set(DEFAULT_SUPPORTED_EXTENSIONS)

    tokens: Set[str] = set()
    for line in help_text.splitlines():
        if "format" not in line and "extension" not in line:
            continue
        for raw in line.replace("/", " ").replace(";", " ").replace(":", " ").split():
            cleaned = raw.strip().strip(",.")
            if len(cleaned) < 2 or len(cleaned) > 6:
                continue
            word = cleaned.lower()
            if not word.isalpha():
                continue
            tokens.add(word)
    if not tokens:
        return set(DEFAULT_SUPPORTED_EXTENSIONS)
    recognized = tokens.intersection(KNOWN_AUDIO_EXTENSIONS)
    if recognized:
        return recognized
    # Fallback to defaults if no recognized tokens were found.
    return set(DEFAULT_SUPPORTED_EXTENSIONS)


def detect_rsgain_mode(help_text: str) -> str:
    if "commands:" in help_text and "custom" in help_text:
        return "custom_subcommand"
    return "legacy"


def resolve_legacy_flags(help_text: str) -> Tuple[List[str], List[str]]:
    args: List[str] = []
    warnings: List[str] = []

    def pick_flag(candidates: Iterable[str]) -> Optional[str]:
        for candidate in candidates:
            if candidate in help_text:
                return candidate
        return None

    album_flag = pick_flag(["--album", "-a"])
    if album_flag:
        args.append(album_flag)
    else:
        warnings.append("Could not detect album mode flag; album processing may be incorrect.")

    loudness_flag = None
    if "--loudness" in help_text:
        loudness_flag = "--loudness=-23"
    elif "--target" in help_text:
        loudness_flag = "--target=-23"
    else:
        warnings.append("No loudness flag detected; default loudness may differ from -23 LUFS.")
    if loudness_flag:
        args.append(loudness_flag)

    true_peak_flag = pick_flag(["--true-peak", "--truepeak"])
    if true_peak_flag:
        args.append(true_peak_flag)
    else:
        warnings.append("True peak analysis flag not found; consider updating rsgain.")

    clip_flag = pick_flag(["--clip-protect", "--clipprotect", "--noclip=false"])
    if clip_flag:
        # --noclip=false already includes value, others do not
        if clip_flag == "--clip-protect":
            args.append("--clip-protect")
        elif clip_flag == "--clipprotect":
            args.append("--clipprotect")
        else:
            args.append("--noclip=false")
    else:
        warnings.append("Clip protection flag not detected; positive adjustments may clip.")

    rg_flag = pick_flag(["--rg-format", "--replaygain"])
    if rg_flag == "--rg-format":
        args.append("--rg-format=v2")
    elif rg_flag == "--replaygain":
        args.append("--replaygain=v2")
    else:
        warnings.append("ReplayGain v2 flag unavailable; tags may default to v1.")

    return args, warnings


def resolve_custom_flags(help_text: str) -> Tuple[List[str], List[str]]:
    args: List[str] = []
    warnings: List[str] = []

    if "--album" in help_text or "-a" in help_text:
        args.append("--album")
    else:
        warnings.append("Custom mode does not advertise --album; album gain may be unavailable.")

    if "--loudness" in help_text:
        args.append("--loudness=-23")
    else:
        warnings.append("Custom mode lacks --loudness; target loudness may differ from -23 LUFS.")

    if "--true-peak" in help_text:
        args.append("--true-peak")
    else:
        warnings.append("True peak option not found in custom mode; peak detection may be inaccurate.")

    if "--clip-mode" in help_text:
        args.append("--clip-mode=p")
    else:
        warnings.append("Clip protection flag missing in custom mode; positive gains may clip.")

    if "--tagmode" in help_text:
        args.append("--tagmode=i")
    else:
        warnings.append("Tag mode flag missing; ReplayGain v2 tags may not be written.")

    return args, warnings


def load_config(args: argparse.Namespace) -> Config:
    load_dotenv()

    location = os.getenv("RSGAIN_LOCATION")
    if not location or not location.strip():
        raise ConfigError("RSGAIN_LOCATION is required in .env.")
    rsgain_path = resolve_rsgain_location(location.strip())

    music_root_var = os.getenv("MUSIC_ROOT")
    if not music_root_var or not music_root_var.strip():
        raise ConfigError("MUSIC_ROOT is required in .env.")
    music_root = Path(music_root_var).expanduser().resolve()
    if not music_root.exists() or not music_root.is_dir():
        raise ConfigError(f"MUSIC_ROOT does not exist or is not a directory: {music_root}")

    log_file_var = os.getenv("LOG_FILE")
    if not log_file_var or not log_file_var.strip():
        raise ConfigError("LOG_FILE is required in .env.")
    log_file = Path(log_file_var).expanduser().resolve()
    log_file.parent.mkdir(parents=True, exist_ok=True)

    env_dry_run = parse_bool(os.getenv("DRY_RUN"), default=False)
    dry_run = args.dry_run or env_dry_run

    env_workers = parse_workers(os.getenv("WORKERS"))
    workers = args.workers if args.workers and args.workers > 0 else env_workers
    defaulted_workers = False
    if not workers:
        workers = max(os.cpu_count() or 1, 1)
        defaulted_workers = True

    rsgain_args_env = os.getenv("RSGAIN_ARGS")
    rsgain_args: Optional[List[str]] = None
    if rsgain_args_env and rsgain_args_env.strip():
        rsgain_args = shlex.split(rsgain_args_env.strip())

    help_text, help_warnings = fetch_rsgain_help(rsgain_path)
    mode = detect_rsgain_mode(help_text)
    flag_help_text = help_text
    if mode == "custom_subcommand":
        custom_help_text, custom_help_warnings = fetch_rsgain_subcommand_help(
            rsgain_path, "custom"
        )
        help_warnings.extend(custom_help_warnings)
        if custom_help_text:
            flag_help_text = custom_help_text

    include_ext_env = os.getenv("INCLUDE_EXT")
    if include_ext_env and include_ext_env.strip():
        include_ext = {
            token.strip().lower()
            for token in include_ext_env.split(",")
            if token.strip()
        }
    else:
        include_ext = detect_supported_extensions(help_text)

    default_subcommand: Optional[str] = "custom" if mode == "custom_subcommand" else None
    requires_file_list = mode == "custom_subcommand"

    default_args: List[str] = []
    if rsgain_args is None:
        if mode == "custom_subcommand":
            default_args, flag_warnings = resolve_custom_flags(flag_help_text)
        else:
            default_args, flag_warnings = resolve_legacy_flags(flag_help_text)
    else:
        flag_warnings = []
        # Heuristically track whether the provided args expect a file list.
        if rsgain_args:
            first_token = rsgain_args[0].lower()
            if first_token == "easy":
                requires_file_list = False
            elif first_token == "custom":
                requires_file_list = True

    return Config(
        rsgain_path=rsgain_path,
        music_root=music_root,
        log_file=log_file,
        include_ext=include_ext,
        workers=workers,
        dry_run=dry_run,
        rsgain_args=rsgain_args,
        default_args=default_args,
        default_subcommand=default_subcommand,
        requires_file_list=requires_file_list,
        defaulted_workers=defaulted_workers,
        warnings=help_warnings + flag_warnings,
    )


def setup_logging(log_file: Path) -> None:
    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT))

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(logging.Formatter(CONSOLE_FORMAT))

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)


def discover_albums(root: Path, include_ext: Set[str]) -> List[Path]:
    albums: List[Path] = []
    if not root.exists():
        return albums

    for artist_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for album_dir in sorted(p for p in artist_dir.iterdir() if p.is_dir()):
            if album_contains_supported_audio(album_dir, include_ext):
                albums.append(album_dir)
    return albums


def album_contains_supported_audio(album_dir: Path, include_ext: Set[str]) -> bool:
    for path in album_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix:
            ext = path.suffix[1:].lower()
            if ext in include_ext:
                return True
    return False


def collect_audio_files(album_dir: Path, include_ext: Set[str]) -> List[Path]:
    files = [
        path
        for path in album_dir.rglob("*")
        if path.is_file() and path.suffix and path.suffix[1:].lower() in include_ext
    ]
    files.sort()
    return files


def has_album_replaygain(audio_files: Sequence[Path]) -> bool:
    if not audio_files:
        return False

    tagged_count = 0
    for audio_path in audio_files:
        if file_has_album_replaygain(audio_path):
            tagged_count += 1
    required = max(1, math.ceil(len(audio_files) * 0.5))
    return tagged_count >= required


def file_has_album_replaygain(audio_path: Path) -> bool:
    try:
        audio = MutagenFile(audio_path)
    except MutagenError:
        return False
    except Exception:
        return False

    if audio is None:
        return False

    # ID3/MP3 handling
    if isinstance(audio, MP3):
        tags: Optional[ID3] = audio.tags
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

    # MP4/M4A handling
    if isinstance(audio, MP4):
        tags: Optional[MP4Tags] = audio.tags
        if not tags:
            return False
        return mp4_tags_have_album_gain(tags)

    # Generic mapping-based formats (FLAC, OGG, APE, etc.)
    tags = getattr(audio, "tags", None)
    if not tags or not hasattr(tags, "keys"):
        return False
    return mapping_has_album_gain(tags)


def mapping_has_album_gain(tags: object) -> bool:
    try:
        keys = [str(key).lower() for key in tags.keys()]  # type: ignore[attr-defined]
    except Exception:
        return False

    has_r128 = any("r128_album_gain" in key for key in keys)
    rg_gain = any("replaygain_album_gain" in key for key in keys)
    rg_peak = any("replaygain_album_peak" in key or "r128_album_peak" in key for key in keys)
    return has_r128 or (rg_gain and rg_peak)


def mp4_tags_have_album_gain(tags: MP4Tags) -> bool:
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


def build_rsgain_command(cfg: Config, album_dir: Path, audio_files: Sequence[Path]) -> List[str]:
    cmd: List[str] = [cfg.rsgain_path]
    if cfg.rsgain_args is not None:
        cmd.extend(cfg.rsgain_args)
        first_token = cfg.rsgain_args[0].lower() if cfg.rsgain_args else ""
        if first_token == "custom":
            cmd.extend(str(path) for path in audio_files)
        elif first_token == "easy":
            cmd.append(str(album_dir))
        else:
            cmd.append(str(album_dir))
        return cmd

    if cfg.default_subcommand:
        cmd.append(cfg.default_subcommand)
    cmd.extend(cfg.default_args)
    if cfg.requires_file_list:
        cmd.extend(str(path) for path in audio_files)
    else:
        cmd.append(str(album_dir))
    return cmd


def run_rsgain(cmd: List[str]) -> CompletedProcess[str]:
    return run(cmd, capture_output=True, text=True, check=False)


def process_album(
    cfg: Config,
    album_dir: Path,
    force_reanalyze: bool,
    logger: logging.Logger,
    reporter: Optional[ProgressReporter] = None,
) -> AlbumResult:
    album_display = str(album_dir)
    logger.info('event=album_start album="%s"', album_display)

    if reporter:
        reporter.update_current(album_dir)

    audio_files = collect_audio_files(album_dir, cfg.include_ext)
    if not audio_files:
        logger.info('event=album_skip album="%s" reason="no_supported_files"', album_display)
        return AlbumResult(album=album_dir, status="skipped", reason="no supported files")

    if not force_reanalyze and has_album_replaygain(audio_files):
        logger.info('event=album_skip album="%s" reason="already_tagged"', album_display)
        return AlbumResult(album=album_dir, status="skipped", reason="already tagged")

    cmd = build_rsgain_command(cfg, album_dir, audio_files)
    quoted_cmd = " ".join(shlex.quote(part) for part in cmd)
    logger.debug('event=rsgain_command album="%s" command="%s"', album_display, quoted_cmd)

    if cfg.dry_run:
        logger.info('event=album_dry_run album="%s" command="%s"', album_display, quoted_cmd)
        return AlbumResult(album=album_dir, status="dry-run", command=cmd)

    completed = run_rsgain(cmd)
    if completed.stdout:
        logger.debug(
            'event=rsgain_stdout album="%s" stdout="%s"',
            album_display,
            completed.stdout.strip().replace("\n", "\\n"),
        )
    if completed.stderr:
        logger.debug(
            'event=rsgain_stderr album="%s" stderr="%s"',
            album_display,
            completed.stderr.strip().replace("\n", "\\n"),
        )

    if completed.returncode == 0:
        logger.info('event=album_success album="%s"', album_display)
        return AlbumResult(album=album_dir, status="processed", command=cmd, returncode=0)

    logger.error(
        'event=album_failure album="%s" returncode=%s',
        album_display,
        completed.returncode,
    )
    return AlbumResult(
        album=album_dir,
        status="failed",
        reason=f"rsgain exited with {completed.returncode}",
        command=cmd,
        returncode=completed.returncode,
    )


def summarize_results(results: List[AlbumResult], logger: logging.Logger) -> int:
    total = len(results)
    processed = sum(1 for r in results if r.status == "processed")
    skipped = sum(1 for r in results if r.status == "skipped")
    dry_run = sum(1 for r in results if r.status == "dry-run")
    failed = sum(1 for r in results if r.status == "failed")

    logger.info(
        "Summary: total=%s processed=%s skipped=%s dry_run=%s failed=%s",
        total,
        processed,
        skipped,
        dry_run,
        failed,
    )

    if failed:
        logger.warning("Failures:")
        for result in results:
            if result.status == "failed":
                logger.warning(
                    '  album="%s" reason="%s" returncode=%s',
                    result.album,
                    result.reason or "unknown",
                    result.returncode,
                )

    successes = processed + skipped + dry_run
    if total == 0:
        return 0
    if successes == 0 and failed:
        return 1
    return 0


def run_self_test(cfg: Config) -> int:
    placeholder = cfg.music_root / "Example Artist" / "Example Album"
    sample_files = [
        placeholder / "Track01.flac",
        placeholder / "Track02.flac",
    ]
    cmd = build_rsgain_command(cfg, placeholder, sample_files)
    rendered = " ".join(shlex.quote(part) for part in cmd)
    dry_run_rendered = f"(dry-run) {rendered}"

    print("Self-test: example commands that would be executed:")
    print(f"  Real run : {rendered}")
    print(f"  Dry run  : {dry_run_rendered}")
    return 0


def ensure_album_paths(paths: Optional[Sequence[Path]], music_root: Path) -> List[Path]:
    if not paths:
        return []
    albums: List[Path] = []
    for album in paths:
        resolved = album.expanduser().resolve()
        if not resolved.exists():
            raise ConfigError(f"Album path does not exist: {resolved}")
        if not resolved.is_dir():
            raise ConfigError(f"Album path is not a directory: {resolved}")
        try:
            resolved.relative_to(music_root)
        except ValueError:
            # Allow processing outside root but warn later.
            pass
        albums.append(resolved)
    return albums


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)

    try:
        cfg = load_config(args)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    setup_logging(cfg.log_file)
    logger = logging.getLogger("replaygain")

    for message in cfg.warnings:
        logger.warning("event=config_warning message=%s", message)

    if cfg.defaulted_workers:
        logger.info("Workers: %s (defaulted from CPU threads)", cfg.workers)
    else:
        logger.info("Workers: %s", cfg.workers)
    logger.info("Using extensions: %s", ",".join(sorted(cfg.include_ext)))

    if args.self_test:
        return run_self_test(cfg)

    try:
        album_overrides = ensure_album_paths(args.albums, cfg.music_root)
    except ConfigError as exc:
        logger.error("event=config_error message=%s", exc)
        return 2

    if album_overrides:
        albums = album_overrides
    else:
        albums = discover_albums(cfg.music_root, cfg.include_ext)

    if not albums:
        logger.info("No albums found under %s", cfg.music_root)
        return 0

    logger.info("Found %s album(s) to process.", len(albums))

    results: List[AlbumResult] = []
    with ThreadPoolExecutor(max_workers=cfg.workers) as executor:
        with tqdm(total=len(albums), desc="Albums", unit="album") as progress:
            reporter = ProgressReporter(progress=progress, lock=threading.Lock())
            future_map = {
                executor.submit(
                    process_album,
                    cfg,
                    album_dir,
                    args.force_reanalyze,
                    logger,
                    reporter,
                ): album_dir
                for album_dir in albums
            }
            for future in as_completed(future_map):
                album_dir = future_map[future]
                try:
                    result = future.result()
                except Exception as exc:  # pragma: no cover - defensive
                    logger.exception('event=album_exception album="%s" error="%s"', album_dir, exc)
                    results.append(
                        AlbumResult(album=album_dir, status="failed", reason=str(exc))
                    )
                else:
                    results.append(result)
                progress.update(1)

    return summarize_results(results, logger)


if __name__ == "__main__":
    sys.exit(main())
