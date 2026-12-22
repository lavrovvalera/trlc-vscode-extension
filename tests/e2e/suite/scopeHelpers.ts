/* -------------------------------------------------------------------------
 * TRLC VSCode Extension
 * Copyright (C) 2026 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
 *
 * This file is part of the TRLC VSCode Extension.
 *
 * The TRLC VSCode Extension is free software: you can redistribute it
 * and/or modify it under the terms of the GNU General Public License
 * as published by the Free Software Foundation, either version 3 of
 * the License, or (at your option) any later version.
 *
 * The TRLC VSCode Extension is distributed in the hope that it will be
 * useful, but WITHOUT ANY WARRANTY; without even the implied warranty
 * of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
 * General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with TRLC. If not, see <https://www.gnu.org/licenses/>.
 * ----------------------------------------------------------------------- */
"use strict";

import * as vscode from "vscode";

export const SELECT_SCOPE_SOURCE = "extension.selectTrlcScopeSource";

export function scopeFolders(): [vscode.WorkspaceFolder, vscode.WorkspaceFolder] {
    const [first, second] = vscode.workspace.workspaceFolders ?? [];
    if (!first || !second) {
        throw new Error("Expected the two-folder e2e workspace");
    }
    return [first, second];
}

export async function activateExtension(): Promise<void> {
    const extension = vscode.extensions.getExtension("bmw-group.trlc-vscode-extension");
    if (!extension) {
        throw new Error("Expected the TRLC extension to be loaded");
    }
    await extension.activate();
}

/** Resolves once *uri*'s published diagnostics satisfy *accept*. */
export function waitForPublished(
    uri: vscode.Uri,
    accept: (diagnostics: vscode.Diagnostic[]) => boolean,
    timeoutMs = 30000,
): Promise<vscode.Diagnostic[]> {
    const current = vscode.languages.getDiagnostics(uri);
    if (accept(current)) {
        return Promise.resolve(current);
    }
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
            disposable.dispose();
            reject(new Error(`Timed out waiting for diagnostics on ${uri.toString()}`));
        }, timeoutMs);
        const disposable = vscode.languages.onDidChangeDiagnostics(event => {
            if (!event.uris.some(changed => changed.toString() === uri.toString())) {
                return;
            }
            const diagnostics = vscode.languages.getDiagnostics(uri);
            if (accept(diagnostics)) {
                clearTimeout(timer);
                disposable.dispose();
                resolve(diagnostics);
            }
        });
    });
}

export const hasError = (diagnostics: vscode.Diagnostic[]) =>
    diagnostics.some(diagnostic => diagnostic.severity === vscode.DiagnosticSeverity.Error);
