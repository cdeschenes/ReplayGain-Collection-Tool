from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from tqdm import tqdm

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
CONSOLE_FORMAT = "%(message)s"


@dataclass
class ProgressReporter:
    progress: tqdm[None]
    lock: threading.Lock

    def update_current(self, album: Path) -> None:
        display = str(album)
        if len(display) > 64:
            display = f"...{display[-61:]}"
        with self.lock:
            self.progress.set_postfix_str(f"processing: {display}", refresh=True)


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
