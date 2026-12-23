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
"""Syntax-only semantic token types for lex-only fallback tokens.

Fallback tokens carry no AST link, so identifiers are classified only where
the TRLC grammar fixes their role from the neighbouring tokens. Anything that
needs a symbol lookup stays unclassified: a dotted value such as ``A.B`` may
be a record in package ``A`` or literal ``B`` of enumeration ``A``, and schema
component declarations may carry defaults, unions and tuple separators.
"""

from typing import Optional, Sequence

from .token_utils import SEMANTIC_TOKEN_TYPES

_NAMESPACE = SEMANTIC_TOKEN_TYPES.index("namespace")
_TYPE = SEMANTIC_TOKEN_TYPES.index("type")
_VARIABLE = SEMANTIC_TOKEN_TYPES.index("variable")
_ENUM_MEMBER = SEMANTIC_TOKEN_TYPES.index("enumMember")
_PROPERTY = SEMANTIC_TOKEN_TYPES.index("property")

# In a .trlc file an undotted identifier after one of these tokens can only
# be a value, and the only undotted identifier value is a record reference
# (enumeration literals are always written as Enum.Literal).
_VALUE_START = frozenset(("ASSIGN", "S_BRA", "COMMA", "BRA"))


def _token(tokens: Sequence, index: int):
    return tokens[index] if 0 <= index < len(tokens) else None


def _is_kind(tok, kind: str) -> bool:
    return tok is not None and tok.kind == kind


def _is_keyword(tok, *words: str) -> bool:
    return _is_kind(tok, "KEYWORD") and tok.value in words


def _dotted_name(tokens: Sequence, start: int) -> list[int]:
    """Return the indices of the identifiers in ``A.B.C`` starting at *start*."""
    indices = [start]
    while _is_kind(_token(tokens, indices[-1] + 1), "DOT") and _is_kind(
        _token(tokens, indices[-1] + 2), "IDENTIFIER"
    ):
        indices.append(indices[-1] + 2)
    return indices


def _classify_qualified_type(
    tokens: Sequence, start: int, classes: dict[int, int]
) -> int:
    """Classify a qualified type name; return the index of its last part."""
    names = _dotted_name(tokens, start)
    for index in names[:-1]:
        classes[index] = _NAMESPACE
    classes[names[-1]] = _TYPE
    return names[-1]


def _classify_enum_body(
    tokens: Sequence, name_index: int, classes: dict[int, int]
) -> None:
    index = name_index + 1
    if _is_kind(_token(tokens, index), "STRING"):
        index += 1
    if not _is_kind(_token(tokens, index), "C_BRA"):
        return
    index += 1
    while (tok := _token(tokens, index)) is not None:
        # A keyword means the closing brace is still being typed.
        if tok.kind in ("C_KET", "KEYWORD"):
            return
        if tok.kind == "IDENTIFIER":
            classes[index] = _ENUM_MEMBER
        index += 1


def _classify_schema(tokens: Sequence, classes: dict[int, int]) -> None:
    for index, tok in enumerate(tokens):
        nxt = _token(tokens, index + 1)
        if not _is_kind(nxt, "IDENTIFIER"):
            continue
        if _is_keyword(tok, "type", "tuple", "enum"):
            classes[index + 1] = _TYPE
            if tok.value == "enum":
                _classify_enum_body(tokens, index + 1, classes)
        elif _is_keyword(tok, "extends", "checks"):
            _classify_qualified_type(tokens, index + 1, classes)


def _record_header_type_start(tokens: Sequence, name_index: int):
    """Return where ``Type`` starts in ``[Pkg.]Type Name {``, else ``None``."""
    if not _is_kind(_token(tokens, name_index + 1), "C_BRA"):
        return None
    index = name_index - 1
    if not _is_kind(_token(tokens, index), "IDENTIFIER"):
        return None
    while _is_kind(_token(tokens, index - 1), "DOT") and _is_kind(
        _token(tokens, index - 2), "IDENTIFIER"
    ):
        index -= 2
    return index


def _classify_records(tokens: Sequence, classes: dict[int, int]) -> None:
    for index, tok in enumerate(tokens):
        if tok.kind != "IDENTIFIER" or index in classes:
            continue
        prev = _token(tokens, index - 1)
        nxt = _token(tokens, index + 1)
        type_start = _record_header_type_start(tokens, index)
        if type_start is not None:
            _classify_qualified_type(tokens, type_start, classes)
            classes[index] = _VARIABLE
        elif _is_kind(nxt, "ASSIGN"):
            classes[index] = _PROPERTY
        elif (
            prev is not None
            and prev.kind in _VALUE_START
            and not _is_kind(nxt, "DOT")
        ):
            classes[index] = _VARIABLE


def classify_unlinked_tokens(
    tokens: Sequence, file_name: Optional[str]
) -> dict[int, int]:
    """Map token indices to semantic types for identifiers without AST links.

    *tokens* is a lex-only token list for *file_name*; only identifiers whose
    role is unambiguous from the token sequence appear in the result.
    """
    classes: dict[int, int] = {}
    for index, tok in enumerate(tokens):
        if _is_keyword(tok, "package", "import") and _is_kind(
            _token(tokens, index + 1), "IDENTIFIER"
        ):
            for name in _dotted_name(tokens, index + 1):
                classes[name] = _NAMESPACE
    suffix = (file_name or "").lower()
    if suffix.endswith(".rsl"):
        _classify_schema(tokens, classes)
    elif suffix.endswith(".trlc"):
        _classify_records(tokens, classes)
    return classes
