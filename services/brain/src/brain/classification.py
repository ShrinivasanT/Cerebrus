"""Classification level resolution from folder rules (pure; no I/O)."""

from collections.abc import Mapping, Sequence


def resolve_level(
    parents: Sequence[str],
    folder_parents: Mapping[str, Sequence[str]],
    rules: Mapping[str, str],
    default: str,
    *,
    max_depth: int = 50,
) -> str:
    """Walk ancestors breadth-first and return the level of the nearest rule.

    A rule on the document's direct parent beats one on a grandparent. When several folders at
    the same depth have rules, the lexicographically-first folder id wins (deterministic).
    Cycles are broken with a visited set and the walk stops after `max_depth` levels.
    """
    frontier = sorted(set(parents))
    seen: set[str] = set()
    depth = 0
    while frontier and depth < max_depth:
        matches = [f for f in frontier if f in rules]
        if matches:
            return rules[min(matches)]
        seen.update(frontier)
        nxt: set[str] = set()
        for folder in frontier:
            nxt.update(p for p in folder_parents.get(folder, ()) if p not in seen)
        frontier = sorted(nxt)
        depth += 1
    return default
