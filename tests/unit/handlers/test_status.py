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
"""Unit tests for trlc_lsp.handlers.status."""

# pylint: disable=missing-class-docstring,missing-function-docstring
# Test classes are thin scenario groupings; each test method documents
# its own scenario via a Given/When/Then docstring or inline comment.

# pylint: disable=redefined-outer-name  # pytest fixture names must match the fixture function name for injection

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import call, patch

import pytest
from lsprotocol.types import Diagnostic, DiagnosticSeverity, Position, Range

from server.bazel import BazelTarget, BazelTargetClosure
from server.bazel_owners import OwnerCandidate, OwnerDiscovery, OwnerPosition
from server.handlers import status as status_mod
from server.parse_context import ParseResult
from server.server_config import ParseMode
from server.token_utils import uri_from_file


def _diagnostic(severity):
    return Diagnostic(
        range=Range(Position(0, 0), Position(0, 1)),
        message="x",
        severity=severity,
    )


@pytest.fixture
def scope_status_fn(fake_ls):
    """The registered trlc/scopeStatus handler."""
    status_mod.register(fake_ls)
    return fake_ls.get_handler(status_mod.SCOPE_STATUS_METHOD)


@pytest.fixture
def scope_files_fn(fake_ls):
    """The registered trlc/scopeFiles handler."""
    status_mod.register(fake_ls)
    return fake_ls.get_handler(status_mod.SCOPE_FILES_METHOD)


@pytest.fixture
def scope_details_fn(fake_ls):
    """The registered trlc/scopeDetails handler."""
    status_mod.register(fake_ls)
    return fake_ls.get_handler(status_mod.SCOPE_DETAILS_METHOD)


def test_explain_distinguishes_pending_selection_from_published_scope(
    fake_ls, rsl_path
):
    uri = uri_from_file(rsl_path)
    fake_ls.config = replace(fake_ls.config, parse_mode=ParseMode.BAZEL)
    status_mod.register(fake_ls)
    context = fake_ls.get_context_for_uri(uri)
    context.parse_mode = ParseMode.BAZEL
    context.result = replace(
        context.snapshot(),
        parse_mode=ParseMode.BAZEL,
        bazel_owners={uri: OwnerPosition("//:old", 1, 2)},
    )
    fake_ls.bazel_discovery[uri] = OwnerDiscovery(
        "/root",
        "partial",
        (
            OwnerCandidate(
                BazelTarget("//:new", "", "new", "_rule", macro="macro"),
                BazelTargetClosure([rsl_path]),
            ),
            OwnerCandidate(
                BazelTarget("//:decoy", "", "decoy", "filegroup"),
                exclusion="Generic Bazel rule class",
            ),
        ),
        detail="Some dependencies failed",
        selected="//:new",
    )
    params = status_mod.ScopeStatusParams(uri)
    explained = fake_ls.get_handler(status_mod.BAZEL_SCOPE_METHOD)(
        fake_ls, params
    )
    assert explained["outcome"] == "partial"
    assert explained["selectedOwner"] == "//:new"
    assert explained["publishedOwner"] == "//:old"
    assert explained["owners"] == [
        {
            "label": "//:new",
            "ruleClass": "_rule",
            "macro": "macro",
            "closureSize": 1,
            "exclusion": None,
        },
        {
            "label": "//:decoy",
            "ruleClass": "filegroup",
            "macro": None,
            "closureSize": None,
            "exclusion": "Generic Bazel rule class",
        },
    ]
    status = fake_ls.get_handler(status_mod.SCOPE_STATUS_METHOD)(
        fake_ls, params
    )
    assert status["bazelOwner"] == {"label": "//:old", "index": 1, "count": 2}
    select = fake_ls.get_handler(status_mod.SET_BAZEL_OWNER_METHOD)
    with patch.object(fake_ls, "queue_event") as queue:
        assert not select(
            fake_ls, status_mod.BazelOwnerParams(uri, "//:decoy")
        )
        assert select(fake_ls, status_mod.BazelOwnerParams(uri, "//:new"))
        assert select(fake_ls, status_mod.BazelOwnerParams(uri))
        assert queue.call_args_list == [
            call("bazel_owner", uri, "//:new"),
            call("bazel_owner", uri, None),
        ]


