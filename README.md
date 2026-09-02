# Gladius Auto-End-Turn Helper — Investigation Log

## Goal

Warhammer 40,000: Gladius - Relics of War has an "End Turn" button whose
control (`Controls/NextTask`) is actually polymorphic — the same button/key
means "select next idle unit," "select next idle city," "skip unit,"
"execute queued orders," etc., and only means "End Turn" once nothing else
is pending. We want a small external helper that watches for the moment
the button *actually* means "End Turn" and automatically presses that key
— without ever force-ending a turn while units/cities still have pending
orders. 
<!-- JP NOTE - Not entirely true. There are situations in which the end 
turn button will appear and units might still have actions available. 
This is a matter of gameplay and can be ignored. 
-->

## Ground rules established early on and still in force

- No patching `Gladius.exe` or any shipped game file.
- No DLL injection, no code injection of any kind.
- No writing to the target process's memory. (One exception occurred:
  a software breakpoint was tried once in Phase 3 as a direct comparison
  test against the hardware-breakpoint crash — see Phase 3 for the
  result. This rule is otherwise in force and holds for Phase 4 onward.)
- No screenshot/OCR-based detection — explicitly out of scope by request.
- Read-only observation of the running game, eventually followed by a
  normal synthesized keypress (`SendInput`) once we can reliably detect
  the "End Turn" state. We have not yet reached the keypress step.

## Phase 1 — Pure-XML mod: ruled out

Investigated the `Data/` folder (WorldHUD.xml, EndTurnButton.xml,
ForceEndTurnButton.xml, GUI.xml localization tables, etc.).

**Finding:** `Controls/NextTask` is a single generic "advance" input action
reused across many different contexts (`OrderUnits`, `SkipUnit`,
`OrderCity`, `SkipCity`, `ExecuteQueuedOrders`, `ChooseResearch`,
`ClearNotifications`, `ExitCity`, `EndTurn`). The `Data/` asset tree is
purely declarative — no scripting layer, no conditional bindings, no
event/callback system anywhere in the XML schema. All the logic that
decides what `NextTask` currently means lives compiled into `Gladius.exe`.

**Conclusion:** a pure-XML mod cannot do this. (Full details of this pass
were reported in conversation but not saved as separate files here.)

## Phase 2 — Static binary / PDB investigation

`Binaries\Windows-x86_64\Gladius.pdb` sits next to `Gladius.exe` and is
NOT stripped of *everything* — it still has function names, RTTI, and
vtables. We used `llvm-pdbutil-15` (LLVM's PDB dumper, runs on Linux too;
extracted from the Ubuntu `llvm-15` package with `apt-get download` +
`dpkg-deb -x`, no system install performed) to inspect it directly from
the Linux sandbox.

**Key finding — the PDB IS stripped of type/member layout data:**
```
Has Types: true      <- container-level flag only
Is stripped: true    <- the real story
```
- `dump --types` → **0 TPI records** (no `LF_CLASS`/`LF_FIELDLIST`/`LF_MEMBER`
  data at all — no class layouts recoverable, for any class).
- `dump --symbols --modi=<EndTurnButton.cpp's module>` → **"Module stream
  not present"** (per-file private symbols, locals, source lines: gone).
- Public symbols, globals, and RTTI/vtables survive because they have
  external linkage and aren't part of the stripped type/private-symbol
  streams.

**What we DID confirm from public symbols (still fully present):**

- Class: `gladius::gui::world::EndTurnButton`
  (source: `Source/Gladius/GUI/World/EndTurnButton.cpp`)
- Multiply inherits from **9** interfaces, each with its own vtable:
  `Blueprintable`, `BuildingGroupListener`, `ComponentListener`,
  `PlayerListener`, `Renderable`, `SelectionControllerListener`,
  `UnitListener`, `Updatable`, `WorldListener`
- Member functions: `refresh()` (recomputes the button's current
  state/label — wired to fire on `TurnStartedMessage`,
  `UnitSelectedMessage`, `UnitUpdatedMessage`, `UnitRemovedMessage`,
  `CitySelectedMessage`, `BuildingGroupUpdatedMessage`,
  `NothingSelectedMessage`, `PlayerSelectedMessage`,
  `PlayerUpdatedMessage`, `WorldCreatedMessage`) and `endTurn()`
  (presumably invoked when `NextTask` fires while state == End Turn).
