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
"""Unit tests for the parse engine."""

# pylint: disable=missing-class-docstring,missing-function-docstring
# Test classes are thin scenario groupings; each test method documents
# its own scenario via a Given/When/Then docstring or inline comment.

import logging
from concurrent.futures import Future
from unittest.mock import MagicMock, patch

import pytest
from lsprotocol.types import (
    ClientCapabilities,
    Diagnostic,
    DiagnosticSeverity,
    Position,
    Range,
    SemanticTokensWorkspaceClientCapabilities,
    WorkspaceClientCapabilities,
)

from server.context_store import ContextStore
from server.parse_engine import ParseEngine, _diagnostics_changed
from server.server_config import ParseMode, ServerConfig
from server.token_utils import uri_from_file


def _diag(message="msg", line=0, col=0, severity=DiagnosticSeverity.Error):
    """Build a minimal Diagnostic for testing."""
    pos = Position(line=line, character=col)
    rng = Range(start=pos, end=Position(line=line, character=col + 1))
    return Diagnostic(range=rng, message=message, severity=severity)


@pytest.mark.parametrize("parse_mode", list(ParseMode))
def test_verify_toggle_changes_diagnostics_for_unchanged_inputs(
    tmp_path, parse_mode
):
    schema = tmp_path / "verify_demo.rsl"
    content = """\
package VerifyDemo

type Reading {
    divisor Integer
}

checks Reading {
    10 / divisor > 0, "result must be positive"
}
"""
    schema.write_text(content, encoding="utf-8")
    uri = uri_from_file(str(schema))
    scope_id = tmp_path.as_uri()

    ls = MagicMock()
    ls.store = ContextStore()
    ls.get_config_for_uri.return_value = ServerConfig(
        parse_mode=parse_mode, verify_mode=False
    )
    engine = ParseEngine(ls)
    ls.store.add_file(
        scope_id,
        uri,
        content,
        # pylint: disable-next=protected-access
        lambda: engine._new_context(scope_id, uri),
    )
    context = ls.store.get_context_for_uri(uri)

    def discover(vsm, *_args):
        assert vsm.register_file(str(schema), content)

    with patch("server.parse_engine.get_scope_strategy") as strategy:
        strategy.return_value.discover.side_effect = discover
        for verify_mode in (False, True, False):
            ls.get_config_for_uri.return_value = ServerConfig(
                parse_mode=parse_mode, verify_mode=verify_mode
            )
            engine.validate()
            result = context.snapshot()
            assert result.vsm.verify_mode is verify_mode
            assert {d.code for d in result.diagnostics[uri]} == (
                {"vcg-div-by-zero"} if verify_mode else set()
            )


class TestDiagnosticsChanged:
    def test_identical_lists_return_false(self):
        # Given/When: comparing a diagnostic list against itself
        d = _diag()
        # Then: no change is detected
        assert _diagnostics_changed([d], [d]) is False

    def test_empty_to_empty_returns_false(self):
        # Given/When: comparing two empty diagnostic lists
        # Then: no change is detected
        assert _diagnostics_changed([], []) is False

    def test_empty_to_one_returns_true(self):
        # Given/When: comparing an empty list to a list with one diagnostic
        # Then: a change is detected
        assert _diagnostics_changed([], [_diag()]) is True

    def test_one_to_empty_returns_true(self):
        # Given/When: comparing a list with one diagnostic to an empty list
        # Then: a change is detected
        assert _diagnostics_changed([_diag()], []) is True

    def test_different_message_returns_true(self):
        # Given/When: comparing diagnostics that differ only in message
        # Then: a change is detected
        assert _diagnostics_changed([_diag("a")], [_diag("b")]) is True

    def test_different_severity_returns_true(self):
        # Given: two diagnostics differing only in severity
        a = _diag(severity=DiagnosticSeverity.Error)
        b = _diag(severity=DiagnosticSeverity.Warning)
        # When/Then: comparing them detects a change
        assert _diagnostics_changed([a], [b]) is True

    def test_different_position_returns_true(self):
        # Given: two diagnostics differing only in line position
        a = _diag(line=0)
        b = _diag(line=5)
        # When/Then: comparing them detects a change
        assert _diagnostics_changed([a], [b]) is True

    def test_same_set_different_order_returns_false(self):
        """Regression: order-independent comparison must not flag reordering."""
        # Given: the same two diagnostics in different list order
        a = _diag("first", line=0)
        b = _diag("second", line=1)
        # When/Then: no change is detected (comparison is order-independent)
        assert _diagnostics_changed([a, b], [b, a]) is False

    def test_duplicate_diagnostics_treated_as_set(self):
        """Two identical diagnostics in one list collapse to one set entry."""
        # Given: a list with a duplicated diagnostic vs. a list with one copy
        d = _diag()
        # When/Then: no change is detected (set-based comparison)
        # [d, d] vs [d] — same set content
        assert _diagnostics_changed([d, d], [d]) is False

    def test_multiple_diags_all_same_returns_false(self):
        # Given: the same set of diagnostics in reversed order
        diags = [_diag(f"msg{i}", line=i) for i in range(5)]
        # When/Then: no change is detected
        assert _diagnostics_changed(diags, list(reversed(diags))) is False

    def test_one_changed_in_many_returns_true(self):
        # Given: a list of diagnostics with exactly one entry modified
        diags = [_diag(f"msg{i}", line=i) for i in range(5)]
        modified = list(diags)
        modified[2] = _diag("different", line=2)
        # When/Then: a change is detected
        assert _diagnostics_changed(diags, modified) is True


