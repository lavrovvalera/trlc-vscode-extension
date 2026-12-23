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
import type { ConfigurationTarget, WorkspaceConfiguration } from "vscode";

import { coloringStyle, toggleColoringStyle, withoutModifier } from "../coloring";

const USER_TARGET = 1 as ConfigurationTarget;

interface StyleValues {
    globalValue?: string;
    workspaceValue?: string;
    workspaceFolderValue?: string;
}

function styleConfig(values: StyleValues) {
    const updates: Array<[string, unknown, unknown]> = [];
    const config = {
        inspect: () => ({ key: "trlc.coloring.style", defaultValue: "modern", ...values }),
        update: async (section: string, value: unknown, target: unknown) => {
            updates.push([section, value, target]);
            values.globalValue = value as string;
        },
    } as unknown as Pick<WorkspaceConfiguration, "inspect" | "update">;
    return { config, updates };
}

describe("coloring style", () => {
    it("treats anything but classic as modern", () => {
        assert.strictEqual(coloringStyle("classic"), "classic");
        assert.strictEqual(coloringStyle("modern"), "modern");
        assert.strictEqual(coloringStyle(undefined), "modern");
        assert.strictEqual(coloringStyle("unknown"), "modern");
    });

    it("clears only the given modifier bit, leaving positions and types", () => {
        // Given: two tokens, each with the prose bit (4) and another bit
        const data = Uint32Array.from([0, 2, 5, 7, 0b10001, 1, 0, 3, 7, 0b10100]);

        // When: the prose bit is removed
        const masked = withoutModifier(data, 4);

        // Then: every modifier slot loses only that bit; the input is untouched
        assert.deepStrictEqual([...masked], [0, 2, 5, 7, 0b00001, 1, 0, 3, 7, 0b00100]);
        assert.strictEqual(data[4], 0b10001);
    });

    it("toggles the user value from the default and back", async () => {
        // Given: no user value, so the default (modern) applies
        const values: StyleValues = {};
        const { config, updates } = styleConfig(values);

        // When: toggling twice
        const first = await toggleColoringStyle(config, USER_TARGET);
        const second = await toggleColoringStyle(config, USER_TARGET);

        // Then: classic, then modern again, both written to user settings
        assert.deepStrictEqual([first.style, second.style], ["classic", "modern"]);
        assert.deepStrictEqual(updates, [
            ["style", "classic", USER_TARGET],
            ["style", "modern", USER_TARGET],
        ]);
    });

    it("flips the user value, not a workspace override, and reports it", async () => {
        // Given: user classic, overridden by the workspace with classic
        const { config, updates } = styleConfig({ globalValue: "classic", workspaceValue: "classic" });

        // When: toggling
        const result = await toggleColoringStyle(config, USER_TARGET);

        // Then: only the user value changes, and the override is reported
        assert.deepStrictEqual(result, { style: "modern", overridden: true });
        assert.deepStrictEqual(updates, [["style", "modern", USER_TARGET]]);
    });
});
