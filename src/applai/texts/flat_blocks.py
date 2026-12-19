"""A one-page form's flat experience and education blocks: fields with no section whose labels
start with « Expérience » or « Formation », which Filling plans from the CV source and
workday.yaml (applai.form.filling) and Drafting never asks the candidate about."""

from dataclasses import dataclass
from itertools import groupby
from typing import Any

from applai.text import fold


@dataclass(frozen=True)
class FlatBlock:
    """The first block of a run of fields of one kind: size fields from start."""

    kind: str  # "experience" or "education"
    start: int
    size: int


def _kind(field: dict[str, Any]) -> str | None:
    first = fold(field["label"]).partition(" ")[0]
    if field.get("section"):
        return None  # the add-another path's
    if first in ("experience", "experiences"):
        return "experience"
    return "education" if first in ("formation", "education") else None


def flat_blocks(fields: list[dict[str, Any]]) -> list[FlatBlock]:
    """Each run of consecutive fields with no section whose folded label starts with
    « expérience » or « formation » (education), its first block: it ends before the run's first
    label comes again."""
    found: list[FlatBlock] = []
    kinds = [_kind(field) for field in fields]
    for kind, run in groupby(range(len(fields)), key=lambda i: kinds[i]):
        if kind:
            indices = list(run)
            labels = [fields[i]["label"] for i in indices]
            size = next((k for k in range(1, len(labels)) if labels[k] == labels[0]), len(labels))
            found.append(FlatBlock(kind, indices[0], size))
    return found


def flat_indices(fields: list[dict[str, Any]]) -> set[int]:
    """The indices of the fields of every flat block."""
    return {i for b in flat_blocks(fields) for i in range(b.start, b.start + b.size)}
