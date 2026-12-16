# Gladius Auto-End-Turn Helper — Investigation Log

> **About this log.** This is the working notebook from figuring out how the
> End Turn button works inside `Gladius.exe`. It's published so you can check
> where every memory address and offset in `auto_end_turn.py` came from,
> instead of taking them on trust. The phases are roughly in the order the
> work happened, but sections were updated in place as things were learned,
> so some details (especially the September 2026 addresses) are now
> outdated. `README.md` describes the helper as it works today.
>
> If you only want to verify the important facts:
> - **Which object, and its vtables:** Phase 2 (class name and interfaces from
>   the PDB) and Phase 7 (the same data read from the exe's RTTI, which is
>   what the helper does at startup).
> - **That the object is found correctly:** Phase 4 (vtable scan, and the
>   layout check against all nine vtables).
> - **That `+0x468` is the button's state and what each value means:** Phase 4,
>   "Finding the state field" (memory snapshots diffed across button states,
>   then continuous polling during play), plus the live re-check in Phase 7.
> - **That the helper only reads memory:** the ground rules below, and
>   `auto_end_turn.py` itself (it opens the process with read-only access).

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
  the "End Turn" state. (The keypress step was built after Phase 4; see "Where we left off".)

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
| 3 | Execute Queued Orders |
| 4 | Exit City |
| 5 | Order City |
| 6 | Order Units |
| 7 | "Please Wait..." (turn processing/cycling - not one of the original 9 localization-key states, likely tied to the `processingContainer`/`processingLabel` widgets seen in `WorldHUD.xml`) |
| 8 | Skip City |
| 9 | Skip Unit |

Nine distinct non-2 values confirmed live across real multi-turn
sessions, `2` appearing only and exactly at genuine "End Turn" moments
every time. Detection is considered **validated**. Remaining unconfirmed:
`Clear Notifications` (likely `0`) - not seen yet, but irrelevant to
confidence in the `==2` check since no collision has occurred with any
value seen so far.

## Where we left off / next steps (updated 2026-09-05)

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

**Settle delay tuning (updated 2026-09-11):** 150ms still occasionally
missed the Choose Research -> End Turn transition in later play, so the
delay was raised to 350ms, which fixed it. Once 350ms had run reliably
across further sessions, it was brought back down to **250ms** as a
middle ground — still comfortably clear of the closing-UI race, with
less added latency on every End Turn press than 350ms.

Per-state settle delays (instead of one shared value for every
auto-press state) were discussed and deliberately deferred: it's a small,
fully reversible change to add later — swap each config value from
`true`/`false` to `false`/a delay-in-ms number, and replace the single
`time.sleep(SETTLE_DELAY_SECONDS)` call with a lookup keyed on the
triggering state — so there's no reason to build it before a real state
actually needs a different delay than the others.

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

**Remaining from Phase 4 / auto_end_turn.py — closed out (updated 2026-09-16):**
1. Focus-change notification playtested on Windows — works as intended.
2. `Clear Notifications` state: confirmed via extended play that it never
   appears as a button label in-game. Whatever function backs that
   `NextTask` meaning, it is not exposed to the player through the End
   Turn button, so there is no live state value to capture. Deprioritized
   indefinitely rather than left as a "todo to confirm someday" — not
   worth adding to `STATE_VALUE_BY_NAME`/`auto_press_config.json` unless
   this assumption changes.

**Current status of the object locator (updated 2026-09-11):**
- The reliable locator is the vtable structural scan in
  `locate_endturnbutton()`. It finds the object via structural
  fingerprint, not heap address. 9/9 exact vtable slot matches observed
  every session; requires ≥8/9 to accept.
- The single-needle vtable scan optimization is implemented (see Phase 6)
  but not yet measured on fresh launches. The ~90s scan is still what
  you will see until timing is confirmed.
