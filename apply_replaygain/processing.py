from __future__ import annotations

import logging
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from subprocess import CompletedProcess, run

from apply_replaygain.config import Config
from apply_replaygain.discovery import collect_audio_files
from apply_replaygain.logging_setup import ProgressReporter
from apply_replaygain.tags import has_album_replaygain

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlbumResult:
    album: Path
    status: str
    reason: str | None = None
    command: list[str] | None = None
    returncode: int | None = None


def build_rsgain_command(
    cfg: Config, album_dir: Path, audio_files: Sequence[Path]
) -> list[str]:
    cmd: list[str] = [cfg.rsgain_path]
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


def run_rsgain(cmd: list[str]) -> CompletedProcess[str]:
    return run(cmd, capture_output=True, text=True, check=False)


def process_album(
    cfg: Config,
    album_dir: Path,
    force_reanalyze: bool,
    reporter: ProgressReporter | None = None,
) -> AlbumResult:
    album_display = str(album_dir)
    log.info('event=album_start album="%s"', album_display)

    if reporter:
        reporter.update_current(album_dir)

    audio_files = collect_audio_files(album_dir, cfg.include_ext)
    if not audio_files:
        log.info('event=album_skip album="%s" reason="no_supported_files"', album_display)
        return AlbumResult(album=album_dir, status="skipped", reason="no supported files")

    if not force_reanalyze and has_album_replaygain(audio_files):
        log.info('event=album_skip album="%s" reason="already_tagged"', album_display)
        return AlbumResult(album=album_dir, status="skipped", reason="already tagged")

    cmd = build_rsgain_command(cfg, album_dir, audio_files)
    quoted_cmd = " ".join(shlex.quote(part) for part in cmd)
    log.debug('event=rsgain_command album="%s" command="%s"', album_display, quoted_cmd)

    if cfg.dry_run:
        log.info('event=album_dry_run album="%s" command="%s"', album_display, quoted_cmd)
        return AlbumResult(album=album_dir, status="dry-run", command=cmd)

    completed = run_rsgain(cmd)
    if completed.stdout:
        log.debug(
            'event=rsgain_stdout album="%s" stdout="%s"',
            album_display,
            completed.stdout.strip().replace("\n", "\\n"),
        )
    if completed.stderr:
        log.debug(
            'event=rsgain_stderr album="%s" stderr="%s"',
            album_display,
            completed.stderr.strip().replace("\n", "\\n"),
        )

    if completed.returncode == 0:
        log.info('event=album_success album="%s"', album_display)
        return AlbumResult(album=album_dir, status="processed", command=cmd, returncode=0)

    log.error(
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


def summarize_results(results: list[AlbumResult]) -> int:
    total = len(results)
    processed = sum(1 for r in results if r.status == "processed")
    skipped = sum(1 for r in results if r.status == "skipped")
    dry_run = sum(1 for r in results if r.status == "dry-run")
    failed = sum(1 for r in results if r.status == "failed")

    log.info(
        "Summary: total=%s processed=%s skipped=%s dry_run=%s failed=%s",
        total,
        processed,
        skipped,
        dry_run,
        failed,
    )

    if failed:
        log.warning("Failures:")
        for result in results:
            if result.status == "failed":
                log.warning(
                    '  album="%s" reason="%s" returncode=%s',
                    result.album,
                    result.reason or "unknown",
                    result.returncode,
                )

    if total == 0:
        return 0
    if failed:
        return 1
    return 0