def test_reset_clears_saved_owner_outside_bazel_mode(fake_ls):
    status_mod.register(fake_ls)
    uri = "file:///pkg/file.trlc"
    fake_ls.config = replace(fake_ls.config, parse_mode=ParseMode.REPO)
    select = fake_ls.get_handler(status_mod.SET_BAZEL_OWNER_METHOD)
    with patch.object(fake_ls, "queue_event") as queue:
        assert not select(fake_ls, status_mod.BazelOwnerParams(uri, "//:x"))
        assert select(fake_ls, status_mod.BazelOwnerParams(uri))
        assert queue.call_args_list == [call("bazel_owner", uri, None)]


class TestScopeStatus:
    def test_bound_file_without_a_published_parse_is_not_parsed(
        self, fake_ls, scope_status_fn, scope_details_fn, rsl_path
    ):
        uri = uri_from_file(rsl_path)
        context = fake_ls.get_context_for_uri(uri)
        context.result = replace(context.snapshot(), parse_mode=None)
        params = status_mod.ScopeStatusParams(uri)

        assert scope_status_fn(fake_ls, params) is None
        assert scope_details_fn(fake_ls, params) == {
            "status": None,
            "files": [],
        }

    def test_unbound_bazel_file_reports_source_without_a_published_owner(
        self, fake_ls, scope_status_fn
    ):
        uri = "file:///open.trlc"
        fake_ls.fh.update_files(uri, "")
        fake_ls.config = replace(
            fake_ls.config,
            parse_mode=ParseMode.BAZEL,
            scope_source_origin="chosen",
        )
        status = scope_status_fn(fake_ls, status_mod.ScopeStatusParams(uri))
        assert status["parseMode"] == "bazel"
        assert status["scopeSourceOrigin"] == "chosen"
        assert status["scopeId"] == ""
        assert not status.get("bazelOwner")

    def test_returns_none_for_uri_outside_any_scope(
        self, fake_ls, scope_status_fn
    ):
        """An unopened/unknown URI has no scope."""
        params = status_mod.ScopeStatusParams(uri="file:///not/opened.trlc")
        result = scope_status_fn(fake_ls, params)
        assert result is None

    def test_returns_scope_details_for_an_open_uri(
        self, fake_ls, scope_status_fn, rsl_path
    ):
        """A known uri reports its scope's mode, file count, and open count."""
        uri = uri_from_file(rsl_path)
        params = status_mod.ScopeStatusParams(uri=uri)

        result = scope_status_fn(fake_ls, params)

        assert result["scopeId"] == "test-scope"
        assert result["parseMode"] == ParseMode.WORKSPACE.value
        assert result["verifyMode"] is False
        # fake_ls's fixture context has two files (rsl + trlc) and both are
        # opened via ls.open_scope, so both counts land on 2.
        assert result["fileCount"] == 2
        assert result["openFileCount"] == 2
        assert result["errorCount"] == 0
        assert result["warningCount"] == 0

    def test_counts_diagnostics_by_severity(
        self, fake_ls, scope_status_fn, rsl_path, trlc_path
    ):
        """Error/warning counts are tallied across every file in the scope."""
        uri = uri_from_file(rsl_path)
        context = fake_ls.get_context_for_uri(uri)
        context.result = ParseResult(
            vsm=context.snapshot().vsm,
            parse_mode=ParseMode.WORKSPACE,
            diagnostics={
                uri_from_file(rsl_path): [
                    _diagnostic(DiagnosticSeverity.Error),
                    _diagnostic(DiagnosticSeverity.Warning),
                ],
                uri_from_file(trlc_path): [
                    _diagnostic(DiagnosticSeverity.Warning),
                ],
            },
        )

        result = scope_status_fn(
            fake_ls, status_mod.ScopeStatusParams(uri=uri)
        )

        assert result["errorCount"] == 1
        assert result["warningCount"] == 2

    @pytest.mark.parametrize("verify_mode", [False, True])
    def test_reports_verify_flag_from_published_parse(
        self, fake_ls, scope_status_fn, rsl_path, verify_mode
    ):
        """A setting change must not relabel diagnostics from an older parse."""
        uri = uri_from_file(rsl_path)
        context = fake_ls.get_context_for_uri(uri)
        context.result = ParseResult(
            vsm=SimpleNamespace(all_files={}, verify_mode=verify_mode),
            parse_mode=ParseMode.WORKSPACE,
            scope_source_origin="chosen",
        )
        fake_ls.config = replace(
            fake_ls.config,
            parse_mode=ParseMode.DIRECTORY,
            verify_mode=not verify_mode,
        )

        result = scope_status_fn(
            fake_ls, status_mod.ScopeStatusParams(uri=uri_from_file(rsl_path))
        )

        assert result["parseMode"] == ParseMode.WORKSPACE.value
        assert result["scopeSourceOrigin"] == "chosen"
        assert result["verifyMode"] is verify_mode

    def test_fallback_reason_is_none_when_no_fallback_happened(
        self, fake_ls, scope_status_fn, rsl_path
    ):
        result = scope_status_fn(
            fake_ls, status_mod.ScopeStatusParams(uri=uri_from_file(rsl_path))
        )
        assert result["fallbackReason"] is None

    def test_reports_the_fallback_reason_when_set(
        self, fake_ls, scope_status_fn, rsl_path
    ):
        """When BAZEL mode's discover() fell back to a different strategy
        this cycle, the reason is surfaced so the status bar can show it —
        not silently reported as if the configured mode ran normally."""
        uri = uri_from_file(rsl_path)
        context = fake_ls.get_context_for_uri(uri)
        context.result = ParseResult(
            vsm=context.snapshot().vsm,
            parse_mode=ParseMode.BAZEL,
            fallback_reason="No TRLC targets found in Bazel query",
        )

        result = scope_status_fn(
            fake_ls, status_mod.ScopeStatusParams(uri=uri)
        )

        assert (
            result["fallbackReason"] == "No TRLC targets found in Bazel query"
        )


