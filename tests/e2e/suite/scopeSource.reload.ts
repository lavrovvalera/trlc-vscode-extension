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

import { activateExtension, hasError, scopeFolders, SELECT_SCOPE_SOURCE, waitForPublished } from "./scopeHelpers";

/** Runs in a relaunched VS Code that shares the first phase's user data. */
suite("TRLC scope source after reload", () => {
    suiteSetup(async function () {
        this.timeout(60000);
        await activateExtension();
    });

    test("the stored folder choice survives a reload and Reset restores automatic", async function () {
        this.timeout(90000);
        const [, second] = scopeFolders();
        const secondSample = vscode.Uri.joinPath(second.uri, "sample.trlc");
        const secondUnopened = vscode.Uri.joinPath(second.uri, "invalid_scope", "invalid.trlc");
        await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(secondSample));

        await waitForPublished(secondUnopened, hasError);

        await vscode.commands.executeCommand(SELECT_SCOPE_SOURCE, {
            uri: secondSample.toString(),
            action: { type: "reset" },
        });
        await waitForPublished(secondUnopened, diagnostics => diagnostics.length === 0);
    });
});
