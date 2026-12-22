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

import { describeOwner, eligibleBazelTargets, storeBazelOwner, type BazelScopeInfo } from "./bazelScope";

export type ScopeMode = "bazel" | "repo" | "directory" | "workspace";
export type ScopeSourceOrigin = "auto" | "chosen" | "setting";

export interface LocalChoice {
    mode: ScopeMode;
    origin: "auto" | "chosen";
}

export interface ModeInspection {
    globalValue?: ScopeMode | "auto";
    workspaceValue?: ScopeMode | "auto";
    workspaceFolderValue?: ScopeMode | "auto";
}

const SOURCE_KEY = "trlc.scopeSource:";

export function localScopeSource(state: Memento, folder: string): LocalChoice | undefined {
    return state.get<LocalChoice>(SOURCE_KEY + folder);
}

export function storeScopeSource(state: Memento, folder: string, choice: LocalChoice | undefined): Thenable<void> {
    return state.update(SOURCE_KEY + folder, choice);
}

export function explicitScopeMode(setting: ModeInspection | undefined): ScopeMode | "auto" | undefined {
    return setting?.workspaceFolderValue ?? setting?.workspaceValue ?? setting?.globalValue;
}

/** Resolves the effective source: a picker choice, then an explicit setting, then detection (including Bazel consent). */
export function scopeConfiguration(config: unknown, choice: LocalChoice | undefined, setting: ModeInspection | undefined) {
    const explicit = explicitScopeMode(setting);
    let mode: ScopeMode | "auto";
    let origin: ScopeSourceOrigin;
    if (choice?.origin === "chosen") {
        [mode, origin] = [choice.mode, "chosen"];
    } else if (explicit !== undefined && explicit !== "auto") {
        [mode, origin] = [explicit, "setting"];
    } else {
        [mode, origin] = [choice?.mode ?? "auto", "auto"];
    }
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

export type ScopeSourceAction =
    | { type: "automatic" }
    | { type: "mode"; mode: ScopeMode }
    | { type: "owner"; label: string | null }
    | { type: "reset" };

export type ScopeSourceEntry =
    | { separator: string }
    | { label: string; description?: string; detail?: string; picked?: boolean; action: ScopeSourceAction };

export interface ScopeSourceContext {
    candidates: ScopeMode[];
    setting: ScopeMode | "auto" | undefined;
    choice: LocalChoice | undefined;
    /** Only present once Bazel is the active source; never queried before. */
    bazel: BazelScopeInfo | undefined;
    ownerOverride: string | undefined;
}

const MODE_NAMES: Record<ScopeMode, string> = {
    bazel: "Bazel targets",
    repo: "All TRLC files in this folder",
    directory: "Files in this directory only",
    workspace: "Open files and their schemas",
};

function automaticDescription(context: ScopeSourceContext): string {
    if (context.setting && context.setting !== "auto") {
        return `Uses trlcServer.parseMode: ${context.setting}`;
    }
    return context.candidates.includes("bazel")
        ? "Bazel workspace detected: uses Bazel targets"
        : "No build system detected: uses open files and their schemas";
}

/** Lists the picker entries; owners only come from an already-running Bazel source. */
export function scopeSourceEntries(context: ScopeSourceContext): ScopeSourceEntry[] {
    const chosen = context.choice?.origin === "chosen" ? context.choice.mode : undefined;
    const entries: ScopeSourceEntry[] = [{
        label: "Automatic (recommended)",
        description: automaticDescription(context),
        picked: chosen === undefined,
        action: { type: "automatic" },
    }];
    const owners = eligibleBazelTargets(context.bazel);
    if (owners.length) {
        entries.push({ separator: "Bazel targets" });
        owners.forEach((owner, index) => entries.push({
            label: owner.label,
            description: describeOwner(owner),
            detail: [
                index === 0 ? "Default target" : undefined,
                owner.label === context.bazel?.publishedOwner ? "Current parsed scope" : undefined,
            ].filter(Boolean).join(" · ") || undefined,
            picked: owner.label === (context.ownerOverride ?? context.bazel?.publishedOwner),
            action: { type: "owner", label: index === 0 ? null : owner.label },
        }));
    } else if (context.candidates.includes("bazel")) {
        entries.push({ separator: "Bazel targets" }, {
            label: MODE_NAMES.bazel,
            description: "Starts a Bazel server; targets are listed once it runs",
            picked: chosen === "bazel",
            action: { type: "mode", mode: "bazel" },
        });
    }
    entries.push({ separator: "Other" });
    for (const mode of ["repo", "directory", "workspace"] as const) {
        entries.push({ label: MODE_NAMES[mode], description: mode, picked: chosen === mode, action: { type: "mode", mode } });
    }
    entries.push({ separator: "" }, {
        label: "Reset to automatic",
        description: "Forget this folder's source and this file's Bazel target choice",
        action: { type: "reset" },
    });
    return entries;
}

export function bazelTargetEntries(entries: ScopeSourceEntry[]): ScopeSourceEntry[] {
    const targets = entries.filter(entry => !("separator" in entry) && entry.action.type === "owner");
    return targets.length ? [{ separator: "Bazel targets" }, ...targets] : [];
}

export interface AppliedScopeSource {
    configChanged: boolean;
    /** Owner override to send to the server; `undefined` leaves it unchanged. */
    owner?: string | null;
}

/** Persists *action* locally for *folder* (source) and *uri* (owner); never touches settings. */
export async function applyScopeSource(
    state: Memento,
    folder: string,
    uri: string,
    action: ScopeSourceAction,
    context: Pick<ScopeSourceContext, "candidates" | "setting">,
): Promise<AppliedScopeSource> {
    const before = JSON.stringify(localScopeSource(state, folder));
    let owner: string | null | undefined;
    switch (action.type) {
        case "owner":
            await storeBazelOwner(state, uri, action.label);
            return { configChanged: false, owner: action.label };
        case "mode":
            await storeScopeSource(state, folder, { mode: action.mode, origin: "chosen" });
            break;
        case "automatic": {
            const explicit = context.setting && context.setting !== "auto";
            const detected = !explicit && context.candidates.includes("bazel");
            await storeScopeSource(state, folder, detected ? { mode: "bazel", origin: "auto" } : undefined);
            break;
        }
        case "reset":
            await storeScopeSource(state, folder, undefined);
            await storeBazelOwner(state, uri, null);
            owner = null;
            break;
    }
    return { configChanged: JSON.stringify(localScopeSource(state, folder)) !== before, owner };
}
