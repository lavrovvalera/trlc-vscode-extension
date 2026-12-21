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

import { statSync } from "fs";
import { dirname, join } from "path";
import type { Memento } from "vscode";

export type ScopeMode = "bazel" | "repo" | "directory" | "workspace";
export type ScopeSourceOrigin = "auto" | "chosen" | "setting";

interface LocalChoice {
    mode: ScopeMode;
    origin: "auto" | "chosen";
}

interface ModeInspection {
    globalValue?: ScopeMode | "auto";
    workspaceValue?: ScopeMode | "auto";
    workspaceFolderValue?: ScopeMode | "auto";
}

const SOURCE_KEY = "trlc.scopeSource:";

export function localScopeSource(state: Memento, folder: string): LocalChoice | undefined {
    return state.get<LocalChoice>(SOURCE_KEY + folder);
}

export function storeScopeSource(state: Memento, folder: string, choice: LocalChoice): Thenable<void> {
    return state.update(SOURCE_KEY + folder, choice);
}

export function explicitScopeMode(setting: ModeInspection | undefined): ScopeMode | "auto" | undefined {
    return setting?.workspaceFolderValue ?? setting?.workspaceValue ?? setting?.globalValue;
}

export function scopeConfiguration(config: unknown, choice: LocalChoice | undefined, setting: ModeInspection | undefined) {
    const explicit = explicitScopeMode(setting);
    const mode = choice?.mode ?? explicit ?? "auto";
    const origin: ScopeSourceOrigin = choice?.origin ?? (mode === "auto" ? "auto" : "setting");
    return {
        ...(config && typeof config === "object" ? config : {}),
        parseMode: mode,
        scopeSourceOrigin: origin,
    };
}

export function detectScopeSources(folder: string): ScopeMode[] {
    const bazelMarkers = ["MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel", "REPO.bazel"];
    for (let directory = folder; ; directory = dirname(directory)) {
        if (bazelMarkers.some(marker => statSync(join(directory, marker), { throwIfNoEntry: false })?.isFile())) {
            return ["bazel"];
        }
        if (dirname(directory) === directory) {
            return [];
        }
    }
}

export class ScopeSourcePrompt {
    private readonly seen = new Set<string>();

    async offer(
        state: Memento,
        folder: string,
        candidates: ScopeMode[],
        setting: ScopeMode | "auto" | undefined,
        ask: () => Thenable<"bazel" | "repo" | "later" | undefined>,
    ): Promise<boolean> {
        if (this.seen.has(folder) || localScopeSource(state, folder)
            || (setting !== undefined && setting !== "auto") || !candidates.includes("bazel")) {
            return false;
        }
        this.seen.add(folder);
        const answer = await ask();
        if (answer === "bazel" || answer === "repo") {
            await storeScopeSource(state, folder, {
                mode: answer,
                origin: answer === "bazel" ? "auto" : "chosen",
            });
            return true;
        }
        return false;
    }
}
