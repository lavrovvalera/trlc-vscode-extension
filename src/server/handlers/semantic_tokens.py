# *******************************************************************************
# TRLC VSCode Extension
# Copyright (C) 2025 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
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
"""Semantic tokens handler."""

import logging
import re
from typing import Optional

from lsprotocol.types import (
    TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
    SemanticTokens,
    SemanticTokensLegend,
    SemanticTokensParams,
)

from ..semantic_modifiers import (
    SEMANTIC_TOKEN_MODIFIERS,
    compute_token_modifiers,
)
from ..server_protocol import ServerProtocol
from ..syntax_tokens import classify_unlinked_tokens
from ..token_utils import (
    SEMANTIC_TOKEN_TYPES,
    get_token_semantic_type,
    path_from_uri,
    position_mapper,
    resolve_document_tokens,
)

LOGGER = logging.getLogger(__name__)
_STRING = SEMANTIC_TOKEN_TYPES.index("string")
_LINE_PART = re.compile(r"[^\r\n]+")


def _segments(token, mappers: dict, codec):
    """Yield ``(line, character, length)`` for each line *token* covers.

    Clients need not support multi-line tokens, so a multi-line string is
    split into one token per line. Tokens with a lexer are positioned in the
    negotiated encoding; bare locations fall back to TRLC's own columns.
    """
    loc = token.location
    lexer = getattr(loc, "lexer", None)
    if lexer is None or codec is None:
        yield (
            loc.line_no - 1,
            loc.col_no - 1,
            loc.end_pos - loc.start_pos + 1,
        )
        return
    position_at = mappers.get(id(lexer))
    if position_at is None:
        position_at = mappers[id(lexer)] = position_mapper(
            lexer.content, codec
        )
    text = lexer.content[loc.start_pos : loc.end_pos + 1]
    for part in _LINE_PART.finditer(text):
        start = position_at(loc.start_pos + part.start())
        end = position_at(loc.start_pos + part.end())
        yield start.line, start.character, end.character - start.character


def _encode_tokens(
    all_tokens: list,
    identifier_types: Optional[dict[int, int]] = None,
    modifiers: Optional[dict[int, int]] = None,
    codec=None,
) -> list:
    """Encode *all_tokens* in the LSP semantic token delta format.

    *identifier_types* maps token indices to types for identifiers that have
    no AST link (see :func:`~server.syntax_tokens.classify_unlinked_tokens`);
    *modifiers* maps token indices to modifier bitsets (see
    :func:`~server.semantic_modifiers.compute_token_modifiers`). *codec*
    converts positions to the negotiated encoding.
    Returns the flat integer array for ``SemanticTokens.data``.
    See https://microsoft.github.io/language-server-protocol/specifications/
    lsp/3.17/specification/#textDocument_semanticTokens
    """
    cur_line = 0
    cur_col = 0
    data = []
    mappers: dict = {}
    for index, token in enumerate(all_tokens):
        sem_type = get_token_semantic_type(token)
        if sem_type is None and identifier_types:
            sem_type = identifier_types.get(index)
        if (
            sem_type is None
            and getattr(token, "kind", None) == "STRING"
            and getattr(token.location, "lexer", None) is not None
        ):
            sem_type = _STRING
        if sem_type is None:
            continue
        if token.location.end_pos < token.location.start_pos:
            # Malformed token span — skip it rather than aborting the whole
            # response, so the rest of the file still gets highlighted.
            LOGGER.warning(
                "Skipping token with invalid span at %s:%d",
                token.location.file_name,
                token.location.line_no,
            )
            continue
        bits = modifiers.get(index, 0) if modifiers else 0
        for line, column, length in _segments(token, mappers, codec):
            if length <= 0:
                continue
            data += [
                line - cur_line,
                column if line > cur_line else column - cur_col,
                length,
                sem_type,
                bits,
            ]
            cur_line, cur_col = line, column
    return data


def register(server: "ServerProtocol") -> None:
    """Register the semantic tokens handler on *server*."""

    @server.feature(
        TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
        SemanticTokensLegend(
            token_types=SEMANTIC_TOKEN_TYPES,
            token_modifiers=SEMANTIC_TOKEN_MODIFIERS,
        ),
    )
    def semantic_tokens(ls, params: SemanticTokensParams):
        """Return full semantic token data for the given document."""
        uri = params.text_document.uri
        file_path = path_from_uri(uri)

        # Reuse tokens from the last parse when available (provides AST-aware
        # type classification for IDENTIFIER tokens); falls back to a
        # lex-only pass over the live buffer otherwise. ParseContext.result
        # is replaced wholesale (never mutated in place) by the ParseEngine
        # worker thread, so reading it via snapshot() here is race-free
        # without a lock.
        resolved = resolve_document_tokens(ls, uri, file_path)
        if resolved is None or not resolved.tokens:
            return SemanticTokens(data=[])

        identifier_types = (
            None
            if resolved.ast_available
            else classify_unlinked_tokens(resolved.tokens, file_path)
        )
        config = ls.get_config_for_uri(uri)
        prose_fields = {
            name
            for name in (
                config.hover_description_component,
                config.hover_summary_component,
            )
            if name
        }
        modifiers = compute_token_modifiers(
            resolved.tokens, file_path, prose_fields
        )
        return SemanticTokens(
            data=_encode_tokens(
                resolved.tokens,
                identifier_types,
                modifiers,
                ls.workspace.position_codec,
            )
        )
