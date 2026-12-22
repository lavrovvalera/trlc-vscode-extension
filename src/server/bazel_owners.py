# *******************************************************************************
# TRLC VSCode Extension
# Copyright (C) 2026 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
#
# This file is part of the TRLC VSCode Extension.
#
# The TRLC VSCode Extension is free software: you can redistribute it
# and/or modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation, either version 3 of
# the License, or (at your option) any later version.
#
# The TRLC VSCode Extension is distributed in the hope that it will be
# useful, but WITHOUT ANY WARRANTY; without even the implied warranty
# of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with TRLC. If not, see <https://www.gnu.org/licenses/>.
# *******************************************************************************

"""Qualify package-local Bazel owners using their resolved parse inputs."""

from collections.abc import Callable, Collection
from dataclasses import dataclass, replace

from .bazel import (
    BazelTarget,
    BazelTargetClosure,
    BazelTargetManager,
    BazelTargetNotFoundError,
    BazelUnavailable,
    normalize_main_label,
)
from .server_config import ServerConfig

GENERIC_OWNER_CLASSES = frozenset({"filegroup", "genrule", "alias"})


@dataclass(frozen=True)
class OwnerCandidate:
    """An owner and its usable closure or its exclusion reason."""

    target: BazelTarget
    closure: BazelTargetClosure | None = None
    exclusion: str | None = None
    query_problem: str | None = None
    missing: bool = False


@dataclass(frozen=True)
class OwnerDiscovery:
    """Last query outcome for an opened file."""

    root: str | None
    outcome: str
    owners: tuple[OwnerCandidate, ...] = ()
    detail: str | None = None
    selected: str | None = None
    removed: str | None = None
    direct_partial: bool = False

    @property
    def eligible(self) -> tuple[OwnerCandidate, ...]:
        """Return usable candidates in default selection order."""
        return tuple(
            owner for owner in self.owners if owner.closure is not None
        )

    def position(self) -> "OwnerPosition | None":
        """Return the selected owner's one-based position among candidates."""
        eligible = self.eligible
        for index, owner in enumerate(eligible, 1):
            if owner.target.label == self.selected:
                return OwnerPosition(owner.target.label, index, len(eligible))
        return None

    def selected_closure(self) -> BazelTargetClosure | None:
        """Return the same closure that qualified the selected owner."""
        return next(
            (
                owner.closure
                for owner in self.eligible
                if owner.target.label == self.selected
            ),
            None,
        )


@dataclass(frozen=True)
class OwnerPosition:
    """An owner and its rank at the time its scope was parsed."""

    label: str
    index: int
    count: int


def select_owner(
    discovery: OwnerDiscovery,
    preferred: str | None,
    resolve: Callable[[str], BazelTargetClosure],
) -> OwnerDiscovery:
    """Choose a usable owner, forgetting definitively stale preferences."""
    eligible = discovery.eligible
    preferred_is_eligible = any(
        owner.target.label == preferred for owner in eligible
    )
    result = replace(
        discovery,
        selected=preferred
        if preferred_is_eligible
        else (eligible[0].target.label if eligible else None),
    )
    if preferred is None or preferred_is_eligible:
        return result
    stale = replace(result, outcome="staleOwner", removed=preferred)
    candidate = next(
        (
            owner
            for owner in discovery.owners
            if owner.target.label == preferred
        ),
        None,
    )
    if candidate:
        return (
            replace(
                result,
                outcome="missingTarget",
                removed=preferred,
                detail=candidate.query_problem,
            )
            if candidate.missing
            else stale
            if candidate.query_problem is None and not discovery.direct_partial
            else result
        )
    if discovery.direct_partial or discovery.outcome == "failed":
        return result
    # A rule can still exist even though it no longer directly owns the file.
    try:
        closure = resolve(preferred)
    except BazelTargetNotFoundError as error:
        return replace(
            result,
            outcome="missingTarget",
            removed=preferred,
            detail="\n".join(filter(None, (str(error), result.detail))),
        )
    except BazelUnavailable as error:
        return replace(
            result,
            outcome="partial" if eligible else "failed",
            detail=str(error),
        )
    return (
        replace(result, outcome="partial", detail=closure.warning)
        if closure.warning
        else stale
    )