- Localization keys confirming the full set of possible button labels:
  `EndTurn`="End Turn", `OrderUnits`="Order Units (%1%)",
  `SkipUnit`="Skip Unit (1/%1%)", `OrderCity`="Order Cities (%1%)",
  `SkipCity`="Skip City (1/%1%)",
  `ExecuteQueuedOrders`="Execute Queued Orders (%1%)",
  `ChooseResearch`="Choose Research",
  `ClearNotifications`="Clear Notifications", `ExitCity`="Exit City".
  "End Turn" is the only fixed, counter-free string in that set.
- `GUI/Effects/BlinkEndTurnButtonHighlight.xml` (alpha 1→0→1 pulse, 2s
  loop) exists and is applied to the button only from compiled code
  (never referenced anywhere in XML) — plausibly the "ready" visual cue,
  but this is naming-based inference, not confirmed.
- `Gladius.exe` imports `IsDebuggerPresent` from kernel32 — noted as a
  possible factor in Phase 3's instability, not confirmed as the cause.
- No bundled anti-cheat found (checked `EOSSDK-Win64-Shipping.dll` for
  EAC/AntiCheat strings — none).

**Resolved addresses for this exact build** (PDB identity: RSDS GUID
`8E35E172-FF8D-4A49-8EE4-FC21612FE0DF`, age `3` — regenerate all of this
if the game updates):

| Symbol | Segment:Offset | RVA |
|---|---|---|
| `EndTurnButton::refresh()` | 0001:732800 | (seg1=.text, VA 0x1000) |
| `EndTurnButton::endTurn()` | 0001:729520 | (seg1=.text, VA 0x1000) |

Vtables (seg 2 = `.rdata`, VA `0x648000`):

| Vtable (for base) | RVA |
|---|---|
| Blueprintable *(lowest offset — best guess for primary/offset-0 vtable)* | `0x664B38` |
| Updatable | `0x664C68` |
| Renderable | `0x664C88` |
| ComponentListener | `0x664CC0` |
| BuildingGroupListener | `0x664D60` |
| PlayerListener | `0x664DB8` |
| SelectionControllerListener | `0x664E38` |
| UnitListener | `0x664E98` |
| WorldListener | `0x664F38` |

**Bottom line:** `sizeof(EndTurnButton)`, its member names/types/offsets,
and inherited-member layout are **not recoverable from this PDB** — the
data simply isn't in the file. Getting real member offsets requires
either a fresh unstripped PDB (unlikely to ever exist for a shipped
build) or empirical live-process observation (Phase 3 / Phase 4 below).

## Phase 3 — WinDbg Preview live debugging: paused, unresolved instability

- Installed WinDbg Preview (Microsoft Store, free). PDB auto-loads with
  zero config since it's colocated with the exe.
- Confirmed symbol resolution works: `x Gladius!gladius::gui::world::EndTurnButton::refresh`
  resolves correctly to `00007ff7\`1f483e80` (consistent across separate
  game launches in this environment).
- Set a **hardware** breakpoint (`ba e 1 <addr>`, DR-register based — no
  memory write) on `EndTurnButton::refresh`.

**Reproducible findings, in order of increasing intervention:**
| Action | Result |
|---|---|
| Attach only, no breakpoint, run normally | Stable — played multiple turns fine |
| Arm the breakpoint, then sit idle (no trigger) | Stable |
| Arm the breakpoint, then actually trigger it (click/move a unit → `refresh()` runs) | **Crashes, reproduced twice in a row** |

Crash signature both times: a flood of `GetContextState failed,
0x8007001F` across many threads (Gladius runs ~150+ threads), landing at
`ntdll!NtWaitForMultipleObjects+0x14`. This looks like a WinDbg Preview /
DbgEng engine problem gathering thread contexts across a large thread
count at the instant a hardware breakpoint trips — not something specific
to this address or function.

