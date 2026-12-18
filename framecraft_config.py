"""Read server settings from the process environment and Framecraft's own .env."""
import os
from collections import ChainMap
from pathlib import Path

from dotenv import dotenv_values

ENV_FILE = Path(__file__).resolve().with_name(".env")


def project_settings():
    try:
        saved = dotenv_values(ENV_FILE, interpolate=False)
    except (OSError, UnicodeError):
        saved = {}
    return ChainMap(os.environ, saved)
