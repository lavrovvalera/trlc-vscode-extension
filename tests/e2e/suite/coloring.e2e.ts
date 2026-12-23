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
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

interface DecodedToken {
    line: number;
    character: number;
    length: number;
    type: string;
    modifiers: string[];
}

async function decodedTokens(uri: vscode.Uri): Promise<DecodedToken[]> {
    const legend = await vscode.commands.executeCommand<vscode.SemanticTokensLegend>(
        "vscode.provideDocumentSemanticTokensLegend", uri
    );
    const tokens = await vscode.commands.executeCommand<vscode.SemanticTokens | undefined>(
        "vscode.provideDocumentSemanticTokens", uri
    );
    const result: DecodedToken[] = [];
    let line = 0;
    let character = 0;
    const data = tokens?.data ?? new Uint32Array();
    for (let index = 0; index < data.length; index += 5) {
        line += data[index];
        character = data[index] === 0 ? character + data[index + 1] : data[index + 1];
        result.push({
            line,
            character,
            length: data[index + 2],
            type: legend.tokenTypes[data[index + 3]],
            modifiers: legend.tokenModifiers.filter((_, bit) => data[index + 4] & (1 << bit)),
        });
    }
    return result;
}

/** Waits until the record's tokens come from a parse, not the lex-only
 * fallback: only the parsed AST marks `status` as an optional field. */
async function parsedTokens(uri: vscode.Uri): Promise<DecodedToken[]> {
    const deadline = Date.now() + 30000;
    for (;;) {
        const tokens = await decodedTokens(uri);
        if (tokens.some(token => token.modifiers.includes("optional"))) {
            return tokens;
        }
        assert.ok(Date.now() < deadline, "Timed out waiting for parsed semantic tokens");
        await new Promise(resolve => setTimeout(resolve, 200));
    }
}

function userSetting(): unknown {
    const file = path.join(process.env.TRLC_E2E_USER_DATA_DIR ?? "", "User", "settings.json");
    return JSON.parse(fs.readFileSync(file, "utf-8"))["trlc.coloring.style"];
}

function withoutProse(tokens: DecodedToken[]): DecodedToken[] {
    return tokens.map(token => ({ ...token, modifiers: token.modifiers.filter(name => name !== "prose") }));
}

suite("TRLC coloring style", () => {
    const [workspaceFolder] = vscode.workspace.workspaceFolders ?? [];
    let recordUri: vscode.Uri;

    suiteSetup(async function () {
        this.timeout(60000);
        assert.ok(workspaceFolder, "Expected a workspace folder to be open");
        await vscode.extensions.getExtension("bmw-group.trlc-vscode-extension")?.activate();
        const folder = vscode.Uri.joinPath(workspaceFolder.uri, "coloring");
        await vscode.workspace.openTextDocument(vscode.Uri.joinPath(folder, "notes.rsl"));
        recordUri = vscode.Uri.joinPath(folder, "notes.trlc");
        await vscode.window.showTextDocument(recordUri);
    });

    suiteTeardown(async () => {
        await vscode.workspace.getConfiguration("trlc.coloring").update(
            "style", undefined, vscode.ConfigurationTarget.Global
        );
    });

    test("Modern is the default and marks every line of prose", async function () {
        this.timeout(40000);
        const inspected = vscode.workspace.getConfiguration("trlc.coloring").inspect<string>("style");
        assert.strictEqual(inspected?.globalValue, undefined);
        assert.strictEqual(vscode.workspace.getConfiguration("trlc.coloring").get("style"), "modern");

        const strings = (await parsedTokens(recordUri)).filter(token => token.type === "string");

        assert.deepStrictEqual(
            strings.map(token => [token.line, token.character, token.modifiers]),
            [[22, 18, ["prose"]], [23, 0, ["prose"]], [24, 13, []]]
        );
    });

    test("toggling switches the user setting and back, leaving other tokens alone", async function () {
        this.timeout(40000);
        const modern = await parsedTokens(recordUri);

        const first = await vscode.commands.executeCommand("extension.toggleTrlcColoringStyle");
        const classic = await parsedTokens(recordUri);
        assert.strictEqual(first, "classic");
        assert.strictEqual(userSetting(), "classic");
        assert.ok(classic.every(token => !token.modifiers.includes("prose")));
        assert.deepStrictEqual(classic, withoutProse(modern));

        const second = await vscode.commands.executeCommand("extension.toggleTrlcColoringStyle");
        assert.strictEqual(second, "modern");
        assert.strictEqual(userSetting(), "modern");
        assert.deepStrictEqual(await parsedTokens(recordUri), modern);
        const inspected = vscode.workspace.getConfiguration("trlc.coloring").inspect<string>("style");
        assert.strictEqual(inspected?.workspaceValue, undefined);
    });
});
