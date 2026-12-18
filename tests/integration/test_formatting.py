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
"""Exercise whole-document formatting over stdio."""

from lsprotocol import types

from .lsp_helpers import change_document, open_document


async def test_formatting_uses_unsaved_buffer(client, sample_uri):
    """Formatting uses the current text, not on-disk or cached parse data."""
    capabilities = client.initialize_result.capabilities
    assert capabilities.document_formatting_provider
    assert not capabilities.document_range_formatting_provider
    source = (
        'package Types\nsection "Group" {\n\n'
        "MyRecord example{x=1 y=2 c=Color.Red}\n\n}\n"
    )
    expected = (
        'package Types\nsection "Group" {\n\tMyRecord example {\n'
        "\t\tx = 1\n\t\ty = 2\n\t\tc = Color.Red\n\t}\n}\n"
    )
    open_document(client, sample_uri, source)
    params = types.DocumentFormattingParams(
        types.TextDocumentIdentifier(uri=sample_uri),
        types.FormattingOptions(tab_size=8, insert_spaces=False),
    )
    edits = await client.text_document_formatting_async(params)
    assert list(edits) == [
        types.TextEdit(
            types.Range(types.Position(0, 0), types.Position(6, 0)), expected
        )
    ]
    change_document(client, sample_uri, expected, version=2)
    assert not await client.text_document_formatting_async(params)

    change_document(
        client,
        sample_uri,
        'package Types\nMyRecord example{x="unfinished',
        version=3,
    )
    assert not await client.text_document_formatting_async(params)
