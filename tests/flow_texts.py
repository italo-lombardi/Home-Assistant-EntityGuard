"""English flow-line templates for tests that call _build_summary directly."""

from __future__ import annotations

import json
from pathlib import Path

_STRINGS = Path(__file__).parents[1] / "custom_components/entity_guard/strings.json"

EN_TEXTS = {
    f"component.entity_guard.exceptions.{key}.message": value["message"]
    for key, value in json.loads(_STRINGS.read_text(encoding="utf-8"))[
        "exceptions"
    ].items()
}