def _capabilities(refresh_support):
    return ClientCapabilities(
        workspace=WorkspaceClientCapabilities(
            semantic_tokens=SemanticTokensWorkspaceClientCapabilities(
                refresh_support=refresh_support
            )
        )
    )


def _engine_for_schema(tmp_path, capabilities):
    """Return (ls, engine, schema path) for a one-file AUTO scope."""
    schema = tmp_path / "refresh_demo.rsl"
    content = "package RefreshDemo\n"
    schema.write_text(content, encoding="utf-8")
    uri = uri_from_file(str(schema))
    scope_id = tmp_path.as_uri()
    ls = MagicMock()
    ls.client_capabilities = capabilities
    ls.store = ContextStore()
    ls.get_config_for_uri.return_value = ServerConfig(
        parse_mode=ParseMode.AUTO, verify_mode=False
    )
    engine = ParseEngine(ls)
    ls.store.add_file(
        scope_id,
        uri,
        content,
        # pylint: disable-next=protected-access
        lambda: engine._new_context(scope_id, uri),
    )
    return ls, engine, (schema, content)


def _validate(engine, schema, times=1):
    def discover(vsm, *_args):
        assert vsm.register_file(str(schema[0]), schema[1])

    with patch("server.parse_engine.get_scope_strategy") as strategy:
        strategy.return_value.discover.side_effect = discover
        for _ in range(times):
            engine.validate()


class TestSemanticTokensRefresh:
    def test_new_parse_requests_one_refresh_when_supported(self, tmp_path):
        # Given: a client that supports semantic tokens refresh
        ls, engine, schema = _engine_for_schema(tmp_path, _capabilities(True))
        # When: the scope is parsed, then validated again unchanged
        _validate(engine, schema, times=2)
        # Then: only the cycle that published a new parse asks for a refresh
        ls.workspace_semantic_tokens_refresh.assert_called_once_with(None)

    @pytest.mark.parametrize(
        "capabilities",
        [
            _capabilities(False),
            _capabilities(None),
            ClientCapabilities(workspace=WorkspaceClientCapabilities()),
            ClientCapabilities(),
            None,
        ],
    )
    def test_no_refresh_without_client_support(self, tmp_path, capabilities):
        # Given: a client that does not advertise refreshSupport
        ls, engine, schema = _engine_for_schema(tmp_path, capabilities)
        # When: the scope is parsed
        _validate(engine, schema)
        # Then: no refresh request is sent, but diagnostics still are
        ls.workspace_semantic_tokens_refresh.assert_not_called()
        ls.text_document_publish_diagnostics.assert_called()

    def test_client_error_reply_is_logged(self, tmp_path, caplog):
        # Given: a client that answers the refresh request with an error
        caplog.set_level(logging.DEBUG, logger="server.parse_engine")
        ls, engine, schema = _engine_for_schema(tmp_path, _capabilities(True))
        reply = Future()
        ls.workspace_semantic_tokens_refresh.return_value = reply
        _validate(engine, schema)
        # When: the error reply arrives
        reply.set_exception(RuntimeError("client rejected refresh"))
        # Then: the failure is logged instead of raised
        assert "Semantic tokens refresh failed" in caplog.text
        assert "client rejected refresh" in caplog.text

    def test_failing_send_does_not_break_the_cycle(self, tmp_path):
        # Given: sending the refresh request raises (e.g. closed transport)
        ls, engine, schema = _engine_for_schema(tmp_path, _capabilities(True))
        ls.workspace_semantic_tokens_refresh.side_effect = RuntimeError(
            "transport closed"
        )
        # When: the scope is parsed
        _validate(engine, schema)
        # Then: the cycle still finishes and logs its completion
        ls.text_document_publish_diagnostics.assert_called()
        ls.window_log_message.assert_called()
