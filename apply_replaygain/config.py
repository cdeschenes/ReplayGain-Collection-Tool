from __future__ import annotations

import logging
import os
import shlex
import shutil
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from subprocess import run

from apply_replaygain.constants import DEFAULT_SUPPORTED_EXTENSIONS, KNOWN_AUDIO_EXTENSIONS

log = logging.getLogger(__name__)


class ConfigError(Exception):
    """Raised when configuration is invalid."""


@dataclass(frozen=True)
class Config:
    rsgain_path: str
    music_root: Path
    log_file: Path
    include_ext: set[str]
    workers: int
    dry_run: bool
    rsgain_args: list[str] | None
    default_args: list[str]
    default_subcommand: str | None
    requires_file_list: bool
    defaulted_workers: bool
    warnings: tuple[str, ...]


def _run_rsgain_help(args: list[str]) -> tuple[str, list[str]]:
    warnings: list[str] = []
    label = " ".join(args)
    try:
        completed = run(args, check=False, capture_output=True, text=True)
    except OSError as exc:
        warnings.append(f"Failed to execute '{label}': {exc}")
        return "", warnings

    help_text = (completed.stdout or completed.stderr or "").lower()
    if completed.returncode not in (0, 1):
        warnings.append(
            f"'{label}' exited with {completed.returncode}; output may be incomplete."
        )
    return help_text, warnings


def resolve_rsgain_location(location: str) -> str:
    expanded = Path(location).expanduser()
    if expanded.exists():
        if not expanded.is_file():
            raise ConfigError(f"rsgain_location points to a non-file: {expanded}")
        if not os.access(expanded, os.X_OK):
            raise ConfigError(f"rsgain_location is not executable: {expanded}")
        return str(expanded)

    found = shutil.which(location)
    if found:
        return found
    raise ConfigError(f"Could not locate rsgain executable '{location}'.")


def detect_supported_extensions(help_text: str) -> set[str]:
    if not help_text:
        return set(DEFAULT_SUPPORTED_EXTENSIONS)

    tokens: set[str] = set()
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
    return set(DEFAULT_SUPPORTED_EXTENSIONS)


def detect_rsgain_mode(help_text: str) -> str:
    if "commands:" in help_text and "custom" in help_text:
        return "custom_subcommand"
    return "legacy"


def resolve_legacy_flags(help_text: str) -> tuple[list[str], list[str]]:
    args: list[str] = []
    warnings: list[str] = []

    def pick_flag(candidates: Iterable[str]) -> str | None:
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
        args.append(clip_flag)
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


def resolve_custom_flags(help_text: str) -> tuple[list[str], list[str]]:
    args: list[str] = []
    warnings: list[str] = []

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


def load_config(
    *,
    config_path: Path,
    dry_run: bool = False,
    workers_override: int | None = None,
) -> Config:
    if not config_path.exists():
        raise ConfigError(f"Config file not found: {config_path}")

    with open(config_path, "rb") as fh:
        data = tomllib.load(fh)

    location = data.get("rsgain_location", "")
    if not location or not str(location).strip():
        raise ConfigError("rsgain_location is required in config.")
    rsgain_path = resolve_rsgain_location(str(location).strip())

    music_root_var = data.get("music_root", "")
    if not music_root_var or not str(music_root_var).strip():
        raise ConfigError("music_root is required in config.")
    music_root = Path(str(music_root_var)).expanduser().resolve()
    if not music_root.exists() or not music_root.is_dir():
        raise ConfigError(f"music_root does not exist or is not a directory: {music_root}")

    log_file_var = data.get("log_file", "")
    if not log_file_var or not str(log_file_var).strip():
        raise ConfigError("log_file is required in config.")
    log_file = Path(str(log_file_var)).expanduser().resolve()
    log_file.parent.mkdir(parents=True, exist_ok=True)

    cfg_dry_run = bool(data.get("dry_run", False))
    effective_dry_run = dry_run or cfg_dry_run

    cfg_workers = data.get("workers")
    workers: int | None = None
    if workers_override and workers_override > 0:
        workers = workers_override
    elif isinstance(cfg_workers, int) and cfg_workers > 0:
        workers = cfg_workers
    defaulted_workers = False
    if not workers:
        workers = max(os.cpu_count() or 1, 1)
        defaulted_workers = True

    rsgain_args_raw = data.get("rsgain_args", "")
    rsgain_args: list[str] | None = None
    if rsgain_args_raw and str(rsgain_args_raw).strip():
        rsgain_args = shlex.split(str(rsgain_args_raw).strip())

    help_text, help_warnings = _run_rsgain_help([rsgain_path, "--help"])
    mode = detect_rsgain_mode(help_text)
    flag_help_text = help_text
    if mode == "custom_subcommand":
        custom_help_text, custom_help_warnings = _run_rsgain_help(
            [rsgain_path, "custom", "--help"]
        )
        help_warnings.extend(custom_help_warnings)
        if custom_help_text:
            flag_help_text = custom_help_text

    include_ext_raw = data.get("include_ext")
    if include_ext_raw:
        if isinstance(include_ext_raw, list):
            include_ext = {str(e).strip().lower() for e in include_ext_raw if str(e).strip()}
        else:
            include_ext = {
                token.strip().lower()
                for token in str(include_ext_raw).split(",")
                if token.strip()
            }
    else:
        include_ext = detect_supported_extensions(help_text)

    default_subcommand: str | None = "custom" if mode == "custom_subcommand" else None
    requires_file_list = mode == "custom_subcommand"

    default_args: list[str] = []
    if rsgain_args is None:
        if mode == "custom_subcommand":
            default_args, flag_warnings = resolve_custom_flags(flag_help_text)
        else:
            default_args, flag_warnings = resolve_legacy_flags(flag_help_text)
    else:
        flag_warnings = []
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
        dry_run=effective_dry_run,
        rsgain_args=rsgain_args,
        default_args=default_args,
        default_subcommand=default_subcommand,
        requires_file_list=requires_file_list,
        defaulted_workers=defaulted_workers,
        warnings=tuple(help_warnings + flag_warnings),
    )