**Software breakpoint also tried and also failed.** For completeness we
also tried `bp /1 Gladius!gladius::gui::world::EndTurnButton::refresh` (a
software breakpoint — this one *does* write a transient, self-restoring
1-byte `0xCC` into process memory, technically crossing the standing "no
memory writes" rule, done once as a direct comparison test). Result: same
outcome as the hardware breakpoint — Gladius exited the instant it fired,
with WinDbg reporting process exit code `0x80000003`
(`STATUS_BREAKPOINT`/`EXCEPTION_BREAKPOINT` — the exception a breakpoint
normally raises for the debugger to intercept, here evidently not
handled and instead propagating to process termination).

**Conclusion:** both breakpoint mechanisms fail identically in WinDbg
Preview against this target. This strengthens the "WinDbg Preview engine
issue with high thread counts" theory over "hardware breakpoints
specifically are the problem" — but since both routes are now confirmed
dead ends here, **breakpoint-based approaches in WinDbg Preview are
closed off**, tried and failed, not just untried.

**Option identified but not used:**
- Classic (non-Preview) WinDbg — old, more battle-tested engine, might
  not share this bug. User's call: **declined for now** ("keep it in our
  pocket" — low expected payoff for the setup cost, per user's prior
  experience with this class of suggestion). This remains the one
  breakpoint-based avenue not yet actually tried, if ever revisited.

**Status: paused, not resumed.** Pivoted to Phase 4 instead — this wasn't
treated as a dead end so much as a reason to skip straight to the
architecture we wanted anyway (see below).

## Phase 4 — Passive `ReadProcessMemory` vtable scan: object located, state field identified

Rationale for the pivot: the final helper was never going to use a live
debugger anyway — it was always going to end up as passive
`OpenProcess`(read-only) + `ReadProcessMemory`. Skipping the debugger
also sidesteps Phase 3's specific failure mode entirely, since this
approach never suspends the process or queries thread contexts.

**Technique:** since we know all 9 of `EndTurnButton`'s vtable addresses
(table above, made absolute at runtime via the process's actual loaded
module base), scan the target's committed private memory for any of
those 9 eight-byte values. A lone hit could in principle be a coincidence;
several of the 9 landing within a couple hundred bytes of each other is
essentially unfakeable and confirms a live object without needing a
debugger to verify it.

**Deliverable so far:** `find_endturnbutton.py` in this folder.
- Pure Python 3 stdlib (`ctypes`), no external packages, no compiler
  needed.
- Opens the process with **only** `PROCESS_QUERY_INFORMATION |
  PROCESS_VM_READ`.
- Finds `Gladius.exe`'s PID and actual loaded base address (handles
  ASLR), computes the 9 absolute vtable addresses for this run, scans all
  `MEM_COMMIT` + `MEM_PRIVATE` regions via `VirtualQueryEx` +
  `ReadProcessMemory`, and clusters hits within 2048 bytes of each other.
  Reports any cluster with 2+ distinct vtables matched as a likely live
  object.
- Never suspends, breakpoints, writes memory, injects, or sends input.

**Status: run successfully, object found on first try.** Against a live
game (build with module base `0x00007FF71F3D0000` that session), the
scan found exactly one cluster with **9/9 vtables matched** in ~6.4GB of
scanned private memory, with zero stray hits anywhere else — as clean a
positive result as this technique can give:

```
Candidate object base ~ 0x00000187B4002F10  (9/9 vtables matched)
  +0x0000  vtable-for-Blueprintable         <- primary vtable (offset 0)
  +0x0010  vtable-for-Updatable
  +0x0018  vtable-for-Renderable
  +0x0040  vtable-for-ComponentListener
  +0x0300  vtable-for-BuildingGroupListener  <- +0x40..+0x300: 704-byte gap,
  +0x0348  vtable-for-PlayerListener            widget's own data lives here
  +0x0390  vtable-for-SelectionControllerListener
  +0x03D8  vtable-for-UnitListener
  +0x0420  vtable-for-WorldListener          <- 5 listener vtables evenly
                                                spaced 0x48 bytes apart
```

### Finding the state field: `dump_snapshot.py` + `diff_snapshots.py`

Added two more scripts (same access-rights restrictions as above — read
only, no writes/breakpoints/injection/input):
- `dump_snapshot.py <hex_address> <label> ["description"] [size_hex]` —
  reads a block of memory (default 0x600 bytes) from the object and
  saves it to `snapshot_<label>.bin`/`.txt`.
- `diff_snapshots.py <file_a> <file_b>` — prints every 8-byte-aligned
  word that differs between two snapshots.

Captured the object at `0x187B4002F10` (valid only for that one running
session — heap address, not module-relative) across four moments and
diffed them pairwise:

| Capture | Label shown | `+0x468` | `+0xF8` |
|---|---|---|---|
| orderunits3 | Order Units (3) | 6 | 0 |
| endturn | End Turn | 2 | (nonzero, ticking) |
| orderunits2 | Order Units (2) | 6 | (nonzero, ticking) |
| endturn2 | End Turn | 2 | (nonzero, ticking, larger) |
| skipunit | Skip Unit | 9 | — (not compared this round) |
| endturn3 | End Turn | 2 | — |

