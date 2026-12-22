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
"""Unit tests for owner qualification and selection in :mod:`server.bazel_owners`."""

# pylint: disable=missing-class-docstring,missing-function-docstring

import pytest

from server.bazel import (
    BazelQueryError,
    BazelTarget,
    BazelTargetClosure,
    BazelTargetNotFoundError,
)
from server.bazel_owners import (
    OwnerCandidate,
    OwnerDiscovery,
    qualify_owners,
    select_owner,
)

SOURCE = "//pkg:item.trlc"
SCHEMA = "/ext/schema.rsl"


def _target(name, srcs=(), rule_class="_private_rule"):
    return BazelTarget(
        label=f"//pkg:{name}",
        package="pkg",
        name=name,
        rule_class=rule_class,
        srcs=list(srcs),
    )


def _closure(*files):
    return BazelTargetClosure(list(files))


def _resolver(closures):
    calls = []

    def resolve(label):
        calls.append(label)
        result = closures[label]
        if isinstance(result, Exception):
            raise result
        return result

    return resolve, calls


class TestQualifyOwners:
    def test_data_only_owner_is_not_resolved_when_a_srcs_owner_qualifies(
        self,
    ):
        resolve, calls = _resolver(
            {"//pkg:req": _closure("/pkg/item.trlc", SCHEMA)}
        )
        owners = qualify_owners(
            [_target("a_test"), _target("req", [SOURCE])],
            resolve,
            None,
            (),
            SOURCE,
        )
        assert calls == ["//pkg:req"]
        assert [o.target.label for o in owners] == [
            "//pkg:req",
            "//pkg:a_test",
        ]
        assert owners[1].closure is None
        assert owners[1].exclusion.startswith("Not resolved")

    def test_data_only_owner_is_resolved_when_no_srcs_owner_qualifies(self):
        resolve, calls = _resolver(
            {
                "//pkg:req": _closure("/pkg/item.trlc"),
                "//pkg:a_test": _closure("/pkg/item.trlc", SCHEMA),
            }
        )
        owners = qualify_owners(
            [_target("a_test"), _target("req", [SOURCE])],
            resolve,
            None,
            (),
            SOURCE,
        )
        assert calls == ["//pkg:req", "//pkg:a_test"]
        assert [o.target.label for o in owners if o.closure] == [
            "//pkg:a_test"
        ]

    def test_custom_attribute_owners_are_all_resolved_and_ranked_by_size(
        self,
    ):
        resolve, calls = _resolver(
            {
                "//pkg:big": _closure("/pkg/item.trlc", "/pkg/x.trlc", SCHEMA),
                "//pkg:small": _closure("/pkg/item.trlc", SCHEMA),
            }
        )
        owners = qualify_owners(
            [_target("big"), _target("small")], resolve, None, (), SOURCE
        )
        assert sorted(calls) == ["//pkg:big", "//pkg:small"]
        assert [o.target.label for o in owners] == ["//pkg:small", "//pkg:big"]

    def test_srcs_owner_wins_an_equal_closure_tie_over_label_order(self):
        closure = _closure("/pkg/item.trlc", SCHEMA)
        resolve, _ = _resolver({"//pkg:a": closure, "//pkg:z": closure})
        owners = qualify_owners(
            [_target("a"), _target("z", ["@@//pkg:item.trlc"])],
            resolve,
            None,
            (),
            SOURCE,
        )
        assert owners[0].target.label == "//pkg:z"


def _discovery(*owners, outcome="success", direct_partial=False):
    return OwnerDiscovery(
        "/ws", outcome, tuple(owners), direct_partial=direct_partial
    )


ELIGIBLE = OwnerCandidate(_target("req"), _closure("/pkg/item.trlc", SCHEMA))
EXCLUDED = OwnerCandidate(_target("old"), exclusion="No source .rsl")
MISSING = OwnerCandidate(
    _target("gone"), exclusion="gone", query_problem="gone", missing=True
)


@pytest.mark.parametrize(
    ("discovery", "preferred", "resolved", "expected"),
    [
        (_discovery(ELIGIBLE), None, None, ("success", "//pkg:req", None)),
        (
            _discovery(ELIGIBLE),
            "//pkg:req",
            None,
            ("success", "//pkg:req", None),
        ),
        (
            _discovery(ELIGIBLE, EXCLUDED),
            "//pkg:old",
            None,
            ("staleOwner", "//pkg:req", "//pkg:old"),
        ),
        (
            _discovery(ELIGIBLE, MISSING),
            "//pkg:gone",
            None,
            ("missingTarget", "//pkg:req", "//pkg:gone"),
        ),
        (
            _discovery(ELIGIBLE),
            "//pkg:elsewhere",
            BazelTargetNotFoundError("no such target"),
            ("missingTarget", "//pkg:req", "//pkg:elsewhere"),
        ),
        (
            _discovery(ELIGIBLE),
            "//pkg:elsewhere",
            _closure(SCHEMA),
            ("staleOwner", "//pkg:req", "//pkg:elsewhere"),
        ),
        (
            _discovery(ELIGIBLE),
            "//pkg:elsewhere",
            BazelQueryError("timeout"),
            ("partial", "//pkg:req", None),
        ),
        (
            _discovery(ELIGIBLE, outcome="partial", direct_partial=True),
            "//pkg:elsewhere",
            None,
            ("partial", "//pkg:req", None),
        ),
    ],
    ids=[
        "default",
        "preferred-eligible",
        "preferred-excluded",
        "preferred-missing",
        "preferred-deleted-elsewhere",
        "preferred-no-longer-owner",
        "preferred-query-failed",
        "partial-owner-query-keeps-choice",
    ],
)
def test_select_owner(discovery, preferred, resolved, expected):
    resolve, _ = _resolver({preferred: resolved} if preferred else {})
    result = select_owner(discovery, preferred, resolve)
    assert (result.outcome, result.selected, result.removed) == expected
