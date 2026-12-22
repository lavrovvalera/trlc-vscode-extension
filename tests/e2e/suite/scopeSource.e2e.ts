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

import * as assert from "assert";
import * as vscode from "vscode";

import { activateExtension, hasError, scopeFolders, SELECT_SCOPE_SOURCE, waitForPublished } from "./scopeHelpers";

suite("TRLC scope source", () => {
    suiteSetup(async function () {
        this.timeout(60000);
        await activateExtension();
    });

    test("choosing and resetting a source reparses without reopening and keeps folders isolated", async function () {
        this.timeout(90000);
        const [first, second] = scopeFolders();
        const commands = await vscode.commands.getCommands(true);
        assert.ok(commands.includes(SELECT_SCOPE_SOURCE));

        const firstUnopened = vscode.Uri.joinPath(first.uri, "broken_reference", "broken_ref.trlc");
        const secondSample = vscode.Uri.joinPath(second.uri, "sample.trlc");
        const secondUnopened = vscode.Uri.joinPath(second.uri, "invalid_scope", "invalid.trlc");
        await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(secondSample));
        assert.deepStrictEqual(vscode.languages.getDiagnostics(secondUnopened), []);

        await vscode.commands.executeCommand(SELECT_SCOPE_SOURCE, {
            uri: secondSample.toString(),
            action: { type: "mode", mode: "repo" },
        });

        await waitForPublished(secondUnopened, hasError);
        assert.deepStrictEqual(vscode.languages.getDiagnostics(firstUnopened), []);

        await vscode.commands.executeCommand(SELECT_SCOPE_SOURCE, {
            uri: secondSample.toString(),
            action: { type: "reset" },
        });
        await waitForPublished(secondUnopened, diagnostics => diagnostics.length === 0);
        assert.deepStrictEqual(vscode.languages.getDiagnostics(firstUnopened), []);
    });
});
