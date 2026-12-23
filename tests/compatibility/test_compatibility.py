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
"""Run the same LSP compatibility scenarios against isolated TRLC versions."""

# pylint: disable=missing-class-docstring,missing-function-docstring
# pylint: disable=redefined-outer-name  # pytest fixture names must match the fixture function name for injection

import asyncio
import os
import shutil
import sys
from pathlib import Path

import pytest
import pytest_lsp
import trlc.version
from lsprotocol import types
from pytest_lsp import ClientServerConfig, LanguageClient, client_capabilities

from server.token_utils import SEMANTIC_TOKEN_TYPES, uri_from_file

FIXTURES = Path(__file__).parent / "fixtures"
EXPECTED_VERSION = os.environ["TRLC_COMPATIBILITY_EXPECTED_VERSION"]


def _server_env() -> dict:
    return dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))


def _initialize_params(workspace: Path) -> types.InitializeParams:
    return types.InitializeParams(
        capabilities=client_capabilities("visual-studio-code"),
        root_uri=uri_from_file(str(workspace)),
        workspace_folders=[
            types.WorkspaceFolder(
                uri=uri_from_file(str(workspace)), name=workspace.name
            )
        ],
    )


@pytest.fixture
def workspace(tmp_path: Path, request) -> Path:
    scenario = request.param
    workspace = tmp_path / scenario
    shutil.copytree(FIXTURES / scenario, workspace)
    return workspace


@pytest_lsp.fixture(
    config=ClientServerConfig(
        server_command=[sys.executable, "-m", "server", "--stdio"],
        server_env=_server_env(),
    ),
)
async def client(client: LanguageClient, workspace: Path):
    # The VS Code preset advertises refreshSupport; answer like VS Code does.
    client.feature(types.WORKSPACE_SEMANTIC_TOKENS_REFRESH)(lambda _: None)
    client.initialize_result = await client.initialize_session(
        _initialize_params(workspace)
    )
    yield
    await client.shutdown_session()


async def _wait_for_diagnostics(
    client: LanguageClient, uri: str
) -> list[types.Diagnostic]:
    async def poll() -> None:
        while uri not in client.diagnostics:
            await client.wait_for_notification(
                "textDocument/publishDiagnostics"
            )

    await asyncio.wait_for(poll(), timeout=20)
    return list(client.diagnostics[uri])


def _open_document(client: LanguageClient, uri: str, text: str) -> None:
    client.text_document_did_open(
        types.DidOpenTextDocumentParams(
            text_document=types.TextDocumentItem(
                uri=uri, language_id="trlc", version=1, text=text
            )
        )
    )


@pytest.mark.parametrize("workspace", ["common"], indirect=True)
@pytest.mark.asyncio
async def test_duplicate_diagnostic_related_location(
    client: LanguageClient, workspace: Path
) -> None:
    uri = uri_from_file(str(workspace / "types.rsl"))
    _open_document(
        client,
        uri,
        "package Types\n\ntype Example {}\n\ntype Example {}\n",
    )
    diagnostics = await _wait_for_diagnostics(client, uri)
    duplicate = next(
        diagnostic
        for diagnostic in diagnostics
        if "duplicate definition" in diagnostic.message
    )
    assert duplicate.source == "trlc"
    related = duplicate.related_information[0]
    assert related.location.uri == uri
    assert related.location.range.start == types.Position(line=2, character=0)
    assert related.message in duplicate.message


@pytest.mark.parametrize(
    ("workspace", "tuple_union_has_errors"),
    [
        ("common", False),
        ("tuple_union", EXPECTED_VERSION == "3.0.1"),
    ],
    indirect=["workspace"],
)
@pytest.mark.asyncio
async def test_language_server_compatibility(
    client: LanguageClient, workspace: Path, tuple_union_has_errors: bool
) -> None:
    assert trlc.version.TRLC_VERSION == EXPECTED_VERSION

    rsl_path = workspace / "types.rsl"
    trlc_path = workspace / "sample.trlc"
    rsl_uri = uri_from_file(str(rsl_path))
    trlc_uri = uri_from_file(str(trlc_path))
    _open_document(client, rsl_uri, rsl_path.read_text(encoding="utf-8"))
    _open_document(client, trlc_uri, trlc_path.read_text(encoding="utf-8"))

    rsl_diagnostics = await _wait_for_diagnostics(client, rsl_uri)
    trlc_diagnostics = await _wait_for_diagnostics(client, trlc_uri)
    rsl_has_errors = any(
        diagnostic.severity == types.DiagnosticSeverity.Error
        for diagnostic in rsl_diagnostics
    )
    trlc_has_errors = any(
        diagnostic.severity == types.DiagnosticSeverity.Error
        for diagnostic in trlc_diagnostics
    )

    messages = [
        diagnostic.message for diagnostic in rsl_diagnostics + trlc_diagnostics
    ]
    if tuple_union_has_errors:
        assert rsl_has_errors, messages
    else:
        assert not rsl_has_errors and not trlc_has_errors, messages


