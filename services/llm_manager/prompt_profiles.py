"""Load versioned prompt profiles for System 1 and reasoning inference."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path


PROFILE_NAME = re.compile(r"^[a-z0-9_-]+$")
PROFILE_DIR = Path(
    os.getenv("LLM_PROMPT_PROFILE_DIR", str(Path(__file__).with_name("profiles")))
)
ACTIVE_PROFILE_NAME = os.getenv("LLM_PROMPT_PROFILE", "redfish").strip().lower()


def load_profile(name: str) -> dict:
    normalized = name.strip().lower()
    if not PROFILE_NAME.fullmatch(normalized):
        raise ValueError(f"Invalid prompt profile name: {name!r}")
    path = PROFILE_DIR / f"{normalized}.json"
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        available = ", ".join(item["id"] for item in available_profiles()) or "none"
        raise ValueError(
            f"Unknown prompt profile {normalized!r}; available: {available}"
        ) from error
    for key in ("id", "label", "description", "system_one", "reasoning"):
        if key not in profile:
            raise ValueError(f"Prompt profile {normalized!r} is missing {key!r}")
    if profile["id"] != normalized:
        raise ValueError(f"Prompt profile filename and id differ: {normalized!r}")
    return profile


def available_profiles() -> list[dict]:
    profiles = []
    for path in sorted(PROFILE_DIR.glob("*.json")):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            profiles.append({
                "id": str(value["id"]),
                "label": str(value["label"]),
                "description": str(value.get("description", "")),
            })
        except (KeyError, TypeError, json.JSONDecodeError):
            continue
    return profiles


def select_fields(value: dict, fields: list[str] | tuple[str, ...]) -> dict:
    return {field: value.get(field, "") for field in fields}


ACTIVE_PROFILE = load_profile(ACTIVE_PROFILE_NAME)


def profile_for_event(event: dict) -> dict:
    """Select a prompt profile from source metadata, with the configured default as fallback."""
    source_type = str(event.get("source_type") or "").strip().lower()
    if source_type:
        try:
            return load_profile(source_type)
        except ValueError:
            pass
    return ACTIVE_PROFILE


def profile_summary(profile: dict | None = None) -> dict:
    profile = profile or ACTIVE_PROFILE
    return {
        "id": profile["id"],
        "label": profile["label"],
        "description": profile["description"],
    }