- The fast pointer-chain shortcut (`locate_endturnbutton_fast()`,
  `CHAIN_ANCHOR_RVA`/`CHAIN_OFFSETS`) that used to be tried first in both
  `poll_endturn_state.py` and `auto_end_turn.py` has been **removed**.
  It was always documented as a session-specific path rather than a
  verified stable anchor (see Phase 5), and it never panned out as a
  reliable shortcut in practice, so it was cut rather than kept as dead
  weight. Both scripts now go straight to the vtable scan every run.

## Phase 5 — Pointer chain tracing: investigated, chain approach shelved

Goal: replace the ~90s full-heap vtable scan (paid every launch by
`find_endturnbutton.py`, `poll_endturn_state.py`, and `auto_end_turn.py`
alike) with a fixed, module-relative pointer chain that resolves in
microseconds - a static global variable somewhere in `Gladius.exe`'s own
data that ultimately leads to the live `EndTurnButton` object, discussed
as "the real fix" back when the detection work first wrapped up.

**Method:** work backward from the known live object address. Scan for
what points to it; if that's another heap object, treat its address as
the new needle and repeat, climbing the ownership chain one hop at a
time, until a hit lands inside the module's own image instead of the
heap. A module-image hit is a genuine static pointer - its RVA (offset
from module base) is fixed for this build and must reproduce identically
on every relaunch, which is the filter used to separate a real static
anchor from coincidental noise (heap-address-shaped bit patterns showing
up by chance in the 6.4GB heap scan is expected at some rate).

**Deliverables so far:**
- `find_pointer_chain.py` - given a needle (defaults to the live
  `EndTurnButton` object via the same vtable scan as before if no
  argument given, or an explicit hex address to climb an earlier hop),
  scans both the module's own writable PE sections (parsed live from the
  loaded image's own headers via `IMAGE_SCN_MEM_WRITE`, not by guessing
  section names) and the heap, for pointers to that needle. Saves a
  timestamped `pointer_scan_*.txt` result file every run.
- `diff_pointer_scans.py` - takes 2+ result files and reports which
  module-image RVAs are common to ALL of them (real static candidates)
  versus present in only some (discard as noise). Heap hits are listed
  per-file for reference but not diffed, since their absolute addresses
  are expected to differ every relaunch by design.

**Workflow:**
1. Boot the game, load into a turn, run `find_pointer_chain.py` with no
   argument - finds `EndTurnButton` and searches for pointers to it.
2. If it returns heap hits but no module-image hits (expected - the
   button almost certainly isn't pointed to directly by a static var,
   there's likely a `WorldHUD`/`World`/`Application`-style chain above
   it), pick one of the candidate vtable-anchor addresses reported for a
   heap hit and rerun `find_pointer_chain.py <candidate_address>` within
   the SAME session to climb another hop. If that candidate dead-ends,
   try another candidate for the same hit before giving up on that hop.
   No relaunch needed just to climb - only needed to confirm a candidate
   is real.
3. Once a run turns up a promising module-image hit, close the game,
   relaunch, load back into a turn, and rerun the same needle chain from
   scratch 2-3 times total (separate relaunches).
4. Run `diff_pointer_scans.py` across those result files. An RVA that
   survives all of them is a trustworthy static anchor; anything that
   doesn't reproduce gets discarded as noise.
5. Once a full chain (module anchor -> hop -> hop -> `EndTurnButton`) is
   confirmed, the fast lookup becomes: read `module_base + RVA`,
   dereference through each hop's recorded member-offset, done - no scan.

**Status: written and syntax-checked only, not yet run against the live
game** (this repo's working sandbox is Linux; execution requires the
Windows box with Gladius running, same as `auto_end_turn.py` initially).
Number of hops required is unknown until this is actually run - could be
one, could be several. Fully within the existing read-only rules
throughout (`PROCESS_QUERY_INFORMATION | PROCESS_VM_READ` +
`ReadProcessMemory` only, no writes/breakpoints/injection/input).

### Independent safety review (GPT), and what came of it

