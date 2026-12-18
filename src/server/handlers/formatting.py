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
"""Whitespace-preserving formatting for TRLC documents."""

import logging
import re
from io import StringIO

from lsprotocol.types import (
    TEXT_DOCUMENT_FORMATTING,
    DocumentFormattingParams,
    Position,
    Range,
    TextEdit,
)
from trlc.errors import Message_Handler, TRLC_Error
from trlc.lexer import Token, TRLC_Lexer

from ..server_protocol import ServerProtocol
from ..token_utils import path_from_uri

LOGGER = logging.getLogger(__name__)
_DELIMITER_PAIRS = {
    "BRA": "KET",
    "S_BRA": "S_KET",
    "C_BRA": "C_KET",
}
_CLOSING_DELIMITERS = frozenset(_DELIMITER_PAIRS.values())
_TIGHT_AFTER = frozenset(("DOT", "BRA", "S_BRA"))
_TIGHT_BEFORE = frozenset(("DOT", "COMMA", "KET", "S_KET"))
_TUPLE_SEPARATORS = frozenset(("AT", "COLON", "SEMICOLON"))
_SIGN_PREDECESSORS = _TIGHT_AFTER | {
    "ASSIGN",
    "COMMA",
    "AT",
    "COLON",
    "SEMICOLON",
}
_LINE_BREAK = re.compile(r"\r\n|[\r\n]")


def _lex(source: str, file_name: str) -> list[Token] | None:
    """Return all tokens, or None if the source cannot be lexed completely."""
    lexer = TRLC_Lexer(
        Message_Handler(out=StringIO(), brief=True), file_name, source
    )
    tokens = []
    try:
        while (token := lexer.token()) is not None:
            if token.kind == "COMMENT":
                text = token.location.text()
                if text.startswith("/*") and (
                    len(text) < 4 or not text.endswith("*/")
                ):
                    LOGGER.debug("Skipping format: unterminated block comment")
                    return None
            tokens.append(token)
    except TRLC_Error as error:
        LOGGER.debug("Skipping format: %s", error.message)
        return None
    return tokens


def _token_signature(tokens: list[Token]) -> list[tuple[str, object, str]]:
    signature = []
    for token in tokens:
        text = token.location.text()
        if (
            token.kind == "COMMENT"
            and text.startswith("//")
            and text.endswith("\r")
        ):
            text = text[:-1]
        signature.append((token.kind, token.value, text))
    return signature


def _inline_gap(tokens: list[Token], index: int, gap: str) -> str:
    current = tokens[index]
    previous = tokens[index - 1]
    if "COMMENT" in (previous.kind, current.kind):
        return " "
    if previous.kind in _TUPLE_SEPARATORS or current.kind in _TUPLE_SEPARATORS:
        return ""
    if current.kind in _TIGHT_BEFORE or previous.kind in _TIGHT_AFTER:
        return ""
    if previous.kind == "C_BRA" and current.kind == "C_KET":
        return ""
    if (
        previous.kind == "OPERATOR"
        and previous.value in ("+", "-")
        and current.kind in ("INTEGER", "DECIMAL")
    ):
        # Identifier tuple separators can also precede a signed number.
        before_sign = tokens[index - 2].kind if index > 1 else None
        return "" if before_sign in _SIGN_PREDECESSORS else gap
    return " "


def _starts_line(tokens: list[Token], index: int, top_level: bool) -> bool:
    current = tokens[index]
    previous = tokens[index - 1]
    if current.kind == "COMMENT":
        return False
    if previous.kind == "C_BRA":
        return current.kind != "C_KET"
    if current.kind == "C_KET" or previous.kind == "C_KET":
        return True
    if top_level:
        return (
            index > 1
            and previous.kind == "IDENTIFIER"
            and tokens[index - 2].kind == "KEYWORD"
            and tokens[index - 2].value in ("package", "import")
        )
    if current.kind == "IDENTIFIER":
        for next_index in range(index + 1, len(tokens)):
            kind = tokens[next_index].kind
            if kind != "COMMENT":
                return kind == "ASSIGN"
    return False


