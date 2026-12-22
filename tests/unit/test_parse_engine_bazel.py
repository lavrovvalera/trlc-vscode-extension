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
"""Unit tests for Bazel closure reuse in :meth:`server.parse_engine.ParseEngine._build_vsm`."""

# pylint: disable=missing-function-docstring,protected-access

from unittest.mock import MagicMock, patch

import pytest

from server.bazel import BazelTarget, BazelTargetClosure
from server.bazel_owners import OwnerCandidate, OwnerDiscovery
from server.context_store import ContextStore
from server.parse_engine import ParseEngine
from server.scope_strategies import BazelScopeStrategy
from server.server_config import ParseMode, ServerConfig
from server.token_utils import encode_scope_id, path_from_uri


@pytest.fixture(name="ls_stub")
def fixture_ls_stub():
    """Minimal language-server stub with the attributes ParseEngine uses."""
    ls = MagicMock()
    ls.fh.files = {}
    ls.workspace.folders = {}
    ls.store = ContextStore()
    return ls


@pytest.fixture(name="engine")
def fixture_engine(ls_stub):
    """A ParseEngine whose worker thread is never started."""
    return ParseEngine(ls_stub)


class TestBazelClosureReuse:
    """_build_vsm reuses the closure that qualified the selected owner only
    when that owner is the scope's own target."""

    URI = "file:///ws/pkg/item.trlc"

    def _build(self, engine, ls_stub, scope_label):
        closure = BazelTargetClosure(["/ws/pkg/item.trlc", "/ws/s.rsl"])
        ls_stub.get_config_for_uri = MagicMock(
            return_value=ServerConfig(parse_mode=ParseMode.BAZEL)
        )
        ls_stub.bazel_discovery = {
            self.URI: OwnerDiscovery(
                "/ws",
                "success",
                (
                    OwnerCandidate(
                        BazelTarget("//pkg:req", "pkg", "req", "_rule"),
                        closure,
                    ),
                ),
                selected="//pkg:req",
            )
        }
        scope_id = encode_scope_id(
            "file:///ws",
            BazelScopeStrategy.scope_segment(scope_label, "/ws"),
        )
        with (
            patch.object(BazelScopeStrategy, "register_closure") as register,
            patch.object(
                BazelScopeStrategy, "discover", return_value=None
            ) as discover,
        ):
            engine._build_vsm(scope_id, self.URI)
        return register, discover, closure

    def test_matching_scope_reuses_the_qualifying_closure(
        self, engine, ls_stub
    ):
        register, discover, closure = self._build(engine, ls_stub, "//pkg:req")
        assert register.call_args.args[2] == closure.files
        discover.assert_not_called()

    def test_other_scope_runs_its_own_discovery(self, engine, ls_stub):
        register, discover, _ = self._build(engine, ls_stub, "//pkg:other")
        register.assert_not_called()
        discover.assert_called_once()


@pytest.mark.parametrize("covered", [True, False])
def test_source_change_rebinds_only_when_bazel_discovery_covers_it(
    engine, ls_stub, covered
):
    """Creating or deleting a source outside any cached Bazel discovery
    (e.g. in a non-Bazel folder) must not force a rebind of every file."""
    ls_stub.bazel_cache.invalidate_source.return_value = covered
    ls_stub.fh.snapshot.return_value = {}
    engine.queue_event("bazel_source", "file:///ws/pkg/new.trlc")
    with (
        patch.object(engine, "_bind_open_files") as bind,
        patch.object(engine, "validate"),
    ):
        engine._drain_and_validate()
    ls_stub.bazel_cache.invalidate_source.assert_called_once_with(
        path_from_uri("file:///ws/pkg/new.trlc")
    )
    assert bind.called is covered
