"""The stacks the Factory builds with.

A stack is a known-good project shape: its languages, how it is laid out, how its tests
run and what gets delivered. Building on a few well-understood stacks is what makes the
later stages (build, test, package) reliable, so the architecture stage picks one of
these rather than inventing a new setup per app.

Each stack is a stack pack (``ymer.factory.packs``): a folder of data, not code, so new
stacks are added by adding a pack. ``STACKS`` maps each stack key to its newest pack and
keeps working for code written before packs.
"""

from collections.abc import Iterator, Mapping

from ymer.factory.packs import Pack, catalog

# A stack is the newest version of a pack; packs have the same fields stacks had.
Stack = Pack


class _Stacks(Mapping[str, Pack]):
    """Read-only view of the catalog: stack key -> its newest pack."""

    def __getitem__(self, key: str) -> Pack:
        pack = catalog().latest(key) if isinstance(key, str) else None
        if pack is None:
            raise KeyError(key)
        return pack

    def __iter__(self) -> Iterator[str]:
        return iter(catalog().keys())

    def __len__(self) -> int:
        return len(catalog().keys())

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and catalog().latest(key) is not None


STACKS: Mapping[str, Pack] = _Stacks()


def stacks_json() -> list[dict]:
    return catalog().describe()
