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
# useful, but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with TRLC. If not, see <https://www.gnu.org/licenses/>.
# *******************************************************************************

"""Qualify package-local Bazel owners using their resolved parse inputs."""

from collections.abc import Callable, Collection
from dataclasses import dataclass

from .bazel import BazelTarget, BazelTargetClosure, BazelUnavailable

GENERIC_OWNER_CLASSES = frozenset({"filegroup", "genrule", "alias"})


@dataclass(frozen=True)
class OwnerCandidate:
    """An owner and its usable closure or its exclusion reason."""

    target: BazelTarget
    closure: BazelTargetClosure | None = None
    exclusion: str | None = None
    query_problem: str | None = None


def qualify_owners(
    targets: Collection[BazelTarget],
    resolve: Callable[[str], BazelTargetClosure],
    rule_classes: Collection[str] | None,
    ignored: Collection[str],
) -> list[OwnerCandidate]:
    """Filter generic rules, then rank eligible closures by size and label."""
    result = []
    for target in targets:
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
            continue
        try:
            closure = resolve(target.label)
        except BazelUnavailable as error:
            result.append(
                OwnerCandidate(
                    target, exclusion=str(error), query_problem=str(error)
                )
            )
            continue
        if any(path.endswith(".rsl") for path in closure.files):
            result.append(
                OwnerCandidate(target, closure, query_problem=closure.warning)
            )
        else:
            result.append(
                OwnerCandidate(
                    target,
                    exclusion="No source .rsl in the closure",
                    query_problem=closure.warning,
                )
            )
    return sorted(
        result,
        key=lambda owner: (
            owner.closure is None,
            len(owner.closure.files) if owner.closure else 0,
            owner.target.label,
        ),
    )
