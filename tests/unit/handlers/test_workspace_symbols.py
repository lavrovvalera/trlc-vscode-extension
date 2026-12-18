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
# This file is part of the TRLC VSCode Extension.
#
# The TRLC VSCode Extension is distributed in the hope that it will be
# useful, but WITHOUT ANY WARRANTY; without even the implied warranty
# of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with TRLC. If not, see <https://www.gnu.org/licenses/>.
# *******************************************************************************
"""Workspace symbol tests over real parsed records and fake LSP requests."""

# pylint: disable=missing-function-docstring

from lsprotocol import types
from pygls.workspace.position_codec import PositionCodec

from server.handlers import workspace_symbols
from server.token_utils import uri_from_file

from .conftest import FakeVSM, _parse_trlc


def _open_records(ls, folder, package, records, scope):
    schema = f"package {package}\ntype Item {{ value Integer }}\n"
    source = f"package {package}\n{records}\n"
    stab, files, _, path = _parse_trlc(
        schema, f"{scope}.rsl", source, f"{scope}.trlc", folder
    )
    uri = uri_from_file(path)
    ls.open_scope(scope, uri, source, FakeVSM(stab, files))
    return uri


def _search(ls, query):
    workspace_symbols.register(ls)
    ls.workspace.position_codec = PositionCodec()
    request = ls.get_handler(types.WORKSPACE_SYMBOL)
    return request(ls, types.WorkspaceSymbolParams(query))


def test_distinguishes_repeated_names_and_deduplicates_overlapping_scopes(
    fake_ls, tmp_path
):
    first = _open_records(
        fake_ls,
        tmp_path,
        "Library.One",
        "/* \U0001f642 */ Item Shared { value = 1 }",
        "first",
    )
    second = _open_records(
        fake_ls, tmp_path, "Second", "Item Shared { value = 2 }", "second"
    )
    context = fake_ls.get_context_for_uri(first)
    fake_ls.open_scope(
        "overlap", "file:///overlap.trlc", "", context.snapshot().vsm
    )

    matches = _search(fake_ls, " sHaReD ")
    assert {(item.container_name, item.location.uri) for item in matches} == {
        ("Library.One", first),
        ("Second", second),
    }
    assert len(matches) == 2
    (item,) = _search(fake_ls, "library.one.sha")
    assert item.name == "Library.One.Shared"
    assert item.location == types.Location(
        first, types.Range(types.Position(1, 14), types.Position(1, 20))
    )
    fake_ls.store.remove_file(second)
    assert not _search(fake_ls, "Second.Shared")


def test_limits_broad_queries_without_hiding_later_specific_matches(
    fake_ls, tmp_path
):
    records = "\n".join(
        f"Item Entry{i:03} {{ value = {i} }}" for i in range(105)
    )
    _open_records(fake_ls, tmp_path, "Catalog", records, "catalog")

    assert len(_search(fake_ls, "entry")) == 100
    (item,) = _search(fake_ls, "Entry104")
    assert item.name == "Entry104"
    assert not _search(fake_ls, "   ")
