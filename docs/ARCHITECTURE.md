# Architecture

**Audience: Developer.** Assumes familiarity with the codebase; describes
internal structure, not usage. For day-to-day usage see
[USER_GUIDE.md](USER_GUIDE.md); for build/test/debug workflows see
[DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md); for building on top of this extension
see [CORPORATE_INTEGRATION.md](CORPORATE_INTEGRATION.md).

---

## System Overview

Two independent OS processes, one wire protocol between them:

- **Client** — either the VS Code extension host (`src/client`, Node.js,
  `vscode-languageclient`) or a JetBrains IDE running the **lsp4ij** plugin
  (config in [`lsp4ij-template/`](../lsp4ij-template/)). Owns editor UI,
  document sync, and the server process's lifecycle.
- **Server** — one Python process per workspace (`src/server`, pygls-based
  `TrlcLanguageServer`), entry point `python -m server` (`__main__.py`). Owns
  all TRLC semantics: parsing, symbol tables, diagnostics, completion, hover,
  navigation.

Both clients speak the same protocol to the same server binary — LSP
(JSON-RPC 2.0) over **stdio** by default (`trlc_server.start_io()`; TCP/WS
exist for manual debugging, see `__main__.py`). A client only needs to spawn
the process, speak LSP over its stdin/stdout, and render whatever the server
returns.

```mermaid
flowchart LR
    subgraph Client["LSP Client — pick one"]
        VSC["VS Code Extension Host (Node.js)<br/>src/client/src/extension.ts"]
        JB["JetBrains IDE + lsp4ij plugin<br/>lsp4ij-template/"]
    end

    VSC -->|"JSON-RPC 2.0 over stdio<br/>(spawns + owns the process)"| LS
    JB -->|"JSON-RPC 2.0 over stdio<br/>(spawns + owns the process)"| LS

    subgraph Server["TRLC Language Server — one Python process per workspace"]
        LS["TrlcLanguageServer (pygls)<br/>src/server"]
    end

    LS --> TRLC["TRLC library<br/>lex → parse → symbol table → (CVC5 verify)"]
```

