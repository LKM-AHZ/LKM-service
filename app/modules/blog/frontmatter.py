"""Parse optional Markdown metadata without a filesystem dependency."""

from typing import Any, cast

import yaml


def parse_frontmatter(content: str) -> dict[str, Any]:
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    end = next(
        (i for i, line in enumerate(lines[1:], start=1) if line.strip() == "---"),
        None,
    )
    if end is None:
        return {}
    try:
        data = yaml.safe_load("\n".join(lines[1:end]))
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}
    except yaml.YAMLError:
        return {}
