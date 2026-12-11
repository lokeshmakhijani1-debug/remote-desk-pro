"""Central, persistent runtime logging for the native host agent."""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import RLock

_LOCK = RLock()
_LOGGER_NAME = "remote-desk-agent"
_HANDLER_MARKER = "_remote_desk_runtime_handler"


def _default_log_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "logs"
    return Path(__file__).resolve().parents[1] / "logs"


def configure_runtime_logging(log_dir: str | os.PathLike | None = None) -> Path:
    """Configure one flushed file + console handler; safe to call from GUI and agent."""
    target_dir = Path(log_dir or os.getenv("RDP_LOG_DIR") or _default_log_dir()).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = target_dir / "agent_runtime.log"
    formatter = logging.Formatter(
        "%(asctime)s.%(msecs)03d %(levelname)s [%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger = logging.getLogger(_LOGGER_NAME)
    with _LOCK:
        logger.setLevel(logging.INFO)
        logger.propagate = False
        for handler in tuple(logger.handlers):
            if getattr(handler, _HANDLER_MARKER, False):
                same_file = getattr(handler, "baseFilename", None)
                if same_file and Path(same_file) == log_path.resolve():
                    continue
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
        if not any(getattr(h, _HANDLER_MARKER, False) and getattr(h, "baseFilename", None) == str(log_path.resolve())
                   for h in logger.handlers):
            file_handler = RotatingFileHandler(
                log_path, maxBytes=5_000_000, backupCount=5, encoding="utf-8", delay=False
            )
            file_handler.setFormatter(formatter)
            setattr(file_handler, _HANDLER_MARKER, True)
            logger.addHandler(file_handler)
        if not any(getattr(h, _HANDLER_MARKER, False) and getattr(h, "stream", None) is sys.stdout
                   for h in logger.handlers):
            stream_handler = logging.StreamHandler(sys.stdout)
            stream_handler.setFormatter(formatter)
            setattr(stream_handler, _HANDLER_MARKER, True)
            logger.addHandler(stream_handler)
        logger.info("Runtime logging initialized: %s", log_path.resolve())
    return log_path.resolve()
