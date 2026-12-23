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
"""Unit tests for trlc_lsp.message_handler.Vscode_Message_Handler."""

# pylint: disable=missing-class-docstring,missing-function-docstring
# Test classes are thin scenario groupings; each test method documents
# its own scenario via a Given/When/Then docstring or inline comment.

from unittest.mock import MagicMock, patch

import pytest
from lsprotocol.types import DiagnosticSeverity
from trlc.errors import Kind, Location

from server.message_handler import (
    Vscode_Message_Handler,
    kind_to_severity_mapping,
)
from server.token_utils import uri_from_file

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_location(file_name="/tmp/test.rsl", line=1, col=1):
    """Build a minimal TRLC Location mock.

    line and col are 1-based (matching TRLC's convention).
    """
    loc = MagicMock()
    loc.file_name = file_name
    loc.line_no = line
    loc.col_no = col
    end = MagicMock()
    end.line_no = line
    end.col_no = col + 1
    loc.get_end_location.return_value = end
    return loc


# ---------------------------------------------------------------------------
# kind_to_severity_mapping
# ---------------------------------------------------------------------------


class TestKindToSeverityMapping:
    def test_user_error_maps_to_error(self):
        # Given/When/Then: USER_ERROR maps to Error severity
        assert (
            kind_to_severity_mapping[Kind.USER_ERROR]
            == DiagnosticSeverity.Error
        )

    def test_sys_error_maps_to_error(self):
        # Given/When/Then: SYS_ERROR maps to Error severity
        assert (
            kind_to_severity_mapping[Kind.SYS_ERROR]
            == DiagnosticSeverity.Error
        )

    def test_user_warning_maps_to_warning(self):
        # Given/When/Then: USER_WARNING maps to Warning severity
        assert (
            kind_to_severity_mapping[Kind.USER_WARNING]
            == DiagnosticSeverity.Warning
        )

    def test_sys_warning_maps_to_warning(self):
        # Given/When/Then: SYS_WARNING maps to Warning severity
        assert (
            kind_to_severity_mapping[Kind.SYS_WARNING]
            == DiagnosticSeverity.Warning
        )

    def test_sys_check_maps_to_information(self):
        # Given/When/Then: SYS_CHECK maps to Information severity
        assert (
            kind_to_severity_mapping[Kind.SYS_CHECK]
            == DiagnosticSeverity.Information
        )


# ---------------------------------------------------------------------------
# Vscode_Message_Handler
# ---------------------------------------------------------------------------


