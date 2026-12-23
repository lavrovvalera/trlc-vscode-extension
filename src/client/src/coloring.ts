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

import type { ConfigurationTarget, WorkspaceConfiguration } from "vscode";

export type ColoringStyle = "modern" | "classic";

export const COLORING_SECTION = "trlc.coloring";
export const STYLE_SETTING = "style";
/** Server modifier that package.json maps to the editor's normal text. */
export const PROSE_MODIFIER = "prose";

export function coloringStyle(value: unknown): ColoringStyle {
    return value === "classic" ? "classic" : "modern";
}

/** Returns LSP-encoded semantic token `data` with modifier `bit` cleared,
 * so Classic mode colors prose strings like any other string. */
export function withoutModifier(data: Uint32Array, bit: number): Uint32Array {
    const mask = ~(1 << bit) >>> 0;
    const result = Uint32Array.from(data);
    for (let index = 4; index < result.length; index += 5) {
        result[index] &= mask;
    }
    return result;
}

export interface ToggleResult {
    style: ColoringStyle;
    /** A workspace value still decides the style in this window. */
    overridden: boolean;
}

/** Flips the user-level coloring style. Workspace settings are never
 * written: they belong to the project, not to the user's preference. */
export async function toggleColoringStyle(
    config: Pick<WorkspaceConfiguration, "inspect" | "update">,
    userTarget: ConfigurationTarget,
): Promise<ToggleResult> {
    const inspected = config.inspect<string>(STYLE_SETTING);
    const current = coloringStyle(inspected?.globalValue ?? inspected?.defaultValue);
    const style: ColoringStyle = current === "modern" ? "classic" : "modern";
    await config.update(STYLE_SETTING, style, userTarget);
    return {
        style,
        overridden: inspected?.workspaceValue !== undefined || inspected?.workspaceFolderValue !== undefined,
    };
}