class TestScopeFiles:
    def test_returns_none_for_uri_outside_any_scope(
        self, fake_ls, scope_files_fn
    ):
        """An unopened/unknown uri has no scope yet."""
        params = status_mod.ScopeStatusParams(uri="file:///not/opened.trlc")
        result = scope_files_fn(fake_ls, params)
        assert result is None

    def test_returns_every_file_path_in_the_scope(
        self, fake_ls, scope_files_fn, rsl_path, trlc_path
    ):
        """The full (sorted) set of paths in the uri's scope is returned —
        not just a count, so the client can list/open them."""
        uri = uri_from_file(rsl_path)
        params = status_mod.ScopeStatusParams(uri=uri)

        result = scope_files_fn(fake_ls, params)

        assert result["files"] == sorted([rsl_path, trlc_path])


def test_scope_details_uses_one_published_result(
    fake_ls, scope_details_fn, rsl_path
):
    uri = uri_from_file(rsl_path)
    context = fake_ls.get_context_for_uri(uri)
    old = ParseResult(
        vsm=SimpleNamespace(all_files={rsl_path: None}, verify_mode=False),
        parse_mode=ParseMode.BAZEL,
        bazel_owners={uri: OwnerPosition("//:old", 1, 2)},
    )
    new = replace(
        old,
        vsm=SimpleNamespace(all_files={}, verify_mode=False),
        bazel_owners={uri: OwnerPosition("//:new", 2, 2)},
    )
    with patch.object(context, "snapshot", side_effect=[old, new]):
        details = scope_details_fn(fake_ls, status_mod.ScopeStatusParams(uri))

    assert details["status"]["bazelOwner"]["label"] == "//:old"
    assert details["files"] == [rsl_path]