def discover_owners(
    manager: BazelTargetManager, path: str, config: ServerConfig
) -> OwnerDiscovery:
    """Find usable owners while keeping clean absence separate from failure."""
    root = manager.workspace_root
    try:
        owners, warning = manager.direct_owners(path)
    except BazelUnavailable as error:
        return OwnerDiscovery(root, "failed", detail=str(error))
    candidates = tuple(
        qualify_owners(
            owners,
            manager.files_for_target,
            config.bazel_rule_classes,
            config.bazel_ignored_owner_classes,
            manager.source_label(path),
        )
    )
    eligible = any(owner.closure for owner in candidates)
    problems = tuple(
        dict.fromkeys(
            filter(
                None, (warning, *(owner.query_problem for owner in candidates))
            )
        )
    )
    if (
        any(owner.missing for owner in candidates)
        and not eligible
        and not warning
    ):
        outcome = "missingTarget"
    elif problems:
        partial = (
            warning
            or eligible
            or any(
                problem.startswith("Bazel query returned partial results")
                for problem in problems
            )
        )
        outcome = "partial" if partial else "failed"
    elif eligible:
        outcome = "success"
    else:
        outcome = "excludedOwners" if candidates else "noOwner"
    return OwnerDiscovery(
        root,
        outcome,
        candidates,
        "\n".join(problems) or None,
        direct_partial=warning is not None,
    )


def qualify_owners(
    targets: Collection[BazelTarget],
    resolve: Callable[[str], BazelTargetClosure],
    rule_classes: Collection[str] | None,
    ignored: Collection[str],
    source_label: str | None = None,
) -> list[OwnerCandidate]:
    """Filter generic rules, then rank eligible closures by size, by whether
    they list the file in ``srcs``, and by label.

    Rules that reference the file only through another attribute (e.g. a
    test's ``data``) are resolved only when no ``srcs`` owner qualifies, so
    opening a file doesn't pay for their often large ``deps()`` queries.
    """
    source = normalize_main_label(source_label) if source_label else None

    def lists_source(target: BazelTarget) -> bool:
        return source is not None and any(
            normalize_main_label(label) == source for label in target.srcs
        )

    result = []
    deferred = []
    for target in sorted(targets, key=lambda target: not lists_source(target)):
        reason = None
        if target.rule_class in GENERIC_OWNER_CLASSES:
            reason = "Generic Bazel rule class"
        elif target.rule_class in ignored:
            reason = "Ignored by bazel.ignoredOwnerClasses"
        elif (
            rule_classes is not None and target.rule_class not in rule_classes
        ):
            reason = "Not allowed by deprecated bazel.ruleClasses"
        if reason:
            result.append(OwnerCandidate(target, exclusion=reason))
        elif lists_source(target) or not any(
            owner.closure and lists_source(owner.target) for owner in result
        ):
            result.append(_qualify(target, resolve))
        else:
            deferred.append(OwnerCandidate(target, exclusion=_NOT_RESOLVED))
    return sorted(
        result + deferred,
        key=lambda owner: (
            owner.closure is None,
            len(owner.closure.files) if owner.closure else 0,
            not lists_source(owner.target),
            owner.target.label,
        ),
    )


_NOT_RESOLVED = "Not resolved: another target lists this file in srcs"


def _qualify(
    target: BazelTarget, resolve: Callable[[str], BazelTargetClosure]
) -> OwnerCandidate:
    try:
        closure = resolve(target.label)
    except BazelUnavailable as error:
        return OwnerCandidate(
            target,
            exclusion=str(error),
            query_problem=str(error),
            missing=isinstance(error, BazelTargetNotFoundError),
        )
    if any(path.endswith(".rsl") for path in closure.files):
        return OwnerCandidate(target, closure, query_problem=closure.warning)
    return OwnerCandidate(
        target,
        exclusion="No source .rsl in the closure",
        query_problem=closure.warning,
    )
