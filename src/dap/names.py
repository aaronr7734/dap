"""Matching what the user typed against device and channel names."""

from collections.abc import Callable, Iterable


def find_by_name[T](spec: str, items: Iterable[T], name: Callable[[T], str]) -> T | None:
    """Return the item whose name matches `spec` exactly (ignoring case), or
    failing that the first whose name contains it."""
    items = list(items)
    spec = spec.lower()
    exact = next((i for i in items if name(i).lower() == spec), None)
    return exact or next((i for i in items if spec in name(i).lower()), None)
