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

import type { Memento } from "vscode";

export interface BazelOwnerInfo {
    label: string;
    ruleClass: string;
    macro: string | null;
    closureSize: number | null;
    exclusion: string | null;
}

const OUTCOME_TEXT = {
    pending: "Waiting for Bazel discovery",
    noWorkspace: "No Bazel workspace found",
    noOwner: "No target directly references this file in its Bazel package",
    excludedOwners: "Only excluded targets found",
    failed: "Bazel query failed",
    partial: "Partial Bazel query result",
    missingTarget: "Bazel target no longer exists",
    staleOwner: "Saved Bazel target is no longer eligible",
    success: "Bazel query succeeded",
};

export function describeBazelOutcome(outcome: keyof typeof OUTCOME_TEXT): string {
    return OUTCOME_TEXT[outcome];
}

export interface BazelScopeInfo {
    root: string | null;
    outcome: keyof typeof OUTCOME_TEXT;
    detail: string | null;
    selectedOwner: string | null;
    publishedOwner: string | null;
    preferredOwner: string | null;
    owners: BazelOwnerInfo[];
}

export function eligibleBazelTargets(info: BazelScopeInfo | undefined): BazelOwnerInfo[] {
    return info?.owners.filter(owner => owner.exclusion === null) ?? [];
}

export function describeOwner(owner: BazelOwnerInfo): string {
    const rule = owner.macro ? `${owner.ruleClass}, macro ${owner.macro}` : owner.ruleClass;
    return `${rule}; ${owner.exclusion ?? `${owner.closureSize} parse files`}`;
}

export function formatBazelScope(uri: string, info: BazelScopeInfo): string {
    const lines = [
        `TRLC Bazel scope: ${uri}`,
        `Bazel root: ${info.root ?? "(none)"}`,
        `Last query: ${describeBazelOutcome(info.outcome)}`,
        `Selected target: ${info.selectedOwner ?? "(none)"}`,
        `Published target: ${info.publishedOwner ?? "(none)"}`,
        `Saved choice: ${info.preferredOwner ?? "(automatic)"}`,
    ];
    if (info.detail) {
        lines.push(info.detail);
    }
    for (const owner of info.owners) {
        lines.push(`${owner.exclusion ? "Excluded" : "Eligible"}: ${owner.label} (${describeOwner(owner)})`);
    }
    return lines.join("\n");
}

const OWNER_KEY = "trlc.bazelOwner:";

export function storedBazelOwners(state: Memento): Record<string, string> {
    const owners: Record<string, string> = {};
    for (const key of state.keys()) {
        if (!key.startsWith(OWNER_KEY)) {
            continue;
        }
        const label = state.get<string>(key);
        if (typeof label === "string") {
            owners[key.slice(OWNER_KEY.length)] = label;
        }
    }
    return owners;
}

export async function storeBazelOwner(state: Memento, uri: string, label: string | null): Promise<void> {
    await state.update(OWNER_KEY + uri, label ?? undefined);
}

export async function removeMissingBazelOwner(state: Memento, uri: string, label: string): Promise<void> {
    if (state.get<string>(OWNER_KEY + uri) === label) {
        await storeBazelOwner(state, uri, null);
    }
}

/** Forgets saved target choices for files that no longer exist. */
export async function pruneBazelOwners(state: Memento, exists: (uri: string) => boolean): Promise<void> {
    for (const uri of Object.keys(storedBazelOwners(state))) {
        if (!exists(uri)) {
            await storeBazelOwner(state, uri, null);
        }
    }
}
