from __future__ import annotations

import argparse
import logging
import shlex
import sys
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from tqdm import tqdm

from apply_replaygain.config import Config, ConfigError, load_config
from apply_replaygain.discovery import discover_albums, ensure_album_paths
from apply_replaygain.logging_setup import ProgressReporter, setup_logging
from apply_replaygain.processing import (
    AlbumResult,
    build_rsgain_command,
    process_album,
    summarize_results,
)

log = logging.getLogger(__name__)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply ReplayGain to album directories using rsgain."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.toml"),
        help="Path to TOML configuration file (default: config.toml).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview commands without executing rsgain.",
    )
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


def _run_self_test(cfg: Config) -> int:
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


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        cfg = load_config(
            config_path=args.config,
            dry_run=args.dry_run,
            workers_override=args.workers,
        )
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    setup_logging(cfg.log_file)

    for message in cfg.warnings:
        log.warning("event=config_warning message=%s", message)

    if cfg.defaulted_workers:
        log.info("Workers: %s (defaulted from CPU threads)", cfg.workers)
    else:
        log.info("Workers: %s", cfg.workers)
    log.info("Using extensions: %s", ",".join(sorted(cfg.include_ext)))

    if args.self_test:
        return _run_self_test(cfg)

    try:
        album_overrides = ensure_album_paths(args.albums, cfg.music_root)
    except ConfigError as exc:
        log.error("event=config_error message=%s", exc)
        return 2

    if album_overrides:
        albums = album_overrides
    else:
        albums = discover_albums(cfg.music_root, cfg.include_ext)

    if not albums:
        log.info("No albums found under %s", cfg.music_root)
        return 0

    log.info("Found %s album(s) to process.", len(albums))

    results: list[AlbumResult] = []
    with ThreadPoolExecutor(max_workers=cfg.workers) as executor:
        with tqdm(total=len(albums), desc="Albums", unit="album") as progress:
            reporter = ProgressReporter(progress=progress, lock=threading.Lock())
            future_map = {
                executor.submit(
                    process_album,
                    cfg,
                    album_dir,
                    args.force_reanalyze,
                    reporter,
                ): album_dir
                for album_dir in albums
            }
            for future in as_completed(future_map):
                album_dir = future_map[future]
                try:
                    result = future.result()
                except Exception as exc:
                    log.exception(
                        'event=album_exception album="%s" error="%s"', album_dir, exc
                    )
                    results.append(
                        AlbumResult(
                            album=album_dir, status="failed", reason=str(exc)
                        )
                    )
                else:
                    results.append(result)
                progress.update(1)

    return summarize_results(results)
