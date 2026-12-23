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
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";

interface SyntaxToken {
    c: string;
    t: string;
    r: { dark_plus: string; light_plus: string };
}

async function captureSyntaxTokens(filename: string, lines: string[]): Promise<SyntaxToken[]> {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "trlc-grammar-"));
    try {
        const file = path.join(directory, filename);
        fs.writeFileSync(file, lines.join("\r\n"));
        // Use the pinned host's TextMate capture so scopes come from the real
        // grammar and theme engine, without opening a document or starting LSP.
        return await vscode.commands.executeCommand<SyntaxToken[]>(
            "_workbench.captureSyntaxTokens", vscode.Uri.file(file)
        );
    } finally {
        fs.rmSync(directory, { recursive: true });
    }
}

suite("TRLC TextMate grammar", () => {
    test("keeps record identifiers, field names and number literals intact", async () => {
        const tokens = await captureSyntaxTokens("number_sample.trlc", [
            "package Demo",
            "Example REQ_001 {",
            "    bits_2 = 0b1010",
            "    ratio=1.5",
            "    count = 42",
            "    mask = 0xAB_CD",
            "    text = \"other = 123\"",
            "    // ignored = 456",
            "}",
        ]);

        assert.ok(tokens.some(token => token.c.includes("REQ_001") && token.t === "source.trlc"));
        assert.deepStrictEqual(
            tokens.filter(token => token.t.includes("constant.numeric")).map(token => token.c),
            ["0b1010", "1.5", "42", "0xAB_CD"]
        );
        assert.deepStrictEqual(
            tokens.filter(token => token.t.includes("variable.other.property")).map(token => token.c),
            ["bits_2", "ratio", "count", "mask", "text"]
        );
    });

    test("uses semantic keyword colors without treating check operands as assignments", async () => {
        const tokens = await captureSyntaxTokens("keyword_sample.rsl", [
            "package Demo",
            "type Example {",
            "    valid optional Boolean",
            "    values Integer [0 .. *]",
            "}",
            "checks Example {",
            "    valid == true, error \"A message\"",
            "    (forall item in values => item > 0), error \"Expected positive values\"",
            "}",
        ]);

        for (const keyword of ["package", "type", "optional", "checks", "true", "error"]) {
            const token = tokens.find(candidate => candidate.c === keyword);
            assert.ok(token, `Expected a token for ${keyword}`);
            assert.ok(token.t.includes("keyword.control"), token.t);
            assert.match(token.r.dark_plus, /: #C586C0(?:FF)?$/);
            assert.match(token.r.light_plus, /: #AF00DB(?:FF)?$/);
        }
        assert.deepStrictEqual(
            tokens.filter(token => token.t.includes("variable.other.property")).map(token => token.c),
            []
        );
    });
});
