#!/usr/bin/env python3
"""Export/import private Silo Forecast state and generated installation settings."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile
import zipfile

MODEL_NAME = "pellet_weather_model.json"
SETTINGS_NAME = "woody_monitor_forecast_settings.json"
MAX_MODEL_BYTES = 2_000_000
MAX_SETTINGS_BYTES = 64_000


def export_state(model: Path, settings: Path | None, output: Path) -> None:
    if model.is_symlink() or not model.is_file():
        raise ValueError("Model state must be a regular file")
    raw_model = model.read_bytes()
    if len(raw_model) > MAX_MODEL_BYTES or not isinstance(json.loads(raw_model), dict):
        raise ValueError("Model state is too large or invalid JSON")
    raw_settings = None
    if settings:
        if settings.is_symlink() or not settings.is_file():
            raise ValueError("Settings must be a regular file")
        raw_settings = settings.read_bytes()
        if len(raw_settings) > MAX_SETTINGS_BYTES or not isinstance(json.loads(raw_settings), dict):
            raise ValueError("Settings are too large or invalid JSON")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MODEL_NAME, raw_model)
        if raw_settings is not None:
            archive.writestr(SETTINGS_NAME, raw_settings)
    os.chmod(output, 0o600)


def import_state(archive_path: Path, output_dir: Path, force: bool = False) -> list[Path]:
    if archive_path.is_symlink() or not archive_path.is_file():
        raise ValueError("Archive must be a regular file")
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        allowed = {MODEL_NAME, SETTINGS_NAME}
        if not names or not names <= allowed or len(names) != len(members):
            raise ValueError("Archive contains unexpected or duplicate files")
        contents = {}
        for member in members:
            if member.is_dir() or member.file_size > (MAX_MODEL_BYTES if member.filename == MODEL_NAME else MAX_SETTINGS_BYTES):
                raise ValueError("Archive member is invalid or too large")
            contents[member.filename] = archive.read(member)
    model = json.loads(contents[MODEL_NAME])
    if not isinstance(model, dict) or not isinstance(model.get("version"), int):
        raise ValueError("Model state has an unsupported structure")
    if SETTINGS_NAME in contents:
        settings = json.loads(contents[SETTINGS_NAME])
        if not isinstance(settings, dict) or settings.get("version") != 1:
            raise ValueError("Installation settings have an unsupported structure")
    output_dir = output_dir.expanduser().resolve()
    destinations = {output_dir / MODEL_NAME: contents[MODEL_NAME]}
    if SETTINGS_NAME in contents:
        destinations[output_dir / SETTINGS_NAME] = contents[SETTINGS_NAME]
    conflicts = [str(path) for path in destinations if path.exists() and not force]
    if conflicts:
        raise FileExistsError("Refusing to overwrite existing files; use --force after making a backup: " + ", ".join(conflicts))
    written = []
    for path, data in destinations.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            raise ValueError("Refusing to write through a symlink: " + str(path))
        fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".pending", dir=path.parent)
        pending = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(pending, 0o600)
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)
        written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    exp = sub.add_parser("export")
    exp.add_argument("--model", type=Path, default=Path("/config/pellet_weather_model.json"))
    exp.add_argument("--settings", type=Path, default=Path("/config/woody_monitor_forecast_settings.json"))
    exp.add_argument("--output", type=Path, required=True)
    imp = sub.add_parser("import")
    imp.add_argument("--archive", type=Path, required=True)
    imp.add_argument("--output-dir", type=Path, default=Path("/config"))
    imp.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "export":
            export_state(args.model, args.settings if args.settings.exists() else None, args.output)
            print("Private forecast state exported. Keep the archive encrypted and out of GitHub.")
        else:
            for path in import_state(args.archive, args.output_dir, args.force):
                print(path)
            print("Recorder history is not included; use a private full Home Assistant backup to preserve graphs.")
    except (OSError, ValueError, zipfile.BadZipFile, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
