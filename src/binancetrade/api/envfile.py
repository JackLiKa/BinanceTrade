"""Small .env writer shared by admin settings (no exchange coupling)."""

from __future__ import annotations

from pathlib import Path


def write_env_file(path: Path, updates: dict[str, str | None]) -> None:
    """Update/remove simple KEY=VALUE lines while preserving other content."""
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    keys = set(updates)
    kept: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else None
        if key in keys:
            continue
        kept.append(line)
    rendered = [
        f"{key}={value}"
        for key, value in updates.items()
        if value is not None
    ]
    text = "\n".join([*kept, *rendered]).rstrip() + "\n"
    path.write_text(text, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