**`+0xF8` was a false lead**, initially mistaken for an "effect just
started" flag because it was 0 in the very first capture. It turned out
to be a live, monotonically-increasing counter (a timer/tick value) that
updates regardless of button state — ruled out once it showed up non-zero
during a second "Order Units" capture.

**`+0x468` is the confirmed state field.** Same two values reproduced
across two independent play sessions with *different* underlying unit
counts (3 vs 2), which a raw count could never do — and a third,
distinct value (`9`) appeared for a third distinct state ("Skip Unit"),
exactly as a discrete internal state enum would behave. Three different
non-ready states tested (`Order Units` ×2, `Skip Unit` ×1), three End
Turn captures, zero ambiguity:

**`EndTurnButton_object_base + 0x468 == 2` means the button currently
means "End Turn."**

### `poll_endturn_state.py` — continuous read-only validation

Added a third script: locates the object once via the same vtable scan,
then loops reading just `+0x468` every 250ms, printing only on change.
Run live through several real turns, this filled in almost the entire
internal state enum (values confirmed by playing, not by further
diffing):

| Value | State |
|---|---|
| 1 | Choose Research |
| **2** | **End Turn (ready)** |
| 4 | Exit City |
| 5 | Order City |
| 6 | Order Units |
| 7 | "Please Wait..." (turn processing/cycling - not one of the original 9 localization-key states, likely tied to the `processingContainer`/`processingLabel` widgets seen in `WorldHUD.xml`) |
| 8 | Skip City |
| 9 | Skip Unit |

Eight distinct non-2 values confirmed live across a real multi-turn
session, `2` appearing only and exactly at genuine "End Turn" moments
every time. Detection is considered **validated**. Remaining unconfirmed:
`Execute Queued Orders` and `Clear Notifications` (whichever values those
map to, likely `0` and/or `3`) - not seen yet, but irrelevant to
confidence in the `==2` check since no collision has occurred with any
value seen so far.

## Where we left off / next steps

**Detection work (Phases 1-4) is done and validated** — `find_endturnbutton.py`
locates the object, `poll_endturn_state.py` reliably reports its state
live, `+0x468 == 2` cleanly and repeatedly identifies "End Turn ready"
across a real multi-turn session with zero collisions against 8 other
observed states.

**The keypress step is now built:** `auto_end_turn.py`. Same object-location
and polling logic as `poll_endturn_state.py`, plus:
- Fires a single synthesized `Space` keypress (`SendInput`, keydown+keyup)
  only on the transition into state `2`, not repeatedly while held there.
- Only fires while Gladius is the foreground/focused window (checked via
  `GetForegroundWindow` + `GetWindowThreadProcessId`); never forces focus.
- `Ctrl+Alt+P` pauses/resumes (state is still polled and printed while
  paused, just no keypress is sent), `Ctrl+Alt+Q` quits — chosen over bare
  `P`/`Q` to avoid colliding with normal typing/gameplay, via debounced
  `GetAsyncKeyState` polling, still read-only.
**Playtested live on Windows — working, one edge case found and fixed.**
Across several real turns, every transition into state `2` correctly
fired exactly once (quick unit moves mid-animation, exiting a city,
skipping a unit, moving all possible units, etc.) except one:
**Choose Research -> End Turn** intermittently failed to actually end the
turn. Working theory: the state field flips to `2` slightly before the
Choose Research screen's own closing animation/overlay releases input,
so the synthesized Space got swallowed by the still-closing UI instead of
reaching the End Turn button.

**Fix applied:** on every transition into state `2`, the script now waits
`SETTLE_DELAY_SECONDS` (150ms), re-reads the state field, and only sends
Space if it's still `2` — applied uniformly rather than special-cased to
Research, since it's a general "let any closing UI actually finish"
guard and 150ms of latency on an End Turn press is imperceptible. Not
yet re-tested live against the Research case specifically.

**Settle-delay fix confirmed working** — retested live, Choose Research ->
End Turn now reliably ends the turn.

**Two more things found in the same playtest:**