class TestVscodeMessageHandler:
    def test_fatal_error_raises(self):
        # Given: a fresh handler and a fatal USER_ERROR to emit
        # TRLC_Error requires a real Location object (asserts isinstance).
        # Patch the constructor so the mock location is accepted.
        mh = Vscode_Message_Handler()
        loc = _make_location()
        # When/Then: emitting it with fatal=True raises
        with patch(
            "server.message_handler.TRLC_Error",
            side_effect=RuntimeError("fatal"),
        ):
            with pytest.raises(RuntimeError, match="fatal"):
                mh.emit(loc, Kind.USER_ERROR, "bad thing", fatal=True)

    def test_non_fatal_does_not_raise(self):
        # Given: a fresh handler and a non-fatal warning to emit
        mh = Vscode_Message_Handler()
        loc = _make_location()
        # When/Then: emitting it with fatal=False does not raise
        mh.emit(loc, Kind.USER_WARNING, "minor issue", fatal=False)  # no raise

    def test_diagnostic_accumulated_by_uri(self):
        # Given: a fresh handler
        mh = Vscode_Message_Handler()
        loc = _make_location("/tmp/a.rsl", line=3)
        # When: a diagnostic is emitted for that location
        mh.emit(loc, Kind.USER_WARNING, "warn", fatal=False)
        # Then: it is accumulated under a file:// uri key
        assert len(mh.diagnostics) == 1
        uri = next(iter(mh.diagnostics))
        assert uri.startswith("file://")
        assert len(mh.diagnostics[uri]) == 1

    def test_multiple_errors_same_file_grouped(self):
        # Given: a fresh handler and a single file location
        mh = Vscode_Message_Handler()
        loc = _make_location("/tmp/a.rsl")
        # When: two diagnostics are emitted for the same file
        mh.emit(loc, Kind.USER_WARNING, "w1", fatal=False)
        mh.emit(loc, Kind.USER_WARNING, "w2", fatal=False)
        # Then: both are grouped under that file's single uri entry
        assert sum(len(v) for v in mh.diagnostics.values()) == 2
        uri = next(iter(mh.diagnostics))
        assert len(mh.diagnostics[uri]) == 2

    def test_errors_from_different_files_are_separate(self):
        # Given: a fresh handler and two different file locations
        mh = Vscode_Message_Handler()
        loc1 = _make_location("/tmp/a.rsl")
        loc2 = _make_location("/tmp/b.rsl")
        # When: a diagnostic is emitted for each file
        mh.emit(loc1, Kind.USER_WARNING, "w1", fatal=False)
        mh.emit(loc2, Kind.USER_WARNING, "w2", fatal=False)
        # Then: each file gets its own separate diagnostics entry
        assert len(mh.diagnostics) == 2

    def test_extrainfo_appended_to_message(self):
        # Given: a fresh handler and extra detail text
        mh = Vscode_Message_Handler()
        loc = _make_location()
        # When: a diagnostic is emitted with extrainfo
        mh.emit(
            loc,
            Kind.USER_WARNING,
            "main msg",
            fatal=False,
            extrainfo="extra detail",
        )
        # Then: both the main message and extra detail appear in the diagnostic
        diag = next(iter(mh.diagnostics.values()))[0]
        assert "main msg" in diag.message
        assert "extra detail" in diag.message

    def test_category_stored_as_code(self):
        # Given: a fresh handler and a category code
        mh = Vscode_Message_Handler()
        loc = _make_location()
        # When: a diagnostic is emitted with that category
        mh.emit(loc, Kind.USER_ERROR, "err", fatal=False, category="E001")
        # Then: the category is stored as the diagnostic's code
        diag = next(iter(mh.diagnostics.values()))[0]
        assert diag.code == "E001"

    def test_severity_matches_kind(self):
        # Given: a fresh handler
        mh = Vscode_Message_Handler()
        loc = _make_location()
        # When: a USER_ERROR diagnostic is emitted
        mh.emit(loc, Kind.USER_ERROR, "err", fatal=False)
        # Then: its severity is Error
        diag = next(iter(mh.diagnostics.values()))[0]
        assert diag.severity == DiagnosticSeverity.Error

    @pytest.mark.parametrize("kind", list(Kind))
    def test_diagnostic_source(self, kind):
        mh = Vscode_Message_Handler()
        mh.emit(_make_location(), kind, "message", fatal=False)
        assert next(iter(mh.diagnostics.values()))[0].source == "trlc"

    def test_secondary_location_preserves_message_and_links_line(
        self, tmp_path
    ):
        mh = Vscode_Message_Handler()
        previous = Location(str(tmp_path / "schema with spaces.rsl"), 3, 9)
        reference = mh.cross_file_reference(previous)
        message = f"duplicate definition, previous definition at {reference}"
        mh.emit(_make_location(), Kind.USER_ERROR, message, fatal=False)
        diag = next(iter(mh.diagnostics.values()))[0]
        assert diag.message == message
        related = diag.related_information[0]
        assert related.message == reference
        assert related.location.uri == uri_from_file(previous.file_name)
        assert related.location.range.start.line == 2
        assert related.location.range.start.character == 0
        assert related.location.range.end == related.location.range.start

    def test_secondary_location_in_extra_info_is_linked_once(self, tmp_path):
        mh = Vscode_Message_Handler()
        previous = Location(str(tmp_path / "types.rsl"), 2)
        reference = mh.cross_file_reference(previous)
        mh.cross_file_reference(previous)
        extra = f"see {reference}"
        mh.emit(
            _make_location(),
            Kind.USER_WARNING,
            "message",
            fatal=False,
            extrainfo=extra,
        )
        diag = next(iter(mh.diagnostics.values()))[0]
        assert diag.message == f"message\n{extra}"
        assert len(diag.related_information) == 1

    @pytest.mark.parametrize("line", [None, 1])
    def test_virtual_or_unlocated_reference_not_linked(self, line):
        mh = Vscode_Message_Handler()
        reference = mh.cross_file_reference(Location("builtin", line))
        mh.emit(
            _make_location(), Kind.USER_ERROR, f"see {reference}", fatal=False
        )
        assert (
            next(iter(mh.diagnostics.values()))[0].related_information is None
        )

    def test_absolute_reference_without_line_not_linked(self, tmp_path):
        mh = Vscode_Message_Handler()
        reference = mh.cross_file_reference(
            Location(str(tmp_path / "types.rsl"))
        )
        mh.emit(
            _make_location(), Kind.USER_ERROR, f"see {reference}", fatal=False
        )
        assert (
            next(iter(mh.diagnostics.values()))[0].related_information is None
        )

    def test_unused_reference_does_not_leak_to_later_diagnostic(
        self, tmp_path
    ):
        mh = Vscode_Message_Handler()
        reference = mh.cross_file_reference(
            Location(str(tmp_path / "types.rsl"), 2)
        )
        mh.emit(_make_location(), Kind.USER_WARNING, "unrelated", fatal=False)
        mh.emit(
            _make_location(),
            Kind.USER_WARNING,
            f"see {reference}",
            fatal=False,
        )
        assert all(
            diag.related_information is None
            for diags in mh.diagnostics.values()
            for diag in diags
        )