@pytest.mark.parametrize("workspace", ["common"], indirect=True)
@pytest.mark.asyncio
async def test_document_highlight_with_common_schema(
    client: LanguageClient, workspace: Path
) -> None:
    schema_uri = uri_from_file(str(workspace / "types.rsl"))
    records_uri = uri_from_file(str(workspace / "sample.trlc"))
    _open_document(
        client,
        schema_uri,
        "package Highlights\nenum Color { Red Blue }\n"
        "type Item { color Color }\n",
    )
    _open_document(
        client,
        records_uri,
        "package Highlights\nItem A { color = Color.Red }\n"
        "Item B { color = Color.Red }\n",
    )
    assert not await _wait_for_diagnostics(client, records_uri)
    result = await client.text_document_document_highlight_async(
        types.DocumentHighlightParams(
            types.TextDocumentIdentifier(records_uri), types.Position(1, 23)
        )
    )
    assert result is not None
    assert [item.range for item in result] == [
        types.Range(types.Position(1, 23), types.Position(1, 26)),
        types.Range(types.Position(2, 23), types.Position(2, 26)),
    ]


@pytest.mark.parametrize("workspace", ["common"], indirect=True)
@pytest.mark.asyncio
async def test_assignment_completion_with_common_schema(
    client: LanguageClient, workspace: Path
) -> None:
    rsl_path = workspace / "types.rsl"
    trlc_uri = uri_from_file(str(workspace / "sample.trlc"))
    _open_document(
        client,
        uri_from_file(str(rsl_path)),
        rsl_path.read_text(encoding="utf-8"),
    )
    _open_document(
        client, trlc_uri, "package Compatibility\nHolder draft {\n    "
    )
    await _wait_for_diagnostics(client, trlc_uri)

    result = await client.text_document_completion_async(
        types.CompletionParams(
            text_document=types.TextDocumentIdentifier(uri=trlc_uri),
            position=types.Position(line=2, character=4),
        )
    )
    assert isinstance(result, types.CompletionList)
    assert [(item.label, item.detail) for item in result.items] == [
        ("item", "Required")
    ]


async def _decoded_tokens(client: LanguageClient, uri: str) -> list:
    """Return absolute (line, col, length, type index, modifier bits)."""
    result = await client.text_document_semantic_tokens_full_async(
        types.SemanticTokensParams(
            text_document=types.TextDocumentIdentifier(uri=uri)
        )
    )
    tokens = []
    line = col = 0
    for i in range(0, len(result.data), 5):
        delta_line, delta_col, length, token_type, bits = result.data[
            i : i + 5
        ]
        line += delta_line
        col = col + delta_col if delta_line == 0 else delta_col
        tokens.append((line, col, length, token_type, bits))
    return tokens


async def _typed_tokens(client: LanguageClient, uri: str, text: str) -> dict:
    """Return {(line, col): (token text, type name)} for *uri*."""
    lines = text.splitlines()
    return {
        (line, col): (
            lines[line][col : col + length],
            SEMANTIC_TOKEN_TYPES[token_type],
        )
        for line, col, length, token_type, _ in await _decoded_tokens(
            client, uri
        )
    }


@pytest.mark.parametrize("workspace", ["common"], indirect=True)
@pytest.mark.asyncio
async def test_fallback_tokens_agree_with_parsed_tokens(
    client: LanguageClient, workspace: Path
) -> None:
    texts = {
        uri_from_file(str(workspace / name)): (workspace / name).read_text(
            encoding="utf-8"
        )
        for name in ("types.rsl", "sample.trlc")
    }
    for uri, text in texts.items():
        _open_document(client, uri, text)
    for uri in texts:
        await _wait_for_diagnostics(client, uri)
    parsed = {
        uri: await _typed_tokens(client, uri, text)
        for uri, text in texts.items()
    }

    # Requesting tokens right after an edit, inside the parse debounce,
    # serves them from the lex-only fallback; they must never contradict
    # what TRLC itself assigned to the unchanged tokens.
    for version, (uri, text) in enumerate(texts.items(), start=2):
        edited = text + "\nHolder draft {\n    item =\n"
        client.text_document_did_change(
            types.DidChangeTextDocumentParams(
                text_document=types.VersionedTextDocumentIdentifier(
                    uri=uri, version=version
                ),
                content_changes=[
                    types.TextDocumentContentChangeWholeDocument(text=edited)
                ],
            )
        )
        fallback = await _typed_tokens(client, uri, edited)

        for position, token in fallback.items():
            if position in parsed[uri]:
                assert token == parsed[uri][position], (uri, position)
        if uri.endswith(".trlc"):
            assert {
                token
                for token in fallback.values()
                if token[0] in ("value", "item")
            } == {("value", "property"), ("item", "property")}


@pytest.mark.parametrize("workspace", ["common"], indirect=True)
@pytest.mark.asyncio
async def test_declaration_modifier_marks_only_definitions(
    client: LanguageClient, workspace: Path
) -> None:
    rsl_path = workspace / "types.rsl"
    rsl_uri = uri_from_file(str(rsl_path))
    text = rsl_path.read_text(encoding="utf-8")
    _open_document(client, rsl_uri, text)
    await _wait_for_diagnostics(client, rsl_uri)

    provider = client.initialize_result.capabilities.semantic_tokens_provider
    declaration = 1 << provider.legend.token_modifiers.index("declaration")
    lines = text.splitlines()
    node = [
        bool(bits & declaration)
        for line, col, length, _, bits in await _decoded_tokens(
            client, rsl_uri
        )
        if lines[line][col : col + length] == "Node"
    ]
    # The type definition is a declaration; the use as a field type is not.
    assert node == [True, False]