- The **client** owns the server subprocess: spawns it, sends `initialize`,
  and performs a clean `shutdown`/`exit` on deactivate (see
  [Concurrency § Process & thread ownership](#process--thread-ownership)).
- The **server** is stateless about editor chrome: it knows only documents,
  LSP capabilities, and `trlcServer.*` settings pushed to it. All
  TRLC-specific logic (scoping, parsing, diagnostics) lives server-side, so a
  new client needs to be LSP-correct, not TRLC-aware.

### Class diagram

One `TrlcLanguageServer` per process, holding the shared components every
handler and the parse worker read:

```mermaid
classDiagram
    class TrlcLanguageServer {
        +ContextStore store
        +File_Handler fh
        +ReferenceResolver refs
        +BazelManagerCache bazel_cache
        +ParseEngine engine
        +uri_to_scope_id(uri) str
        +get_context_for_uri(uri) ParseContext
        +apply_config(config, folder_uri)
        +stop_engine()
    }
    class ContextStore {
        -RLock lock
        -dict contexts
        -dict folder_configs
        -dict uri_scope_map
        +add_file(scope_id, uri, content, factory)
        +remove_file(uri)
        +snapshot_contexts() dict
        +get_context_for_uri(uri) ParseContext
    }
    class ParseContext {
        +str scope_id
        +ParseResult result
        +dict open_files
        +ParseMode parse_mode
        +snapshot() ParseResult
    }
    class ParseResult {
        +Vscode_Source_Manager vsm
        +dict diagnostics
        +str fallback_reason
    }
    class ParseEngine {
        -Thread worker
        +queue_event(kind, uri, content)
        +validate()
        +stop(join, timeout)
    }
    class BazelManagerCache {
        -dict entries
        +get_or_build(cache_key, factory) BazelTargetManager
        +clear()
    }
    class ScopeStrategy {
        <<Protocol>>
        +discover(vsm, folder_path, config, ls, scope_id) str
        +scope_id(uri, folder_uri, config, resolve_bazel_target) str
        +scope_root(scope_id, sample_uri) str
    }
    class WorkspaceScopeStrategy
    class DirectoryScopeStrategy
    class RepoScopeStrategy
    class BazelScopeStrategy
    class ServerConfig {
        +ParseMode parse_mode
        +bool verify_mode
        +tuple exclude_patterns
        +str bazel_executable
    }
    class ReferenceResolver {
        -WeakKeyDictionary index_cache
        +resolve(ls, file_path, line, col) list
    }

    TrlcLanguageServer *-- ContextStore
    TrlcLanguageServer *-- ParseEngine
    TrlcLanguageServer *-- BazelManagerCache
    TrlcLanguageServer *-- ReferenceResolver
    ContextStore o-- ParseContext : contexts
    ParseContext *-- ParseResult
    ParseEngine ..> ContextStore : snapshot_contexts
    ParseEngine ..> ScopeStrategy : discover
    ScopeStrategy <|.. WorkspaceScopeStrategy
    ScopeStrategy <|.. DirectoryScopeStrategy
    ScopeStrategy <|.. RepoScopeStrategy
    ScopeStrategy <|.. BazelScopeStrategy
    BazelScopeStrategy ..> BazelManagerCache
    TrlcLanguageServer ..> ServerConfig : config
```

---

## Context Store

Each parse **scope** gets its own isolated `ParseContext`, holding a dedicated
`Vscode_Source_Manager` (and therefore its own symbol table). `ContextStore`
(`context_store.py`) owns every active scope's `ParseContext`, the per-folder
configuration overrides, and the `uri -> scope_id` map recording which scope
each open document belongs to.

### Why scopes exist

TRLC has no concept of "everything else in the repo I haven't loaded" — a
symbol clash is detected only within the set of files a single
`Vscode_Source_Manager` parses together. Two files with the same definition
name in different directories (`dir1/example.rsl`, `dir2/example.rsl`), parsed
into one shared symbol table, produce a false "duplicate definition"
diagnostic even though neither was meant to interact. Scope isolation keeps
unrelated parts of a workspace from colliding by coincidence of naming.

A scope also bounds each parse's input set: `parseMode` decides which files
enter a given scope's from-scratch parse (DIRECTORY parses a handful, REPO the
whole tree). A context makes each parse *smaller*, not *incremental*.

### Scope boundary by parse mode

| Mode | Scope | Boundary | Rationale |
|------|-------|----------|-----------|
| **WORKSPACE** | Per folder | All open files + transitive `.rsl` includes in one folder | Interactive editing; cross-file imports expected |
| **DIRECTORY** | Per directory | Single directory only; no recursion | Monorepo support; isolates same-named files in different dirs |
| **REPO** | Per folder | Full recursive walk of folder | Global rename/references; requires flat namespace |
| **BAZEL** | Per target | One eligible same-package owner's transitive source files; quiet fallback to DIRECTORY only when the folder isn't a Bazel workspace at all (see [Bazel](#bazel)) | Monorepo with fine-grained targets |

Scope boundaries are hard: a symbol not found in a file's own scope is an
error, not a lookup into some merged table.

```python
@dataclass(frozen=True)
class ParseResult:
    vsm: Vscode_Source_Manager     # isolated symbol table
    diagnostics: Dict[str, Any]    # uri -> list[Diagnostic], this scope's last parse
    fallback_reason: Optional[str] = None  # BAZEL-only: this cycle fell back to
                                            # a different discovery strategy

@dataclass
class ParseContext:
    scope_id: str                  # unique per scope ("file:///folder" or "file:///folder::/dir")
    result: ParseResult            # published as ONE atomic reference swap, never mutated in place
    open_files: Dict[str, str]     # uri -> content, editor-open files in this scope
    parse_mode: ParseMode

    def snapshot(self) -> ParseResult:
        return self.result         # the ONLY way to read vsm/diagnostics/fallback_reason
```

`vsm` and `diagnostics` belong together — the symbol table and error list from
the *same* parse run, published as one frozen object so a reader never
observes a torn (mismatched) pair. See [Concurrency](#concurrency) for the
mechanism and the one handler rule.

Lifecycle:
- **Created** by the parse worker when an open file has no context for its scope.
- **Updated** on `did_change` (content) and by each parse cycle (`result` swap).
- **Destroyed** when the last open file closes or is rebound to another scope.

`contexts`, `open_files`, and the `uri -> scope_id` map are owned by
`ContextStore`, never mutated on `ParseContext` directly:

```mermaid
sequenceDiagram
    participant Editor as VSCode Editor
    participant Main as Event loop (LSP handler)
    participant Worker as ParseEngine worker
    participant Store as ContextStore
    participant Ctx as ParseContext (instance)

    Editor->>Main: did_open(uri)
    Main->>Worker: queue_event("open", uri, content)
    Worker->>Worker: uri_to_scope_id(uri)<br/>apply Scope filter and ScopeStrategy
    Worker->>Store: add_file(scope_id, uri, content, context_factory)
    alt scope_id not yet known (1st file in this scope)
        Store->>Ctx: context_factory()
        Note over Ctx: NEW ParseContext, result=ParseResult(empty vsm, {}).<br/>Once per scope, on its first file open.
    else scope_id already has a context (2nd+ file, same scope)
        Note over Ctx: Reused as-is — e.g. a 2nd file in the same<br/>folder (WORKSPACE) or directory (DIRECTORY).
    end
    Store->>Ctx: open_files[uri] = content
    Store->>Store: uri_scope_map[uri] = scope_id
    Store-->>Worker: context now tracked

    Editor->>Main: did_close(uri)
    Main->>Worker: queue_event("delete", uri)
    Worker->>Store: remove_file(uri)
    Store->>Ctx: open_files.pop(uri)
    alt scope now empty
        Store->>Ctx: delete ParseContext
    end
```

### Scope ID format

`scope_id` is both a dict key in `ContextStore`'s `contexts` map and a string
that survives a round trip: built when an open file is bound
(`TrlcLanguageServer.uri_to_scope_id`), decoded later by the parse engine to
recover which folder/directory/target to scan. One shared format on both ends
keeps the two directions from drifting:

- **WORKSPACE/REPO**: `folder_uri` (e.g. `file:///home/user/project`)
- **DIRECTORY**: `folder_uri::directory_path` (e.g. `file:///project::/project/src/utils`)
- **BAZEL**: `folder_uri::target_label` (e.g. `file:///project::/pkg:trlc_spec`);
  directory-shaped ID when no target owns the file. That ID only implies
  directory-mode parsing when there is no Bazel workspace at all. A failed
  discovery query can leave the file without a scope ID — see [Bazel](#bazel).

Built and parsed exclusively via `token_utils.encode_scope_id()` /
`decode_scope_id()` — no caller hand-rolls the `"::"` split.

### Implications

- A symbol not found in a file's own scope is a real error — no cross-scope
  fallback, by design.
- Renaming across a scope boundary only rewrites the scope under the cursor;
  REPO mode is required for a workspace-wide rename (see
  [Known Limitations](#known-limitations)).
- Read `result.vsm` and `result.diagnostics` via one `context.snapshot()`
  bound once per method — see [Concurrency](#concurrency).

---

## Concurrency

### Process & thread ownership

| What | Spawned by | When | Owns teardown |
|---|---|---|---|
| Server process (`python -m server`) | Client (VS Code `extension.ts` `startLangServer`, or JetBrains `lsp4ij`) | Extension activation / first matching file opened | Client — `shutdown` request + `exit` (`LanguageClient.stop()` in `deactivate()`) |
| asyncio event loop | pygls, inside the server process | Server start (`trlc_server.start_io()`) | Ends when the process exits |
| Handler-pool threads | pygls, inside the server process | Lazily, per concurrent sync handler | pygls (process exit) |
| `ParseEngine` worker (`"TRLC Parser Thread"`, daemon) | `TrlcLanguageServer.__init__` — one per process | Server start | Server — `stop_engine()` on `shutdown` joins it (`engine.stop(join=True, timeout=5.0)`) |
| `bazel query` subprocess | Parse worker | Lazily, on an uncached file or owner query | Synchronous `subprocess.run(...)` with timeout; identical queries are single-flighted (see [Bazel](#bazel)) |

The client owns exactly one OS process (the server); the server owns exactly
one extra long-lived thread (the parse worker) plus pygls's transient
handler-pool threads; the only other process is a short-lived `bazel query`,
read synchronously by its caller and never tracked as separate state.

Because owner and closure queries run on the parse worker, an uncached query
delays the next parse cycle for every open scope, not only the scope being
resolved. A warm per-file query is about a second; a cold dedicated Bazel
server can take up to `bazel.queryTimeoutSeconds`. LSP request handlers never
wait on Bazel: they read the last published discovery and parse results.

```mermaid
sequenceDiagram
    participant User
    participant Client as Client (VS Code / JetBrains+lsp4ij)
    participant Proc as Server process (python -m server)
    participant EL as Event loop (main thread)
    participant PW as ParseEngine worker thread
    participant Bazel as bazel query (subprocess)

    User->>Client: open .trlc/.rsl file
    Client->>Client: resolveInterpreter() + ensureDependencies()
    Client->>Proc: spawn subprocess, stdio pipes<br/>command + args + cwd + env
    Note over Proc: exactly one process per workspace —<br/>client holds the handle, owns its lifetime
    Proc->>EL: pygls starts asyncio loop
    EL->>PW: TrlcLanguageServer.__init__ spawns<br/>daemon thread TRLC Parser Thread
    Note over PW: one worker thread, lives for<br/>the process's whole lifetime

    Client->>Proc: initialize / initialized
    Client->>Proc: textDocument/didOpen
    Proc->>EL: did_open handler (async)
    EL->>PW: queue_event("open", uri, content)
    PW->>PW: debounce and resolve open-file scopes
    opt BAZEL mode, discovery not cached yet
        PW->>Bazel: run bazel query --output=xml
        Bazel-->>PW: XML stdout / exit status and stderr
    end
    PW->>PW: parse and publish (see edit→parse→publish diagram below)
    PW-->>Client: publishDiagnostics

    User->>Client: close editor / disable extension
    Client->>Proc: shutdown request
    Proc->>PW: stop_engine() → engine.stop(join=True, timeout=5.0)
    Note over PW: joined, not killed —<br/>never mid-cycle
    Client->>Proc: exit notification / client.stop()
    Note over Proc: process exits — stdin closing without<br/>a clean exit (e.g. host crash) also ends<br/>pygls's stdio read loop
```

### Participants and rules

Three participants touch shared server state:

- **Event loop** — async LSP handlers (`did_open`,
  `on_workspace_folders_change`, config changes — `handlers/lifecycle.py`).
- **Handler pool** — pygls runs *sync* feature handlers (`completion`,
  `hover`, `navigation`, `rename`, `status`, `did_change`, `did_close`) on a
  thread pool. The request side is a *pool of threads*, not one.
- **Parse worker** — the single `ParseEngine` thread
  (`_run` → `_drain_and_validate` → `validate` → `_validate_scope`) that
  debounces edits, resolves open-file scopes, and runs the actual TRLC parse.

Two ownership rules cover all shared state:

1. **Worker-private state has no lock.** `_dirty_uris`, `_scope_signatures`,
   and each cycle's `Vscode_Source_Manager`/message handler are touched only
   by the parse worker — the absence of a lock *is* the documentation that
   nothing else may touch them. The only synchronized hand-off into the worker
   is its event queue (the mailbox).
2. **Everything else is either an immutable snapshot or one of a handful of
   single-purpose locks** — never a lock shared across unrelated data.

`ParseEngine.validate()` (and `_dirty_uris`/`_scope_signatures`) is
single-writer: it must run only on the worker thread. `LanguageServer`
deliberately has no `validate()` wrapper — a delegate reachable from the
handler pool would let a request thread race `_drain_and_validate`. To trigger
a parse from outside the worker, `queue_event(...)` and let the worker pick
it up.

**`ContextStore`** uses an `RLock` so operations can compose locked helpers,
such as reading the applicable config while creating a `ParseContext`.
Scope resolution and parsing happen outside the store lock:

```python
contexts = ls.store.snapshot_contexts()   # locked copy
for scope_id, context in contexts.items():
    ...                                    # parse — no lock held
```

`snapshot_contexts()` copies only the mapping (`dict(self._contexts)`), not
the `ParseContext` objects — those stay the same live objects. That is safe
because each `ParseContext`'s mutable parts are protected differently:
`open_files` is only touched through `ContextStore`'s locked methods
(including the status-bar count read, `ContextStore.open_file_count`), and
`result` is only ever *replaced*, never edited in place.

**`ParseResult`** (`parse_context.py`) is how a scope's parse output crosses
threads, with no lock. The worker builds a complete new result off to the side
and does exactly one atomic reference swap:

```python
context.result = ParseResult(vsm=vsm, diagnostics=new_diagnostic_state)
```

A reader that captures `context.result` into a local **exactly once** always
sees one fully-consistent object — the swap can never be observed mid-flight
because nothing is half-written in place. `ParseContext` has no
`vsm`/`diagnostics`/`fallback_reason` shortcut properties, deliberately: a
property re-reading `self.result` on each access would invite a torn read.
`context.snapshot()` binds `self.result` once and returns the whole
`ParseResult`, so every field read off it comes from the same published
result.

### Edit → parse → publish (the actor cycle)

```mermaid
sequenceDiagram
    participant Req as Event loop / handler pool
    participant Engine as ParseEngine (worker thread)
    participant Store as ContextStore
    participant Ctx as ParseContext
    participant VSM as Vscode_Source_Manager
    participant TRLC as TRLC library
    participant Editor as VSCode Editor

    Req->>Engine: queue_event(kind, uri, content)
    Note over Engine: sets trigger flag — worker wakes,<br/>debounces 300ms, restarts the wait<br/>if triggered again meanwhile

    Engine->>Engine: drain events, update buffers, track dirty URIs
    opt graph, settings, workspace folder change, owner choice, or Parse All
        Engine->>Engine: invalidate graph caches if needed, then rebind open URIs
    end
    Engine->>Store: bind new or affected open files to current scopes
    Engine->>Store: snapshot_contexts()
    Store-->>Engine: locked copy {scope_id: ParseContext}

    loop for each active scope
        Engine->>VSM: new Vscode_Source_Manager()
        Note over VSM: NEW instance every cycle —<br/>no symbol carryover between parses
        Engine->>Engine: strategy.discover(vsm, scope_root, config, ls)
        Engine->>VSM: compute_input_signature()
        Note over Engine: signature includes Verify,<br/>content hash for open buffers, and (mtime, size) for disk
        alt signature unchanged AND no dirty uri in this scope
            Note over Engine: skip process() entirely —<br/>prior ParseResult stays published
        else signature changed, or scope was touched
            Engine->>VSM: process()
            VSM->>TRLC: lex → parse → build symbol table → (verify)
            TRLC-->>VSM: stab + diagnostics
            Engine->>Ctx: result = ParseResult(vsm, diagnostics)
            Note over Ctx: ONE atomic swap — old ParseResult<br/>discarded, never edited in place
            Engine->>Engine: store scope's new signature<br/>(only after a successful process()+swap)
            Engine->>Editor: publishDiagnostics(uri, diagnostics)<br/>per new/changed/dirty uri
        end
    end
    Engine->>Req: window_log_message("Diagnostics published")
```

### Worker shutdown and lock ordering

`ParseEngine.stop(join=True, timeout=5.0)` signals the worker to exit, then
joins it (logging a warning if it doesn't exit within the timeout rather than
hanging). The `shutdown` handler (`handlers/lifecycle.py`) calls
`ls.stop_engine()` → `engine.stop()` before process exit, so the worker is
never killed mid-cycle (no half-published result or truncated publish). The
LSP `shutdown` request therefore completes only once any in-flight parse cycle
has finished (or 5s elapses).

The worker releases `ParseEngine._queue_lock` before scope resolution and
validation, so a slow Bazel query does not block handlers from queuing events.

### Implications

- **Handler rule:** capture `context.snapshot()` into a local exactly once per
  method, then read `.vsm`/`.diagnostics`/`.fallback_reason` off that local.
  Calling `snapshot()` twice in one method risks observing two parse
  generations.
- **Engine rule:** new per-cycle `ParseEngine` bookkeeping needs a lock only
  if something outside the worker touches it. Worker-private → leave unlocked;
  that absence is the invariant.
- A scope's parse can be skipped entirely (its previous `ParseResult` stays
  published) when nothing in it changed — see
  [Parse Flow](#parse-flow-file-discovery-to-diagnostics).

---

## Bazel

`BazelManagerCache` (`bazel.py`, `ls.bazel_cache`) holds a `BazelTargetManager`
per resolved root and effective executable, rule classes, shared-server flag,
and query timeout, including both owner filters. Scope binding resolves the root through
`resolve_bazel_manager()`, preferring the root enclosing the VS Code folder
over any nested root below that folder.

`same_pkg_direct_rdeps` discovers the opened file's direct rules by source
label, without a workspace-wide query. `bazel_owners.py` excludes generic and
configured rule classes and qualifies owners using the source files from
`deps()` XML. The closure must contain an `.rsl`; Bazel's source locations
include external repositories. `generated-file` entries are never source
inputs. Eligible owners are ordered by closure size, then label.

### Cache mechanics

Managers cache direct owner queries per file label and closures per target
label. Concurrent callers for the same key share a query. A BUILD change
invalidates its package's owner entries and closures whose dependency graph
includes that package. Creating or deleting a `.trlc`/`.rsl` file invalidates
its package the same way, because a `glob()` owner's inputs change without a
BUILD edit. Module and Starlark changes invalidate discovery
fully, as do settings changes, workspace folder changes and **TRLC: Parse All**.
Invalidated in-flight results are discarded. Open files are rebound before
validation, and diagnostics for inputs that leave scope are reconciled.

Only subprocess timeouts and Bazel environment failures (exit 32) are retried.
Discovery and per-label `deps()` failures have independent backoff; a later
parse cycle can retry after 1, 2, 4, … seconds, capped at 60. Other failures
remain cached until discovery is refreshed.

Query failures during manager construction are reported for the cache key.
Discovery warnings are tracked separately. Repeating the same reason
doesn't show another popup until it changes, the problem clears, or
**TRLC: Parse All** resets notification state.

### Resolution outcomes

| Outcome | Parse behavior |
|---|---|
| No Bazel root | Quiet directory-mode fallback. |
| Discovery failed | Report the error and leave the file unbound. A later cycle may bind it once discovery succeeds. |
| No direct owner, or only excluded owners | Explain the distinction and leave the file unbound; no directory-mode fallback. |
| Exit status 3 with usable XML | Report the stderr excerpt and parse usable target inputs; do not treat empty partial discovery as proof that no targets exist. |
| Selected target definitively disappeared | Explain the missing label; discard the saved choice and notify once when falling back. Incomplete queries alone do not remove a preference. |
| Unusable dependency query | Report the reason and skip the target for this cycle. |

The client stores source choices per workspace folder and owner overrides per
file in VS Code `workspaceState`. Configuration middleware injects the
effective `parseMode` into `workspace/configuration`; the server protocol
remains unchanged. The client detects Bazel marker files without invoking
Bazel, and asks for consent before resolving `auto` to Bazel. A local picker
choice takes precedence over an explicitly configured mode, which takes
precedence over automatic detection. Source changes send
`workspace/didChangeConfiguration`, causing open files to rebind; owner
selection/reset requests queue worker events without clearing graph caches.
Explain reads the worker's last discovery without running Bazel; the status
bar reads the owner rank and source origin from the published parse result
rather than from pending choices.

---

## Scope Strategies

Each `ParseMode` has a `ScopeStrategy` implementation
(`scope_strategies.py`) with three operations:

```python
class ScopeStrategy(Protocol):
    def discover(self, vsm, folder_path, config, ls, scope_id="") -> Optional[str]:
        """Register files with vsm per the discovery strategy.
        Returns a human-readable reason if this cycle fell back to a different
        strategy than configured (BAZEL only), else None — published onto
        ParseResult.fallback_reason."""

    def scope_id(self, uri, folder_uri, config, resolve_bazel_target) -> Optional[str]:
        """Return the scope_id uri belongs to under this mode."""

    def scope_root(self, scope_id, sample_uri) -> str:
        """Return the directory/folder/target discovery should run from.
        Every mode but BAZEL derives this from scope_id's own segment; BAZEL's
        segment is a target label, not a path, so it uses sample_uri's dir."""
```

`TrlcLanguageServer.uri_to_scope_id()` resolves the owning workspace folder and
applies the `Trlc Server: Scope` filter (via `select_scope()`), then delegates
the mode-specific scope math to the strategy's `scope_id()`. The parse
engine's `_build_vsm()` computes `scope_root()`, then delegates file discovery
to the same strategy's `discover()`. A new `ParseMode` is one new strategy
class plus one entry in the `_STRATEGIES` registry — no scope-id branching
scattered elsewhere.

- **WorkspaceScopeStrategy** registers the scope's open files (filtered to
  files under this folder, since `ls.fh` is one global open-files map shared
  across every folder's scope) plus marks the folder as an include search
  path. `.rsl` files under that path become *eligible* for transitive
  inclusion; `vsm.process()`'s `build_graph()` then determines, from the open
  files' `import` statements, which eligible files are actually reachable —
  only those get fully parsed.
- **DirectoryScopeStrategy** registers only files in one directory
  (non-recursive), via `os.listdir()`. Each file's content is editor buffer
  first, disk otherwise (`_read_file()`), so an open-but-unsaved file is parsed
  with its unsaved content.
- **RepoScopeStrategy** registers all `.rsl`/`.trlc` files via
  `vsm.register_workspace(folder_path)` (recursive walk, excludes `bazel-*`),
  which checks the open-files map per file before falling back to disk.
- **BazelScopeStrategy** — see [Bazel](#bazel).

---

## ServerConfig

Immutable configuration (`server_config.py`), constructed from VSCode settings
(`trlcServer.*`), per-folder overrides (`extension.selectScopeFolder`), and the
legacy `parsing: "partial"/"full"` mapping:

```python
@dataclass(frozen=True)
class ServerConfig:
    parse_mode: ParseMode = ParseMode.AUTO
    verify_mode: bool = True
    exclude_patterns: Tuple[str, ...] = ()
    invalid_patterns: Tuple[str, ...] = ()   # excludePatterns entries that failed re.compile
    scope: str = ""
    bazel_executable: str = "bazel"
    bazel_rule_classes: Tuple[str, ...] | None = None
    bazel_ignored_owner_classes: Tuple[str, ...] = ()
    invalid_rule_classes: Tuple[str, ...] = ()   # ruleClasses entries that aren't valid Starlark identifiers
    bazel_use_shared_server: bool = False
```

Frozen and tuple-typed so an in-flight config reference is safe to hand to the
parse worker mid-cycle without a defensive copy — nothing can mutate it out
from under a reader. `from_dict()` validates each `excludePatterns` entry with
`re.compile`; entries that fail are dropped from `exclude_patterns` and
collected into `invalid_patterns`, which `handlers/lifecycle.py` surfaces as
one warning naming the bad patterns. `bazel.ruleClasses` entries get the same
treatment: invalid identifiers are dropped into `invalid_rule_classes` and
warned the same way. The remaining list is a deprecated strict owner filter;
`None` means no allowlist.

## ServerProtocol

`server_protocol.py` defines the structural type every handler function and
`ParseEngine` accept as `ls`, instead of the concrete `TrlcLanguageServer`:
`store: ContextStore`, `workspace: WorkspaceProtocol` (the `folders` dict +
`get_text_document()` subset handlers use), plus the methods handlers call.
`TrlcLanguageServer` satisfies it structurally; unit tests substitute a
lightweight `FakeLanguageServer` dataclass — no live pygls server required.

## Cursor-to-token lookup

Hover, navigation, triggered completion, and rename binary-search the
source-ordered lexer tokens by start position. They inspect only nearby
candidates, without constructing LSP locations to search the stream.
Greedy lookup still falls back only to a token ending on the cursor line.
Completion reuses the matched index to access the preceding token.

The lookup compares columns in the negotiated LSP position encoding
(UTF-16 by default). Hover, navigation, references, and rename use the
same encoding for returned ranges. The lookup does not change parse
snapshot selection or lex-only fallback.

## ReferenceResolver

`ReferenceResolver` (`reference_resolver.py`, `ls.refs`) answers
find-references and rename queries by scanning every `IDENTIFIER` token in the
scope's `Vscode_Source_Manager` once and caching the entity-to-locations index
in a `weakref.WeakKeyDictionary` keyed by the vsm instance. Since the parse
engine replaces (never mutates) the vsm on every real reparse, a new parse
generation's vsm starts with no cached index, and an old vsm's cache entry is
freed once nothing but the cache references it — the resolver never
accumulates indexes for every parse generation a session has seen.

Document highlights reuse that index with only the current parsed file
eligible. `resolve_document()` captures one parse snapshot, rejects it if
the file's lexer content differs from the current editor buffer, and
requires an exact identifier match rather than greedy fallback. It does
not use lex-only tokens or display a parse-wait notification.

## folder_for_uri

`token_utils.folder_for_uri()` resolves which workspace folder a document URI
belongs to by decoding both the document and each candidate folder URI to real
filesystem paths (percent-decoding, Windows drive-letter normalization via
`pygls.uris.to_fs_path`), then matching only when the document path equals a
folder's path or is nested under it (a path-separator boundary) — never a bare
string prefix, which would treat `/home/foo-bar` as contained within
`/home/foo`.

---

## Language Server Architecture

`TrlcLanguageServer` subclasses `pygls.lsp.server.LanguageServer` and holds:

| Attribute | Type | Purpose |
|-----------|------|---------|
| `store` | `ContextStore` | Thread-safe: active parse scopes, per-folder config overrides, uri→scope_id map |
| `config` | `ServerConfig` (property) | `store.default_config` — a property for call-site compatibility |
| `fh` | `File_Handler` | In-memory URI → content map |
| `refs` | `ReferenceResolver` | Cross-file find-references, shared by navigation and rename |
| `bazel_cache` | `BazelManagerCache` | `BazelTargetManager` cache keyed by root and effective settings — see [Bazel](#bazel) |
| `engine` | `ParseEngine` | Background worker thread |

`uri_to_scope_id()` (parse-mode-dependent scope math) stays on
`TrlcLanguageServer` rather than `ContextStore`, since it needs
`self.workspace.folders` and isn't itself shared mutable state —
`ContextStore` is pure data storage. It resolves the owning workspace folder
via `folder_for_uri()`, then delegates the mode-specific scope math to that
mode's `ScopeStrategy.scope_id()`. A uri outside every workspace folder
resolves to `None` — no context, no parsing.

---

## Parse Flow: File Discovery to Diagnostics

One parse cycle:

```
0. Strategy.scope_root(scope_id, sample_uri)
   └─ where directory/folder/target discovery runs from — decoded from
      scope_id's own segment for every mode but BAZEL, which uses sample_uri's
      directory (its segment is a target label, not a path)

1. Strategy.discover(vsm, scope_root, config, ls, scope_id)
   ├─ register_file(uri, content)     ← open editor buffer preferred over disk
   │                                    in every mode (_read_file() for
   │                                    DIRECTORY/BAZEL, ls.fh directly for
   │                                    WORKSPACE, register_workspace() for REPO)
   ├─ register_include(folder_path)   ← mark folder as search path
   ├─ register_workspace(folder_path) ← recursive walk (REPO only)
   └─ returns fallback_reason         ← non-None only when BAZEL fell back to a
                                         different strategy this cycle; raising
                                         BazelUnavailable instead skips this
                                         scope's cycle entirely (step 4 never runs)

1b. vsm.compute_input_signature()
   └─ if inputs and Verify are unchanged since the last successful parse,
      AND no dirty uri belongs to this scope → skip step 2; the previous
      ParseResult stays published and nothing is republished this cycle

2. vsm.process()  ← Vscode_Source_Manager (subclass of trlc.trlc.Source_Manager)
   ├─ TRLC lexer: tokenize registered files (content from File_Handler, not disk)
   ├─ TRLC parser: build AST (resolves imports across registered files)
   ├─ TRLC symbol table builder: vsm.stab = SymbolTable with all definitions
   └─ TRLC type checker (if verify_mode): CVC5 formal verification of constraints

3. message_handler.py (Vscode_Message_Handler)
   └─ Convert TRLC errors → LSP Diagnostics (line, character, severity, message)

4. parse_engine._validate_scope()
   ├─ context.result = ParseResult(vsm, diagnostics)  ← ONE atomic swap
   ├─ Publish diagnostics that changed or belong to just-edited URIs
   └─ After all scopes are validated, reconcile removed URIs: keep diagnostics
      from a remaining scope, or clear them when no scope still parses the file
```

### Key design points

**Fresh symbol table per cycle — but not always a fresh parse:** each
`_validate_scope()` creates a new `Vscode_Source_Manager` and always re-runs
discovery — no symbol carryover, ever. `validate()` loops over every open scope
each cycle, not just the edited file's; what is skipped per scope is the actual
`process()` (lex/parse/symbol-table/CVC5) when both the inputs and Verify
match the last successful parse and nothing in the scope was edited (see the
[actor-cycle figure](#edit--parse--publish-the-actor-cycle)). A keystroke in
folder A triggers a cheap discovery pass over B/C/D but not a full re-parse —
"parse cheaply, skip expensively", not true incremental parsing (see
[Future Enhancements](#future-enhancements)).

**File content from editor, not disk:** every strategy prefers the in-memory
`File_Handler` (open buffers) over disk for any open file — unsaved edits are
reflected immediately in all four modes. A file open but never saved (no file
on disk) is only visible in WORKSPACE mode, since DIRECTORY/BAZEL/REPO
discovery walks/queries what already exists on disk.

**Scope-local discovery:** each strategy receives exactly one scope root
(directory/folder/target), not the whole workspace, so
`DirectoryScopeStrategy`'s `os.listdir()` avoids cross-directory pollution.

**Per-scope diagnostics:** each scope has independent diagnostic state. Same
filename in different directories = separate diagnostic streams.

### Syntax highlighting (client-side, no server)

Not used for parsing:
- `trlc-grammar.json` — TextMate grammar (regex-based)
- `trlc-language-configuration.json` — brackets, comments, auto-close

Registered in `package.json` (`contributes.grammars`, `contributes.languages`)
for instant syntax highlighting. The TRLC library does **semantic** parsing on
the server, independent of the grammar.

`package.json` also maps the server's `prose` modifier to the theme's
embedded-text scope (`contributes.semanticTokenScopes`). The client's
`coloring.ts` implements the Classic style by clearing that modifier in a
`provideDocumentSemanticTokens` middleware, so the server output is the same
in both styles.

---

## LSP Features

| Feature | Handler | Notes |
|---------|---------|-------|
| `textDocument/didOpen` | `lifecycle.py` | Resolves scope_id (off the event loop via `asyncio.to_thread`); creates context; queues parse |
| `textDocument/didChange` | `lifecycle.py` | Queues per-scope reparse |
| `textDocument/didClose` | `lifecycle.py` | Removes file; destroys context if empty |
| `workspace/didChangeConfiguration` | `lifecycle.py` | Reloads settings; triggers full reparse |
| `workspace/didChangeWorkspaceFolders` | `lifecycle.py` | Invalidates all contexts; queues reparse |
| `shutdown` | `lifecycle.py` | Stops the parse worker (joined, not killed) — see [Concurrency](#concurrency) |
| `textDocument/completion` | `completion.py` | Uses scope-local symbols; assignment completion combines live tokens with TRLC value parsing to identify field positions in incomplete records |
| `textDocument/hover` | `hover.py` | Fetches symbol from context; returns `description` |
| `textDocument/typeDefinition` | `navigation.py` | Jumps to entity declaration |
| `textDocument/references` | `navigation.py` | Scope-local reference lookup, via `ReferenceResolver` |
| `textDocument/documentHighlight` | `navigation.py` | Exact same-file symbol occurrences from an up-to-date snapshot, via `ReferenceResolver` |
| `textDocument/rename` | `rename.py` | Scope-local rename (REPO mode for global), via `ReferenceResolver` |
| `textDocument/semanticTokens/full` | `semantic_tokens.py` | Reuses the cached token stream; for lex-only tokens, `syntax_tokens.py` classifies identifiers whose role is unambiguous from the surrounding tokens. `semantic_modifiers.py` adds modifiers from AST links and, for `prose`, from the field each string is assigned to. Multi-line strings are split into one token per line, positioned in the negotiated encoding |
| `workspace/semanticTokens/refresh` | `parse_engine.py` | Server-to-client request after a cycle publishes a new parse; sent only when the client advertises `refreshSupport` |
| `textDocument/documentSymbol` | `document_symbols.py` | Builds a document-local outline from current cached or lex-only tokens |
| `workspace/symbol` | `workspace_symbols.py` | Searches published record tables across active scopes without parsing; stops after 100 distinct matches, but selective queries can scan every record |
| `textDocument/foldingRange` | `folding.py` | Matches delimiters and multiline strings using cached or lex-only tokens |
| `textDocument/formatting` | `formatting.py` | Formats the live `.trlc` buffer without consulting the parse scope; rejects edits that change the lexer token stream |
| `textDocument/codeAction` | `code_actions.py` | Quick fixes for TRLC diagnostics |
| `trlc/scopeStatus` | `status.py` | Custom request: scope up-to-date status for the status bar |
| `trlc/scopeFiles` | `status.py` | Custom request: files in the active file's scope |
| `trlc/scopeDetails` | `status.py` | Custom request: status and files from the same published parse |
| `extension.parseAll` command | `lifecycle.py` | Forces full reparse of all contexts |

Key handler pattern:
```python
context = ls.get_context_for_uri(uri)
if not context:
    return None  # or [] — not in any active scope
symbols = context.snapshot().vsm.stab  # scope-local symbol table
```

---

## Known Limitations

1. **Cross-scope imports are errors** — no import resolution across scope
   boundaries. By design; matches `parseMode` documentation.
2. **Rename is scope-local** — in DIRECTORY/BAZEL mode, renaming a symbol only
   affects files in that scope. REPO mode is required for a global rename.
3. **No workspace-folder restriction setting** — every open workspace folder
   is always parsed. Use `directory`, `repo`, or `bazel` parse mode to control
   the boundary within each folder (see [Scope Strategies](#scope-strategies)).

## Future Enhancements

- Hardening: BUILD-file invalidation triggers a reparse.
- Performance: true incremental parsing. The per-scope content-signature skip
  covers the common case cheaply but can only skip a scope's parse wholesale
  when nothing in it changed — it can't parse *part* of a changed scope. A real
  per-file incremental parse needs upstream changes to TRLC itself.

### TRLC incremental-parse track (co-developed, `trlc` is in-workspace)

`trlc` is a sibling working-dir repo (`bmw-software-engineering/trlc`), so this
is a concrete co-development track — edit the library, bump the local
dependency. Gated behind real need (today's signature-skip may be enough).
Each sub-track is independently shippable with its own tests and
`lobster-trace`/LRM annotation updates.

**Why "cache the AST and merge it in" doesn't work:** TRLC's
`Source_Manager.create_parser` binds every file's `Parser` to one global
`self.stab` at construction, and `trlc.ast.Symbol_Table.register()` is
append-only (no remove/evict). An AST built against an old symbol table can't
be spliced into a fresh one. The only viable path is a long-lived symbol table
reused across cycles, plus a way to withdraw a changed file's symbols before
re-parsing it.

Three sub-tracks, most independent first:

- **Per-object check/verify memo.** For `verify=true`, CVC5 verification
  (`Source_Manager.perform_checks` → each `Record_Object.perform_checks`)
  usually dominates parse time, and an AST cache wouldn't touch it. Cache
  `{object_id: (dep_hash, ok)}` on the `Source_Manager`; `dep_hash` covers the
  object's own resolved field values plus every object/type its checks
  reference (discoverable via `resolve_references`). Skip re-verifying an
  object whose `dep_hash` is unchanged. Purely additive — safe to ship alone
  and first.
- **Symbol table eviction (prerequisite for the next item).** Every `Entity`
  already carries `location.file_name`. Add
  `Symbol_Table.withdraw_file(file_name)` dropping every entry whose entity
  originated there (recursing into each `Package`'s symbol table, cleaning
  `imported` lists, pruning empty packages). The real risk is
  dependency-aware eviction: withdrawing file X can dangle references in file Y
  that imported it, so eviction must drop X **and** re-parse every file that
  transitively depends on it — reusing `Source_Manager.dep_graph` (already
  built by `build_graph()`) for that closure. This closure logic is the bulk
  of the work and the main correctness hazard; every current symbol-table
  caller assumes monotonic addition, so this is invasive.
- **Per-file lex+parse memo (depends on eviction).** Keep each file's `Parser`
  alive across `process()` calls, keyed by a content hash; skip
  re-lexing/re-parsing unchanged files, reusing their registered symbols in the
  persisted table. Changed files get evicted + reparsed with their dependents.
  Worthless without eviction — reusing a stab without removing stale symbols
  produces duplicate-definition errors.

**On the extension side**, once this lands upstream: replace the "fresh
`Vscode_Source_Manager` per cycle" rule with one long-lived VSM per scope, fed
edits and evictions instead of rebuilt from scratch. This needs a coordinated
`trlc>=X` bump across `pyproject.toml`, `src/server/BUILD.bazel`'s `py_wheel`
`requires`, and `requirements_dev.txt` (hand-synced today — see
RELEASE_AND_DEPLOYMENT.md).

---

## References

- [Language Server Protocol (LSP)](https://microsoft.github.io/language-server-protocol/)
- [Pygls Documentation](https://pygls.readthedocs.io/)
- [TRLC Language](https://github.com/bmw-software-engineering/trlc)
- [VSCode Extension API](https://code.visualstudio.com/api/references/vscode-api)