Before running any of this live, had GPT review both new scripts plus
this log with the specific question "could anything here damage Windows,
corrupt the game, destabilize the system, or do something unexpectedly
privileged?" **Verdict: no mechanism found for any of that** - the code
matches its own read-only claims (`ReadProcessMemory` only, no writes,
no `CreateRemoteThread`, no thread suspension, no elevated APIs), and
the review rated this safer than the WinDbg work in Phase 3 specifically
because it never suspends the target or touches its threads. Full
verdict table in that review: no mechanism to damage Windows or corrupt
Gladius; scanning can make Gladius/the desktop temporarily sluggish but
nothing worse; no reason found to run elevated.

Two categories of feedback came out of it, both acted on:

**Hygiene, applied project-wide (not just the new scripts):**
- Removed every "try running as Administrator" suggestion (`find_endturnbutton.py`,
  `poll_endturn_state.py`, `auto_end_turn.py`, `find_pointer_chain.py`,
  `dump_snapshot.py`). Nothing here has ever needed elevation for a
  same-privilege process; normalizing "just run it elevated" on failure
  was the actual risk flagged - not because these scripts do anything
  dangerous as elevated, but because it sets a bad precedent for any
  future version of this code, dependency, or accidental addition that
  might. Failures now just print the real `WinError` code to diagnose.
- Reduced the per-read chunk size from 64 MiB to 8 MiB in every
  memory-scanning loop (same four scripts). Doesn't change what's
  scanned, just avoids large temporary allocations and reduces
  Gladius/desktop stutter during a scan.
- `find_pointer_chain.py`'s result files now open with exclusive
  creation and fall back to a numbered suffix on a same-second
  collision, instead of silently overwriting an existing file.
- `locate_endturnbutton()` (duplicated in all four object-locating
  scripts) now backs its accept/reject decision with a strict check:
  it reads all 9 known member offsets directly and requires 8-9 exact
  matches against the real vtable addresses, rather than accepting any
  cluster with "2+ vtables found somewhere nearby." The loose clustering
  is now only a fast way to find candidates to verify, not the decision
  itself. `find_endturnbutton.py` (the exploratory/diagnostic tool)
  annotates every candidate with its exact-match count instead of
  gating, since its job is showing a human all candidates, not deciding
  automatically.

