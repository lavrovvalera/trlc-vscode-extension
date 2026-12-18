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
"""Workspace record search over already published parse scopes."""

from collections.abc import Callable

from lsprotocol.types import (
    WORKSPACE_SYMBOL,
    Location,
    Position,
    Range,
    SymbolInformation,
    SymbolKind,
    WorkspaceSymbolParams,
)
from trlc.lexer import Lexer_Base

from ..parse_guard import normalize_fs_path
from ..server_protocol import ServerProtocol
from ..token_utils import position_mapper, uri_from_file

_RESULT_LIMIT = 100


def register(server: ServerProtocol) -> None:
    """Register native Go to Symbol in Workspace."""

    @server.feature(WORKSPACE_SYMBOL)
    def workspace_symbols(
        ls: ServerProtocol, params: WorkspaceSymbolParams
    ) -> list[SymbolInformation]:
        query = params.query.strip().casefold()
        if not query:
            return []

        results: list[SymbolInformation] = []
        seen: set[tuple[str, int, int]] = set()
        positions: dict[Lexer_Base, Callable[[int], Position]] = {}
        for context in ls.store.snapshot_contexts().values():
            snapshot = context.snapshot()
            for record in snapshot.vsm.stab.iter_record_objects():
                name = (
                    record.fully_qualified_name()
                    if "." in query
                    else record.name
                )
                if query not in name.casefold():
                    continue

                ref = record.location
                uri = uri_from_file(normalize_fs_path(ref.file_name))
                if ref.lexer not in positions:
                    positions[ref.lexer] = position_mapper(
                        ref.lexer.content, ls.workspace.position_codec
                    )
                position_at = positions[ref.lexer]
                start = position_at(ref.start_pos)
                key = (uri, start.line, start.character)
                if key in seen:
                    continue
                seen.add(key)
                results.append(
                    SymbolInformation(
                        name=name,
                        kind=SymbolKind.Object,
                        container_name=record.n_package.name,
                        location=Location(
                            uri=uri,
                            range=Range(start, position_at(ref.end_pos + 1)),
                        ),
                    )
                )
                if len(results) == _RESULT_LIMIT:
                    return results
        return results
