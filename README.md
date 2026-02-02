# ReplayGain Collection Tool

Scans a music library that follows an `Artist/Album` layout, skips albums that already contain ReplayGain metadata, and invokes the external [`rsgain`](https://github.com/complexlogic/rsgain) CLI to write modern album ReplayGain tags. Configuration is loaded from a TOML file, supports CLI overrides, resumes work safely, and processes albums in parallel.

## Album Grouping

- Each album is assumed to live under `music_root/Artist/Album`.
- Any subdirectories inside an album (e.g., `Disc 1`, `Disc 2`) are passed to `rsgain` by invoking it on the album directory, so multi-disc releases are treated as a single album.
- Albums are discovered only if at least one audio file with a supported extension exists under the album directory (recursively).

## Tag-Based Skip Logic

Albums are skipped when 50 % or more of their audio files already contain album-level gain information. The detector looks for:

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
- Logs: INFO-level messages to stdout; full DEBUG details to `log_file`.
- Worker pool defaults to the host CPU thread count (printed at startup).
- `--self-test` prints example commands without touching the library.

If your config does not provide custom `rsgain_args`, the tool auto-detects the best flag names from `rsgain --help` and falls back to the sensible defaults above.

## Configuration

Copy `config.example.toml` to `config.toml` and set at least:

- `rsgain_location` – absolute path or executable name for `rsgain`.
- `music_root` – root folder of the library.
- `log_file` – where detailed logs should be written.

Optional fields:

- `rsgain_args` – override *all* default `rsgain` arguments with a custom string.
- `include_ext` – extensions (without dots) as a comma-separated string or TOML array. If unset, the tool uses the supported list from `rsgain --help` with a safe fallback.
- `workers` – positive integer worker count. Missing/zero values fall back to `os.cpu_count()`.
- `dry_run` – `true`/`false`; default is `false`.

## Dependencies

Requires Python 3.11+. Install with:

```bash
pip install .
```

Or install dependencies directly:

```bash
pip install mutagen tqdm
```

Using a virtual environment is recommended but optional.

## CLI Overrides

CLI arguments override config values for a single invocation:

- `--config PATH` – path to TOML config file (default: `config.toml` in CWD).
- `--dry-run` – log and print the commands without running `rsgain`.
- `--workers N` – override worker count.
- `--albums <paths...>` – restrict processing to specific album directories.
- `--force-reanalyze` – run `rsgain` even if album tags are present.
- `--self-test` – print two example commands (real run and dry run) and exit.

## Usage Examples

```bash
# Default run (auto worker count)
python -m apply_replaygain

# Use a specific config file
python -m apply_replaygain --config /path/to/config.toml

# Dry run preview (no changes)
python -m apply_replaygain --dry-run

# Force re-analyze even if tags exist
python -m apply_replaygain --force-reanalyze

# Limit processing to specific albums
python -m apply_replaygain --albums "/media/music/Artist/Album A" "/media/music/Artist/Album B"

# Override worker pool size
python -m apply_replaygain --workers 8
```

Custom `rsgain` arguments example in `config.toml`:

```toml
rsgain_args = "--album --loudness=-21 --true-peak --clip-protect --replaygain=v2"
```

Once configured, run `python -m apply_replaygain` from the project root. Review `log_file` for detailed progress and any `rsgain` stdout/stderr output.
