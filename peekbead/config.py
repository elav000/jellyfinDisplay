import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def data_dir() -> Path:
    custom_dir = os.environ.get("PEEKBEAD_HOME")
    if custom_dir:
        return Path(custom_dir).expanduser()
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config_home / "peekbead"


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise TypeError(f"Expected a JSON object in {path.name}.")
    return value


def load(path: Path) -> dict:
    try:
        return read_json(path)
    except (OSError, TypeError, ValueError):
        logging.getLogger("uvicorn.error").warning("Could not read %s.", path.name)
        return {}


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # NamedTemporaryFile creates a 0600 file. Replace the old copy atomically.
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        temporary = Path(file.name)
        try:
            json.dump(value, file, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
