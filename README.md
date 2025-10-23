# ReplayGain Collection Tool

`apply_replaygain.py` scans a music library that follows an `Artist/Album` layout, skips albums that already contain ReplayGain metadata, and invokes the external [`rsgain`](https://github.com/complexlogic/rsgain) CLI to write modern album ReplayGain tags. The script reads configuration from `.env`, supports CLI overrides, resumes work safely, and processes albums in parallel.

## Album Grouping

- Each album is assumed to live under `MUSIC_ROOT/Artist/Album`.
- Any subdirectories inside an album (e.g., `Disc 1`, `Disc 2`) are passed to `rsgain` by invoking it on the album directory, so multi-disc releases are treated as a single album.
- Albums are discovered only if at least one audio file with a supported extension exists under the album directory (recursively).

## Tag-Based Skip Logic

Albums are skipped when 50 % or more of their audio files already contain album-level gain information. The detector looks for:

- ReplayGain v1/v2 values: `REPLAYGAIN_ALBUM_GAIN` paired with `REPLAYGAIN_ALBUM_PEAK`.
- EBU R128 values: `R128_ALBUM_GAIN` and related keys.
- Container-aware checks cover FLAC/Vorbis/Opus, MP3 (ID3 `TXXX`/`RVA2` frames), MP4/M4A (`----:com.apple.iTunes:*` atoms), and other tag mappings supported by `mutagen`.

Use `--force-reanalyze` to bypass the skip logic for specific runs.

## Defaults & Behaviour

- Album mode enabled so ReplayGain is computed across the whole directory.
- Target loudness of −23 LUFS.
- True-peak analysis enabled.
- Clip protection active for positive adjustments.
- ReplayGain v2 tag format.
- Logs: INFO-level messages to stdout; full DEBUG details to `LOG_FILE`.
- Worker pool defaults to the host CPU thread count (printed at startup).
- `--self-test` prints example commands without touching the library.

If your `.env` does not provide custom `RSGAIN_ARGS`, the script auto-detects the best flag names from `rsgain --help` and falls back to the sensible defaults above.

## Configuration

Create a `.env` file (see `.env.example`) and set at least:

- `RSGAIN_LOCATION` – absolute path or executable name for `rsgain`.
- `MUSIC_ROOT` – root folder of the library.
- `LOG_FILE` – where detailed logs should be written.

Optional variables:

- `RSGAIN_ARGS` – override *all* default `rsgain` arguments with a custom string.
- `INCLUDE_EXT` – comma-separated extensions (without dots). If unset, the tool uses the supported list from `rsgain --help` with a safe fallback.
- `WORKERS` – positive integer worker count. Missing/invalid values fall back to `os.cpu_count()`.
- `DRY_RUN` – `true`/`false`; default is `false`.

## Dependencies

Install the Python dependencies before running the tool:

```bash
pip install -r requirements.txt
```

Using a virtual environment is recommended but optional.

## CLI Overrides

CLI arguments override `.env` values for a single invocation:

- `--dry-run` – log and print the commands without running `rsgain`.
- `--workers N` – override worker count.
- `--albums <paths...>` – restrict processing to specific album directories.
- `--force-reanalyze` – run `rsgain` even if album tags are present.
- `--self-test` – print two example commands (real run and dry run) and exit.

## Usage Examples

```bash
# Default run (auto worker count)
python apply_replaygain.py

# Dry run preview (no changes)
python apply_replaygain.py --dry-run

# Force re-analyze even if tags exist
python apply_replaygain.py --force-reanalyze

# Limit processing to specific albums
python apply_replaygain.py --albums "/Volumes/NAS/.../Artist/Album A" "/Volumes/NAS/.../Artist/Album B"

# Override worker pool size
python apply_replaygain.py --workers 8
```

Custom `rsgain` arguments example in `.env`:

```
RSGAIN_ARGS=--album --loudness=-21 --true-peak --clip-protect --replaygain=v2
```

Once the environment is configured, run `python apply_replaygain.py` from the project root. Review `LOG_FILE` for detailed progress and any `rsgain` stdout/stderr output.