**A real correctness problem in the climbing procedure itself,** flagged
as the most important finding: a heap hit's address is where the
*pointer field* lives (some owning object's member), not necessarily
that object's own base address. The originally-described workflow -
take a heap hit and use it directly as the next needle - only works if
the field happens to sit at offset 0 of its object, which usually isn't
true, and silently produces a dead end (searching for pointers to the
*middle* of a struct), risking a night spent climbing a chain that was
broken from the first hop. First fix: `find_pointer_chain.py` scans
backward from the field for the nearest value that looks like it points
into `.rdata`, on the theory that's the owning object's own vtable at
its offset 0.

### Second review pass caught a flaw in that first fix

Sent the updated scripts back through GPT for a second look. Safety
verdict held (still nothing that can damage Windows or Gladius, still
comfortable running unelevated), the earlier hygiene/verification fixes
were confirmed sound, but it found a real problem with the object-base
heuristic itself - one that's actually implied by data this project
already had:

- **"Points into `.rdata`" isn't "is a vtable."** `.rdata` also holds
  strings, RTTI, and constant tables - so the original check was really
  "nearest `.rdata`-pointing value," weaker evidence than its name
  suggested.
- **More fundamentally: this codebase provably uses multiple
  inheritance** - `EndTurnButton` itself has 9 distinct vtables at 9
  different offsets (Phase 4's own finding). That means a pointer into
  what looks like the "middle" of an object can be entirely legitimate:
  an adjusted pointer to one of that object's *other* base-class
  subobjects, not a malformed reference. There is no single
  well-defined "the object base" to search for here - the README's
  original claim that a mid-object pointer is something "nothing
  legitimately holds" was simply wrong for a codebase built this way.
  Scanning backward and returning only the *nearest* vtable-looking
  value risked confidently reporting a secondary vtable as if it were
  uniquely "the" answer, when several different addresses in the same
  object could all be legitimate targets.

**Fixed:** `find_likely_object_base` was replaced with
`find_vtable_anchor_candidates`. Two changes:
1. **Stronger vtable check.** A candidate is no longer accepted just for
   falling inside `.rdata` - the script now dereferences it and checks
   how many of *its own* entries point into the module's executable
   `.text` section, much stronger evidence of vtable shape (an array of
   function pointers) than merely landing in `.rdata` - though still a
   heuristic, not proof; a weird constant table could in principle pass
   too.
2. **Report every candidate found, not just the nearest one.** Given
   confirmed multiple inheritance, there's no reason to assume the
   nearest hit is uniquely correct. The tool and its terminology no
   longer claim to find "the object base" - it reports candidate
   vtable-anchor addresses and is explicit that which one (if any)
   actually leads anywhere is for the next climb-and-relaunch round to
   determine empirically, not something a backward scan can decide by
   itself. `diff_pointer_scans.py` and its result-file format were
   updated to carry a list of candidates per heap hit instead of one.

### Third review pass: one real bug, one stale doc line

A third GPT pass on the updated code (same safety question - verdict
unchanged, still nothing that can damage Windows or Gladius) found the
new vtable check was validating the wrong address: `looks_like_vtable`
was called with `candidate_addr` (the heap location *holding* the
pointer) when it needed `value` (what that pointer *points to* - the
actual vtable, in `.rdata`). It was dereferencing the object's own
memory and checking whether *that* looked like a vtable, instead of
dereferencing the vtable it was supposed to be checking - so the
stronger check from the second pass was accidentally validating almost
nothing. **Fixed** with a one-line change at the call site, plus
renaming the `looks_like_vtable` parameter from `candidate_addr` to
`vtable_addr` (with a docstring warning about the distinction) so the
mistake is harder to reintroduce. Also fixed a stale line in this
README's Phase 5 workflow (step 2) that still described climbing with a
raw heap-hit address instead of one of the reported candidates -
`diff_pointer_scans.py`'s own guidance was already correct, only this
doc had drifted.

### First live run — 2026-09-02: tooling confirmed working, no anchor yet

Ran `find_pointer_chain.py` against the live game for the first time.
**Status: no static (module-relative) anchor found yet, but the tooling
itself is confirmed working correctly end-to-end** - object location,
strict 9/9 verification, the module-image scan, the heap scan, and the
vtable-anchor heuristic all behaved as designed.

**This session's facts** (heap addresses below are only valid for that
one running Gladius process - meaningless after any relaunch):
- `EndTurnButton` object base: `0x000002984920A2C0`, module base
  `0x00007FF7BB4D0000`.
- Hop 1 (pointers directly to `EndTurnButton`): **0 module-image hits,
  11 heap hits.** Reran hop 1 later in the same session with no argument
  and got a byte-for-byte identical result (same 11 addresses, same
  candidate lists) - confirms all 11 are stable, persistent references
  (e.g. long-lived listener registrations), not scan-time noise or
  transient allocations.

**Confirmed dead ends** (climbed directly - zero heap hits, nothing
currently points to these):
- `0x0000029833E88FD0`
- `0x0000029844574110` - notable because it was independently suggested
  by two *different* starting fields (`0x000002983CA572D0` and
  `0x000002983CA57350`, only `0x80` bytes apart) as their nearest
  candidate. Real corroboration between unrelated paths is exactly the
  kind of evidence worth trusting more than a single heuristic guess -
  it just happened to still dead-end here.
- `0x0000029847840C00` and `0x000002984A3CAD10` (both reached by
  climbing `0x0000029846F56FB8`).

**Identified as likely heap-pool/array noise, not a meaningful ownership
chain:** several climbs turned up long runs of candidates in
suspiciously regular, repeating clusters (strides of roughly `0x2C0`,
`0x260`, `0x50`, and `0x70` seen in different instances - e.g. 20-31
candidates for a single field, in evenly-spaced groups). Small-object
allocators pack many same-size allocations contiguously, so scanning
backward from almost any heap address tends to pass through several
*unrelated* neighboring objects that each have their own vtable - this
pattern showed up independently from at least four different starting
points, which reinforces reading it as allocator-bucketing noise rather
than a real chain. Deprioritized, not further explored this session:
`0x000002983A6ED570`, `0x0000029843CD8528`, `0x0000029844573740`,
`0x00000298445EB2F0` (whose own climb led into the same pattern), and
`0x000002983CA57790` (whose climb led into an even denser, perfectly
uniform version of the same pattern - almost certainly a bulk array).

**3 of the 11 original hits had no vtable-shaped candidate at all**
within the backward scan window: `0x000002983CA572D0`,
`0x000002983CA57350`, `0x000002983CA57790`. Working theory, not
confirmed: these may be raw entries in a flat `std::vector<T*>`-style
array (plausibly a listener list, given `EndTurnButton` implements 9
listener interfaces) rather than fields inside individually-allocated
polymorphic objects - which would explain why there's no vtable-shaped
value anywhere nearby to find. The current tool has no strategy tailored
to that case.

**Untried ground for a future session:**
1. `0x0000029833E823E8` - one of the original 11 hits, never climbed
   (has no vtable candidate itself, same open question as the three
   above).
2. `0x0000029833E890E8`'s remaining 21 candidates beyond the nearest one
   tried (`0x0000029833E88FD0`, confirmed dead end) - per the "if one
   candidate dead-ends, try another for the same field" guidance, the
   others on this field are still unexplored.
3. `0x0000029833E89FE8`'s 16 candidates - untried entirely.
4. The four "likely pool noise" fields above were deprioritized by
   pattern recognition, not disproven - worth a look if more promising
   leads run out.

**Ideas for whenever this resumes:**
- Try the untried candidates above first.
- Consider widening `BACKSCAN_WINDOW` (currently `0x1000`/4KB) for the
  "no candidate found" fields, in case a real owning vtable simply sits
  further back than the current window reaches.
- If the vector-of-listeners theory is right, the useful next needle for
  those three fields probably isn't a backward vtable scan at all, but
  "who points to the start of this array" or "who points to the object
  that owns the vector" - a different technique this tool doesn't
  currently implement.

### Forward BFS investigation — 2026-09-05: chain approach shelved

After the backward-climb sessions above found no static anchor, we tried
a complementary forward approach: enumerate all heap pointers in
`.data` (RVA `0xB5A000`, size `0x84730`) and do a BFS outward through
the heap to find if any static root reaches `EndTurnButton` within a
bounded number of hops. Tools built: `scan_data_section.py` (enumerates
`.data` heap pointers) and `trace_from_static.py` (BFS from all static
roots to a target address).

**Three sessions, three different paths (confirmed observations):**

| Session | Anchor RVA | Offsets |
|---|---|---|
| 1 (2026-09-05) | `0xBD98F8` | `[0x80, 0x28, 0x490, 0x4A8]` |
| 2 (2026-09-05) | `0xBD98E8` | `[0x1A8, 0x1D8, 0x0]` |
| 3 (2026-09-05) | `0xB62790` | `[0x3C0, 0x4A8, 0x118]` |

All three paths are real — they each actually reach `EndTurnButton` in
that session. They differ because BFS stops at the *first* path it
finds, and the heap graph has many short incidental paths. Finding three
different paths does not prove that no stable canonical path exists;
it proves that this BFS technique cannot reliably find one.

**Multi-path enumeration: BFS exploded, terminated.**
We modified `trace_from_static.py` to record all paths (not just the
first) and compare them across sessions. The BFS visited over 2.7 million
nodes with a frontier exceeding 1 million nodes and was still growing —
the game's heap is an extremely dense reference graph where almost any
region can reach almost any other within 3–5 hops. The run was killed
before completing.

**Interpretation (not proof):** the heap's density means generic BFS
produces many millions of incidental paths to any given object, and
there is no practical way to distinguish "stable ownership chain" from
"accidental short path" by BFS alone. Finding a canonical engine
ownership chain (if one exists) would likely require semantic reverse
engineering — reading the disassembly to understand which pointer fields
represent actual ownership rather than incidental references.

**Consequence for the hardcoded fast-path in the scripts:** the fast
pointer chain constants in `poll_endturn_state.py` and
`auto_end_turn.py` (`CHAIN_ANCHOR_RVA`, `CHAIN_OFFSETS`) were
**session-specific paths that happened to work when found**, not
verified stable anchors. The code tried this fast path first and fell
back to the vtable scan on failure, so it degraded gracefully, but
cross-session stability was never demonstrated — it stayed a speculative
shortcut, not a solved problem. **Removed 2026-09-11** (see the object
locator status note above): rather than keep an unreliable shortcut
around indefinitely, both scripts now always use the vtable scan.

## Phase 6 — Vtable scan profiling and single-needle optimization

### Performance profiling (confirmed observations, 2026-09-05)

Added timing instrumentation to `locate_endturnbutton()` to separate
memory-read time from pattern-search time. One measured run:

| Component | Time |
|---|---|
| `ReadProcessMemory` / `VirtualQueryEx` | **8.2 s** |
| Python `bytes.find()` pattern search (9 needles) | **82.6 s** |
| Other (VirtualQueryEx overhead, Python overhead) | 3.1 s |
| **Total** | **93.9 s** |

The bottleneck is entirely in repeated Python-level `bytes.find()` calls
over the same memory buffer — once per vtable needle per chunk. Memory
reads are not the bottleneck.

Also measured: all 9 vtables each appeared exactly **1 time** in private
committed memory during this session. The object fingerprint is uniquely
identifying in this process.

### Single-needle optimization (implemented, not yet measured on fresh launches)

Since all 9 vtables are equally rare (1 hit each), we only need to scan
for one. The updated `locate_endturnbutton()` in both scripts now:

1. Searches memory for only the **WorldListener** vtable (RVA `0x664F38`,
   known object offset `+0x420`).
2. For each hit: `candidate_base = hit_addr - 0x420`.
3. Verifies all 9 vtable slots at their known exact offsets
   (requiring ≥8/9 matches). No clustering step.

This eliminates 8 of the 9 pattern-search passes. Based on the profiling
above, the rough hypothesis is that scan time drops from ~94 s to
somewhere around 18–20 s. **This is a projection, not a measured result.**
Actual timing on fresh cold launches should be recorded before treating
this as established.

### Bug fixed during this work

The state field at `EndTurnButton + 0x468` is **32 bits wide**, not 64.
Reading it with `read_u64` produced correct low bytes but garbage upper
bytes (e.g. `0x3030783000000002` instead of `2`). Fixed by adding
`read_u32()` and using it for all state-field reads in both scripts.
Pointer traversal still uses `read_u64`.

State 7 ("Please Wait") also added to `STATE_NAMES` in both scripts.

### Next-session checklist — measured (updated 2026-09-16)

- Run across several completely fresh Gladius launches: scan time lands
  in the **8–18s range**, well under the ~18–20s projection (and far
  under the original ~94s full 9-needle scan).
- Single-needle locator achieves **9/9** on the structural fingerprint
  every launch tested so far — no misses observed.
- No file-based logging of scan timing exists (`auto_end_turn.py` only
  prints "Scan done in X.Xs" to console, nothing persisted) — the numbers
  above are from a handful of manual runs, not an automated log. Build a
  log file only if a larger sample or historical record is actually
  wanted later.
- Given consistent sub-20s timing and 9/9 accuracy, no further
  region-selection or matcher investigation is currently warranted.

### Future hypothesis: region-level pre-filter (deprioritized 2026-09-16)

We now know what `EndTurnButton` looks like structurally. We do not yet
know whether the memory region or allocation *containing* it has
reproducible characteristics across launches.

The single-needle scan already measures 8–18s with 9/9 accuracy across
fresh launches (see checklist above) — comfortably fast enough in
practice, so this further optimization is deprioritized rather than
pursued now. If it's ever revisited: after confirming the single-needle
scanner on several cold launches, record the `VirtualQueryEx` properties
of the containing region for each confirmed find: `AllocationBase`,
`RegionSize`, `Type`, `State`, `Protect`, and any other structural
attributes visible from the outside. If these are consistent across
launches, they could serve as a first-stage filter — reject regions that
don't match, then apply the single-needle scan only to what remains.

**Do not assume this filter is viable until measurements demonstrate it.**
A possible staged locator (if evidence supports each stage):

1. Enumerate committed private memory via `VirtualQueryEx`.
2. Reject regions whose structural properties don't match the empirically
   established profile (only if such a profile is found to be stable).
3. Search remaining regions for the WorldListener vtable.
4. Back-calculate candidate object base from the known member offset.
5. Verify the tight early fingerprint (`+0x000`, `+0x010`, `+0x018`,
   `+0x040`) cheaply.
6. Verify the remaining known members (`+0x300`, `+0x348`, `+0x390`,
   `+0x3D8`, `+0x420`).
7. Read and poll state at `+0x468`.

## Future work / ideas for later (not started)

The generic-BFS pointer-chain approach has been shelved (see Phase 5 /
Phase 6 above). The single-needle vtable scan is the current active
optimization path.

**Early-exit vtable scan — implemented 2026-09-17.** `locate_endturnbutton()`
(both `auto_end_turn.py` and `poll_endturn_state.py`, previously duplicated
with the same collect-then-verify structure) now verifies each raw hit
inline, against the 8/9-offset check, the instant it's found during the
scan, and `return`s immediately on the first one that clears
`MIN_EXACT_OFFSET_MATCHES` — instead of always walking the entire heap
first and only verifying afterward. This is safe regardless of how many
raw hits exist per session (the strict 8/9 check already rejects a
stale/wrong candidate on its own - see the "false positives" discussion
this idea came from), so it isn't "grab the first raw hit," it's
specifically "verify inline, break on first *verified* pass." A stray or
stale hit (e.g. a leftover copy in freed-but-not-yet-reused memory) that
fails verification is skipped and the scan just continues to the next hit
or region. Expected to help on sessions where the real object sits in an
early-scanned region and do nothing on sessions where it's late - not
expected to fix the scan-timing variance itself, which is more likely
driven by how much heap there is to scan that session (game/save state)
than by hit count. Not yet measured live for its actual speed impact;
worth recording timings across a few more sessions to see how often it
helps in practice.

**Deliberately not pursuing for now — decided against, not just
untried:**
- `GetProcessHeaps`/`HeapWalk` as a scan narrower: measured single-needle
  timing (8–18s, see Phase 6 checklist) is fast enough in practice —
  not pursuing this unless that changes.
- Parallelizing the scan across threads: same call — single-needle
  timing is already comfortably fast, not worth the complexity now.
- A background tray watcher and compiling to a PyInstaller `.exe` were
  considered as distribution improvements. Still decided against: the
  goal is a readable `.py` a user runs themselves, not a binary that
  looks like "random stranger's game-memory reader." Revisit only if
  distribution requirements change.
- Canonical engine ownership chain via disassembly: the only remaining
  viable pointer-chain avenue. Would require reading Gladius assembly to
  identify which pointers represent true ownership. No immediate plans.
  
**Notes from playtesting (2026-09-11):**

- State `3` identified as `Execute Queued Orders` — updated in the state
  table above and in `STATE_NAMES` in both `poll_endturn_state.py` and
  `auto_end_turn.py`.
- Gameplay caution, unconfirmed: if `Execute Queued Orders` is left
  until the last available button-worthy state and one of the queued
  units runs into an enemy along its path, it may skip that unit's
  attack chance for the turn. Worth keeping in mind before enabling
  `ExecuteQueuedOrders` in the config below.

### Configurable auto-press states (`auto_press_config.json`)

`auto_end_turn.py` no longer hardcodes "state 2 (End Turn) is the only
thing worth pressing Space for." It reads `auto_press_config.json` (next
to the script) at startup — a flat `{"StateName": true/false}` map — and
builds the set of state values to auto-press from whichever entries are
`true`. Default file ships with only `"EndTurn": true`; the other 7
toggle any of the button's other real meanings on if you want a state
auto-advanced too (e.g. `"ExecuteQueuedOrders": true`, mindful of the
caution above).