- **State `2` can appear before you're actually in the turn loop** (e.g.
  while still in setup/menu screens getting a game going). The script
  will send Space in that situation too. Harmless in practice — Space
  does nothing in those menus — but noting it here so it doesn't look
  alarming if seen again. Not fixed, and probably not worth fixing: the
  `EndTurnButton` object (and its state field) evidently exists before a
  turn is properly underway, and there's no read-only signal available to
  distinguish "menu, don't care" from "real game, state happens to read
  2" without deeper investigation. Low priority since it's inert.
- **No notification when Gladius loses focus, unless a state-2 transition
  happened to occur at that exact moment.** This was a gap in the
  original implementation, not intended behavior — the foreground check
  only ever ran at the instant of a transition into state `2`, so tabbing
  away silently did nothing if no such transition happened while
  unfocused. **Fixed:** the script now checks foreground every poll and
  prints "Gladius lost focus" / "Gladius is now focused" on any change,
  independent of button state. Not yet retested live.

**Remaining:**
1. Playtest the new focus-change notification on Windows (tab away/back
   a few times, confirm the messages print as expected).
2. Optional extra rigor: capture the two still-unconfirmed states
   (`Execute Queued Orders`, `Clear Notifications`) if they come up
   naturally during play - not required, no collision risk found so far.

## Future work / ideas for later (not started)

Raised while discussing the ~90s one-time object-relocation cost on
every launch (a fresh full-memory vtable scan is required each time
because ASLR/the heap allocator re-randomizes addresses on every
process start - no address can just be cached across launches).

**The real fix — a static pointer chain instead of a scan.** Real game
trainers avoid rescanning every launch by finding a *fixed* pointer
somewhere in the module's own static/global data (e.g. a `g_world` or
`g_gui`-style singleton nearly every engine like this has) that always
points to the current `WorldHUD`, then walking a short, fixed chain of
dereferences down to `endTurnButton`. That chain is module-relative and
stable across every launch, so lookup becomes a handful of reads
(microseconds) instead of a multi-GB scan. Cost: a one-time
investigation to trace it — starting from the object address we already
have and scanning backward for "what points to this," walking that
upward a few levels until it's anchored to something module-relative
instead of a heap address. Fully within our existing read-only rules,
just applied in the other direction. **Worth doing.**

**Cheaper wins, short of the full pointer chain (also worth doing, and
not wasted effort even if the pointer chain happens later):**
- **Narrow the scan to actual heap memory** via `GetProcessHeaps`/
  `HeapWalk` instead of all `MEM_PRIVATE` committed memory. The 6.4GB
  scanned currently almost certainly includes texture/audio/asset
  buffers that dwarf the actual small-object heap - likely a large (10x+)
  speedup for very little code change.
- **Parallelize the scan** across a handful of threads - same technique,
  probably a 4-8x wall-clock speedup on a modern CPU, moderate effort.
- **A background watcher instead of a manually-run script:** a small
  tray app that notices Gladius has launched (cheap process-list check)
  and kicks off the scan quietly in the background the moment it does,
  so it's already resolved by the time you're a few turns in - doesn't
  reduce the 90s, just gets it off the critical path.
- **Compile to a real .exe** (PyInstaller or similar) with a tray icon
  and the P/Q hotkeys baked in, so running it is a double-click instead
  of opening a terminal and typing a command every session.

## Key reference facts

| Item | Value |
|---|---|
| Game | Warhammer 40,000: Gladius - Relics of War |
| Install path | `C:\Program Files (x86)\Steam\steamapps\common\Warhammer 40000 Gladius - Relics of War` |
| Binary | `Binaries\Windows-x86_64\Gladius.exe` (PE32+, x86-64) |
| Matching PDB | `Binaries\Windows-x86_64\Gladius.pdb` — stripped/public-symbols only |
| PDB identity | RSDS GUID `8E35E172-FF8D-4A49-8EE4-FC21612FE0DF`, age `3` |
| Class of interest | `gladius::gui::world::EndTurnButton` |
| Control ID | `Controls/NextTask` (polymorphic — meaning depends on game state) |
| This project folder | `C:\Users\Phatnoir\Documents\Developer\GladiusEndTurnHelper` |
| PDB tooling used | `llvm-pdbutil-15`, extracted (not installed) from Ubuntu's `llvm-15` package on the Linux sandbox side into `/tmp/llvmpdb` — that extraction does not persist; redo it if the PDB needs re-querying and the addresses above turn out stale (e.g. after a game update) |
| Debugger installed | WinDbg Preview (Microsoft Store) — still installed, usable if Phase 3 is revisited |
