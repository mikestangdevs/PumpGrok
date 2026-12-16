"""Config versions already written next to a ledger. Local files only."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from deskeval.errors import LedgerError

_WALK = 3
_YAML_VERSION = re.compile(r"""(?m)^config_version:\s*["']([^"']+)["']\s*$""")
_CHANGELOG_VERSION = re.compile(
    r"""config_version\s*[:=]\s*["']([^"']+)["']""",
)

_PUMP_TOML = Path("src/pumpgrok/config/paper_funnel.toml")
_HL_YAML = Path("hlpaper/config/default.yaml")
_OI_YAML = Path("oishadow/config/default.yaml")
_CHANGELOG = Path("CHANGELOG.md")


def find_up(start: Path, relative: Path) -> Path | None:
    """First ``relative`` file within a few parents of ``start``."""
    current = start.resolve().parent
    for _ in range(_WALK):
        candidate = current / relative
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None


def changelog_versions(ledger: Path) -> set[str]:
    """``config_version`` stamps written in a nearby CHANGELOG."""
    path = find_up(ledger, _CHANGELOG)
    if path is None:
        return set()
    text = path.read_text(encoding="utf-8", errors="replace")
    return set(_CHANGELOG_VERSION.findall(text))


def pump_history(ledger: Path) -> tuple[set[str], dict[str, str], set[str], str | None]:
    """Versions, sleeve map, baseline versions, and the current baseline stamp."""
    path = find_up(ledger, _PUMP_TOML)
    versions = changelog_versions(ledger)
    if path is None:
        return versions, {}, set(), None
    raw = _load_toml(path)
    sleeves = _sleeves(raw.get("sleeves"))
    s0, current = _baseline_versions(raw.get("funnel"))
    versions |= s0
    versions |= set(sleeves)
    return versions, sleeves, s0, current


def yaml_version(ledger: Path, relative: Path) -> set[str]:
    """The single ``config_version`` line in a desk yaml file, plus the changelog."""
    versions = changelog_versions(ledger)
    path = find_up(ledger, relative)
    if path is None:
        return versions
    text = path.read_text(encoding="utf-8", errors="replace")
    match = _YAML_VERSION.search(text)
    if match is not None:
        versions.add(match.group(1))
    return versions


def hl_versions(ledger: Path) -> tuple[set[str], str | None]:
    """Hyperliquid paper config history and its current stamp, when the file is present."""
    versions = yaml_version(ledger, _HL_YAML)
    path = find_up(ledger, _HL_YAML)
    current = _current_yaml(path)
    if current is not None:
        versions.add(current)
    return versions, current


def oi_versions(ledger: Path) -> tuple[set[str], str | None]:
    """OI-shadow config history and its current stamp, when the file is present."""
    versions = yaml_version(ledger, _OI_YAML)
    path = find_up(ledger, _OI_YAML)
    current = _current_yaml(path)
    if current is not None:
        versions.add(current)
    return versions, current


def _load_toml(path: Path) -> dict[str, object]:
    try:
        loaded = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise LedgerError(f"config history is not readable: {path.name}") from exc
    return loaded


def _baseline_versions(funnel: object) -> tuple[set[str], str | None]:
    if not isinstance(funnel, dict):
        return set(), None
    found: set[str] = set()
    current = _text(funnel.get("config_version"))
    if current is not None:
        found.add(current)
    counted = funnel.get("count_versions")
    if isinstance(counted, list):
        found.update(item.strip() for item in counted if isinstance(item, str) and item.strip())
    return found, current


def _sleeves(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    mapping: dict[str, str] = {}
    for sleeve_id, body in raw.items():
        if not isinstance(body, dict):
            continue
        version = _text(body.get("config_version"))
        if version is not None:
            mapping[version] = str(sleeve_id)
    return mapping


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return stripped


def _current_yaml(path: Path | None) -> str | None:
    if path is None:
        return None
    match = _YAML_VERSION.search(path.read_text(encoding="utf-8", errors="replace"))
    if match is None:
        return None
    return match.group(1)
