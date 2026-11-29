"""Access lists.

An access list is the set of groups allowed to read something; a caller may read it if they
hold any one of those groups. ``everyone`` is held by every caller. ``*`` (held only by the
curator and administrators) reads everything.

Knowledge derived from several sources must not be readable by anyone who could not read
every one of them, so a derived access list is the *intersection* of its sources' lists, with
``everyone`` acting as the identity. Two disjoint private lists intersect to nothing: such a
unit is visible only to ``*``, which is the safe outcome, and consolidation avoids creating
them by keeping material from disjoint audiences in separate units.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from ..model import ADMIN, EVERYONE


def normalize(acl: Iterable[str]) -> list[str]:
    groups = sorted({g.strip() for g in acl if g and g.strip()})
    return groups


def combine(acls: Iterable[Sequence[str]]) -> list[str]:
    restrictive = [set(a) for a in acls if EVERYONE not in a]
    if not restrictive:
        return [EVERYONE]
    common = set.intersection(*restrictive)
    return sorted(common)


def visible(acl: Sequence[str], groups: Iterable[str]) -> bool:
    held = set(groups) | {EVERYONE}
    if ADMIN in held:
        return True
    return bool(held & set(acl))


def covers(a: Sequence[str], b: Sequence[str]) -> bool:
    """True if everyone who may read ``b`` may also read ``a`` (``a``'s audience ⊇ ``b``'s)."""
    if EVERYONE in a:
        return True
    if EVERYONE in b:
        return False
    return set(a) >= set(b)


def same_audience(a: Sequence[str], b: Sequence[str]) -> bool:
    return covers(a, b) and covers(b, a)


def restricts(target: Sequence[str], addition: Sequence[str]) -> bool:
    """True if folding material readable by ``addition`` into a unit readable by ``target``
    would shrink the unit's audience -- i.e. merging them would hide it from some readers."""
    return set(combine([target, addition])) != set(normalize(target))


def narrow(source_acl: Sequence[str], *restrictions: Sequence[str] | None) -> list[str]:
    """A document's access list: its source's list, narrowed by any permissions the document
    itself carries (a restricted Notion subtree, Confluence page restrictions, Drive sharing).
    Each restriction can only shrink the audience, never widen it."""
    return combine([source_acl, *(r for r in restrictions if r)])