```json
{
  "EndTurn": true,
  "ChooseResearch": false,
  "ExecuteQueuedOrders": false,
  "ExitCity": false,
  "OrderCity": false,
  "OrderUnits": false,
  "SkipCity": false,
  "SkipUnit": false
}
```

Notes on the design:
- `"Please Wait"` (state 7) is deliberately not a valid key — it's a
  processing overlay, not a real `NextTask` meaning, so there's never a
  sensible reason to auto-press through it.
- `"ClearNotifications"` is also not yet a valid key — its numeric state
  value hasn't been observed live (see the state table above), so
  there's nothing to map it to. Add it to `STATE_VALUE_BY_NAME` in
  `auto_end_turn.py` once that value is confirmed.
- If the file is missing, unreadable, or not valid JSON, the tool prints
  a message and falls back to `EndTurn`-only behavior rather than
  failing to start. Unknown keys are ignored with a printed warning
  rather than rejecting the whole file.
- All enabled states share one `SETTLE_DELAY_SECONDS` (currently 250ms)
  rather than a per-state delay. Per-state delays were considered and
  deliberately deferred — see the note in the settle-delay section above
  for why this isn't a hard retrofit if it's ever actually needed.


## Phase 7 — December 2026 game update: addresses read from RTTI

A Gladius update on 2026-12-15 rewrote `Gladius.exe` and `Gladius.pdb`, and
the helper stopped finding the button. The cause was the nine hardcoded
vtable RVAs: the new exe is larger, so every vtable moved (e.g. Blueprintable
`0x664B38` → `0x6F14C0`, WorldListener `0x664F38` → `0x6F18C8`).