def _opens_section(tokens: list[Token], index: int) -> bool:
    if tokens[index].kind != "C_BRA":
        return False

    header = (
        tokens[i]
        for i in range(index - 1, -1, -1)
        if tokens[i].kind != "COMMENT"
    )
    title = next(header, None)
    keyword = next(header, None)
    return (
        title is not None
        and title.kind == "STRING"
        and keyword is not None
        and keyword.kind == "KEYWORD"
        and keyword.value == "section"
    )


def _gap(
    source_gap: str,
    tokens: list[Token],
    index: int,
    indentation: str,
    eol: str,
) -> str:
    breaks = _LINE_BREAK.findall(source_gap)
    if breaks:
        if len(breaks) > 1 and (
            tokens[index].kind == "C_KET" or _opens_section(tokens, index - 1)
        ):
            return breaks[0] + indentation
        return "".join(breaks) + indentation
    if _starts_line(tokens, index, not indentation):
        return eol + indentation
    return _inline_gap(tokens, index, source_gap)


def _delimiter_depths(tokens: list[Token]) -> list[int] | None:
    depths = []
    stack = []
    for token in tokens:
        if token.kind in _CLOSING_DELIMITERS:
            if not stack or stack.pop() != token.kind:
                return None
        depths.append(len(stack))
        if token.kind in _DELIMITER_PAIRS:
            stack.append(_DELIMITER_PAIRS[token.kind])
    return depths if not stack else None


def _render(
    source: str, tokens: list[Token], depths: list[int], indent: str
) -> str:
    first_break = _LINE_BREAK.search(source)
    eol = first_break.group() if first_break else "\n"
    parts = [tokens[0].location.text()]
    previous_end = tokens[0].location.end_pos + 1
    for index in range(1, len(tokens)):
        location = tokens[index].location
        parts.append(
            _gap(
                source[previous_end : location.start_pos],
                tokens,
                index,
                indent * depths[index],
                eol,
            )
        )
        parts.append(location.text())
        previous_end = location.end_pos + 1
    parts.append(eol)
    return "".join(parts)


def format_source(
    source: str,
    file_name: str,
    *,
    tab_size: int = 4,
    insert_spaces: bool = True,
) -> str:
    """Format token whitespace while preserving every token's exact text.

    Documents with lexing errors or unbalanced delimiters are
    returned unchanged. The output is re-lexed and accepted only when the
    complete token signature is identical to the input signature.
    """
    tokens = _lex(source, file_name)
    if tokens is None or not source:
        return source
    if not tokens:
        first_break = _LINE_BREAK.search(source)
        return first_break.group() if first_break else "\n"

    depths = _delimiter_depths(tokens)
    if depths is None:
        LOGGER.debug("Skipping format: unbalanced delimiters")
        return source

    indent = " " * tab_size if insert_spaces else "\t"
    formatted = _render(source, tokens, depths, indent)
    if formatted == source:
        return source

    formatted_tokens = _lex(formatted, file_name)
    if formatted_tokens is None or _token_signature(
        tokens
    ) != _token_signature(formatted_tokens):
        LOGGER.debug("Skipping format: token stream would change")
        return source
    return formatted


def register(server: ServerProtocol) -> None:
    """Register whole-document formatting for TRLC record files."""

    @server.feature(TEXT_DOCUMENT_FORMATTING)
    def document_formatting(
        ls, params: DocumentFormattingParams
    ) -> list[TextEdit]:
        uri = params.text_document.uri
        path = path_from_uri(uri)
        if not path or not path.endswith(".trlc"):
            return []

        options = params.options
        if options.tab_size <= 0:
            LOGGER.warning("Skipping format: tab size must be positive")
            return []

        document = ls.workspace.get_text_document(uri)
        try:
            source = document.source
        except OSError as error:
            LOGGER.debug("Skipping format: cannot read %s: %s", uri, error)
            return []
        formatted = format_source(
            source,
            path,
            tab_size=options.tab_size,
            insert_spaces=options.insert_spaces,
        )
        if formatted == source:
            return []

        lines = _LINE_BREAK.split(source)
        end = Position(
            line=len(lines) - 1,
            character=document.position_codec.client_num_units(lines[-1]),
        )
        return [TextEdit(Range(Position(0, 0), end), formatted)]
