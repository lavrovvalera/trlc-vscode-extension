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
"""Document-local outline symbols for TRLC and RSL."""

import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass

from lsprotocol.types import (
    TEXT_DOCUMENT_DOCUMENT_SYMBOL,
    DocumentSymbol,
    DocumentSymbolParams,
    Position,
    Range,
    SymbolKind,
)
from pygls.workspace.position_codec import PositionCodec
from trlc.lexer import Token

from ..server_protocol import ServerProtocol
from ..token_utils import path_from_uri, resolve_document_tokens

_RSL_KINDS = {
    "type": SymbolKind.Class,
    "tuple": SymbolKind.Struct,
    "enum": SymbolKind.Enum,
    "checks": SymbolKind.Function,
}
_LINE_BREAK = re.compile(r"\r\n|[\r\n]")


@dataclass(frozen=True)
class _Header:
    start: Token
    selection: Token
    kind: SymbolKind
    detail: str | None = None


def _qualified_start(tokens: list[Token], end: int) -> int:
    while end >= 2 and (tokens[end - 2].kind, tokens[end - 1].kind) == (
        "IDENTIFIER",
        "DOT",
    ):
        end -= 2
    return end


def _trlc_header(tokens: list[Token], brace: int) -> _Header | None:
    if brace < 2:
        return None
    before, name = tokens[brace - 2 : brace]
    if (before.kind, before.value, name.kind) == (
        "KEYWORD",
        "section",
        "STRING",
    ):
        return _Header(before, name, SymbolKind.Namespace)
    if (before.kind, name.kind) == ("IDENTIFIER", "IDENTIFIER"):
        start = _qualified_start(tokens, brace - 2)
        detail = ".".join(tok.value for tok in tokens[start : brace - 1 : 2])
        return _Header(tokens[start], name, SymbolKind.Object, detail)
    return None


def _rsl_header(tokens: list[Token], brace: int) -> _Header | None:
    tail = brace - 1
    has_parent = False
    if tail >= 0 and tokens[tail].kind == "IDENTIFIER":
        start = _qualified_start(tokens, tail)
        if start > 0 and (tokens[start - 1].kind, tokens[start - 1].value) == (
            "KEYWORD",
            "extends",
        ):
            has_parent = True
            tail = start - 2

    has_description = tail >= 0 and tokens[tail].kind == "STRING"
    name = tail - int(has_description)
    if name < 1 or tokens[name].kind != "IDENTIFIER":
        return None
    keyword = name - 1
    kind = _RSL_KINDS.get(tokens[keyword].value)
    if tokens[keyword].kind != "KEYWORD" or kind is None:
        return None
    if has_parent and kind != SymbolKind.Class:
        return None
    if has_description and kind == SymbolKind.Function:
        return None
    if kind == SymbolKind.Class and keyword > 0:
        modifier = tokens[keyword - 1]
        if modifier.kind == "KEYWORD" and modifier.value in (
            "abstract",
            "final",
        ):
            keyword -= 1
    return _Header(tokens[keyword], tokens[name], kind)


def _position_mapper(
    source: str, codec: PositionCodec
) -> Callable[[int], Position]:
    starts = [0, *(match.end() for match in _LINE_BREAK.finditer(source))]
    ascii_source = source.isascii()

    def position_at(offset: int) -> Position:
        line = bisect_right(starts, offset) - 1
        start = starts[line]
        column = (
            offset - start
            if ascii_source
            else codec.client_num_units(source[start:offset])
        )
        return Position(line, column)

    return position_at


def _open_symbol(
    header: _Header, position_at: Callable[[int], Position]
) -> DocumentSymbol:
    location = header.selection.location
    selection = Range(
        position_at(location.start_pos), position_at(location.end_pos + 1)
    )
    name = header.selection.value
    if header.kind == SymbolKind.Function:
        name = f"checks {name}"
    return DocumentSymbol(
        name=name if name.strip() else location.text(),
        kind=header.kind,
        detail=header.detail,
        range=Range(
            position_at(header.start.location.start_pos), selection.end
        ),
        selection_range=selection,
        children=[] if header.kind == SymbolKind.Namespace else None,
    )


def _collect_symbols(
    tokens: list[Token], codec: PositionCodec, *, is_trlc: bool
) -> list[DocumentSymbol]:
    tokens = [token for token in tokens if token.kind != "COMMENT"]
    if not tokens:
        return []
    position_at = _position_mapper(tokens[0].location.lexer.content, codec)
    read_header = _trlc_header if is_trlc else _rsl_header
    result: list[DocumentSymbol] = []
    stack: list[DocumentSymbol | None] = []

    for index, token in enumerate(tokens):
        if token.kind == "C_BRA":
            header = read_header(tokens, index)
            if header is None:
                stack.append(None)
                continue
            # Only sections can contain declarations. A new header can
            # therefore resync after an unfinished record or schema body.
            while stack and (stack[-1] is None or stack[-1].children is None):
                stack.pop()
            stack.append(_open_symbol(header, position_at))
        elif token.kind == "C_KET" and stack:
            symbol = stack.pop()
            if symbol is None:
                continue
            symbol.range.end = position_at(token.location.end_pos + 1)
            parent = stack[-1] if stack else None
            siblings = parent.children if parent is not None else None
            (siblings if siblings is not None else result).append(symbol)

    # Keep completed entries visible if a containing section is unfinished.
    for symbol in stack:
        if symbol is not None and symbol.children:
            result.extend(symbol.children)
    return result


def register(server: ServerProtocol) -> None:
    """Register the native document outline handler."""

    @server.feature(TEXT_DOCUMENT_DOCUMENT_SYMBOL)
    def document_symbols(
        ls, params: DocumentSymbolParams
    ) -> list[DocumentSymbol]:
        uri = params.text_document.uri
        path = path_from_uri(uri)
        if not path or not path.endswith((".trlc", ".rsl")):
            return []
        resolved = resolve_document_tokens(ls, uri, path)
        if resolved is None:
            return []
        codec = ls.workspace.get_text_document(uri).position_codec
        return _collect_symbols(
            resolved.tokens, codec, is_trlc=path.endswith(".trlc")
        )
