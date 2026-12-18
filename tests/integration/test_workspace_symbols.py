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
"""Exercise native workspace record search over stdio."""

import pytest
from lsprotocol import types
from pytest_lsp import LanguageClient

from server.token_utils import uri_from_file

from .lsp_helpers import (
    change_document,
    clear_diagnostics,
    open_document,
    wait_for_diagnostics,
)


@pytest.fixture
def workspace(tmp_path):
    """Keep the synthetic packages separate from the shared fixtures."""
    for package in ("Library.One", "Second"):
        (tmp_path / f"{package}.rsl").write_text(
            f"package {package}\ntype Item {{ value Integer }}\n",
            encoding="utf-8",
        )
        (tmp_path / f"{package}.trlc").write_text(
            f"package {package}\nItem Shared {{ value = 3 }}\n",
            encoding="utf-8",
        )
    return tmp_path


async def _search(client: LanguageClient, query: str):
    return await client.workspace_symbol_async(
        types.WorkspaceSymbolParams(query)
    )


async def test_workspace_record_search(client, workspace):  # pylint: disable=redefined-outer-name
    """Search multiple files and jump to the disambiguated declaration."""
    assert client.initialize_result.capabilities.workspace_symbol_provider
    assert not await _search(client, "Shared")

    uris = {}
    for package in ("Library.One", "Second"):
        path = workspace / f"{package}.trlc"
        uri = uri_from_file(str(path))
        uris[package] = uri
        open_document(client, uri, path.read_text(encoding="utf-8"))
        assert not any(
            diagnostic.severity == types.DiagnosticSeverity.Error
            for diagnostic in await wait_for_diagnostics(client, uri)
        )

    matches = await _search(client, "shared")
    assert len(matches) == 2
    assert {item.name for item in matches} == {"Shared"}
    assert {item.container_name: item.location.uri for item in matches} == uris

    (item,) = await _search(client, "library.one.sha")
    assert item.name == "Library.One.Shared"
    assert item.location == types.Location(
        uris["Library.One"],
        types.Range(types.Position(1, 5), types.Position(1, 11)),
    )

    uri = uris["Library.One"]
    clear_diagnostics(client, uri)
    change_document(
        client, uri, "package Library.One\n\nItem Renamed { value = 3 }\n"
    )
    assert not any(
        diagnostic.severity == types.DiagnosticSeverity.Error
        for diagnostic in await wait_for_diagnostics(client, uri)
    )
    assert not await _search(client, "Library.One.Shared")
    (renamed,) = await _search(client, "Library.One.Renamed")
    assert renamed.location == types.Location(
        uri, types.Range(types.Position(2, 5), types.Position(2, 12))
    )
