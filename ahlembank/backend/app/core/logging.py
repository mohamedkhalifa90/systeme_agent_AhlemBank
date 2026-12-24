"""Application logging configuration."""

import logging


def configure_logging(level: str = "INFO") -> None:
    """Configure consistent application-wide logging without external dependencies."""
    resolved_level = getattr(logging, level.strip().upper(), logging.INFO)
    root_logger = logging.getLogger()

    if not root_logger.handlers:
        logging.basicConfig(
            level=resolved_level,
            format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        )
    else:
        root_logger.setLevel(resolved_level)