Rather than re-extract the new addresses from the PDB, the helper now reads
them from the MSVC RTTI that ships inside `Gladius.exe` itself:

1. Find the mangled class name `.?AVEndTurnButton@world@gui@gladius@@` in the
   exe. It sits 16 bytes into the class's TypeDescriptor.
2. Find every CompleteObjectLocator in `.rdata` that points at that
   TypeDescriptor (signature `1`, and its self-RVA matches its own position).
   There is one per vtable, and its `offset` field is where that vtable sits
   inside the object.
3. Each vtable is the slot right after a pointer to its locator.

On the new build this found exactly nine vtables, at object offsets `+0x000`,
`+0x010`, `+0x018`, `+0x040`, `+0x300`, `+0x348`, `+0x390`, `+0x3D8` and `+0x420`.
These match the layout found by hand in Phase 4, which independently confirms
that layout. The lookup takes about 0.01 s and needs no PDB or external tools.

Live check against a running game on the new build: the scan found the object
in 6.7 s with 9/9 vtables matching. The state field was still at `+0x468`, and
values followed real play exactly (Choose Research → Exit City → End Turn →
Please Wait → Skip Unit / Order Units).

What's still build-specific: the `+0x468` offset and the state numbers. They
belong to the button's own data, which RTTI doesn't describe. If a future
patch moves them, the helper logs "unknown value" warnings, and the Phase 4
snapshot method is how to find them again.

The same session also changed the helper so it waits for Gladius and a loaded
save, rescans when the button goes away, and uses proper global hotkeys. The
scripts in this folder were not updated and still contain the September
addresses. The reference table below also describes the September build.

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
