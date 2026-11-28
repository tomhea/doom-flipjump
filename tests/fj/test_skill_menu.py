"""M7 P1.5 -- the menu's STATE MACHINE and the RESTART BLOCK, in fj, against a plain-Python mirror.

`wall_renderer.menu_state_lines(restart)` is the part of the game tier's menu that decides: the
polls record enter / esc / up / down on their down edges (`kb.poll`), and these lines turn them into
`mode` (menu or world), `menu_scr` (main menu or skill screen), `menu_sel` (the highlighted skill),
and -- on NEW GAME -- the chosen skill's restart block (`restart_lines`): every persisted cell back to
that skill's level start. This runs those EXACT lines in a frame loop on a synthetic level (two
leaves, three runtime things, two doors, two flagged things), driven by the real keyboard device,
and prints after every frame EVERY cell the restart block writes: the view (x, y, angle), every door
cell, every runtime thing's binding and position, every list byte and every flag. The cells start
DIRTY -- each at a value no level start holds -- so a restart that misses one shows.

The expectation is the Python side of docs/gp-skill-menu.md's rules, `doomfj.menu.menu_step` (the
mirror every gate that drives the game binary through its menu steps), and the device's contract
(one event per poll tic, due when the tic reaches it) -- not a run of the program.

⚠ THE CONTROLS (R9): the up/down moves swapped, and the restart block with each group of its writes
dropped in turn (the list zeroing, the doors, the positions, the bindings, the view's y and angle,
the per-skill links, the flags), are assembled through the same harness and must each disagree with
the mirror on some script. Until the P1.5 review this printed only viewx, dstate, two list bytes a
side and one flag, and no skill linked two things -- so a restart that missed viewy, viewangle, the
other door cells, the bindings, the positions or a link passed, and only the list zeroing had a
control.

M7 P3.4 (docs/gp-help.md): the HELP screen and the main menu's second item run here too -- h from
the world and from the main menu, enter on HELP, esc / h closing back to where the help was opened,
up / down on the main menu clamped at both items, h ignored on the skill screen and on LEVEL
COMPLETE (`HELP_SCRIPTS`), with mutants of the new lines as controls.

P10 (the owner's play-test, 2026-10-12): `g_live` -- a game in progress (menu.menu_step's `live`) -- is printed with
the menu's three cells and followed like them. The boot has no game: esc on the boot menu is no rule, the skill screen
opens on MEDIUM, and the world is reached through NEW GAME; the world opens the menu on RESUME; LEVEL COMPLETE leaves
on ANY key (`ev_any`, the discarded keys included) for the boot's menu. `RESUME_SCRIPTS` and `LIVE_MUTANTS` are the
rung's own.
"""
from pathlib import Path

import flipjump as fj
import pytest
from flipjump.interpreter.io_devices.KeyboardIO import KeyboardIO, KeyEvent, ScriptedKeyEventSource

from doomfj.config import Config
from doomfj.keyboard import KC_DOWN, KC_UP                                    # noqa: E402
from doomfj.doorcode import WAIT_NIBBLES
from doomfj.harness import W
from doomfj.menu import (ANY_KEY_EVENT, HELP_GAME_SCR, HELP_MENU_SCR, LEVEL_DONE_ENTER, LEVEL_DONE_SCR,
                         LEVEL_DONE_SCREENS, MAIN_EXIT_SCR, MAIN_HELP_SCR, MAIN_RESUME_SCR, MENU_HALTED, MENU_KEYS,
                         menu_step)
from doomfj.things import spawn_leaf_lists
from doomfj.restartcode import routine_lines
from doomfj.restartcode import LVTIME_NIBBLES
from doomfj.wall_renderer import (BOOT_MENU_SKILL, MENU_STATE_DECLS, SKILLS, menu_state_lines,
                                  restart_lines)
from doomfj.automap import has_page                                         # M8: the map page
from doomfj.menu import MAIN_MAP_SCR, program_cells                        # M8
from doomfj.wall_renderer import AUTOMAP_STATE_DECLS                       # M8

SRC = [Path("src/fj") / "input.fj", Path("src/fj") / "m1_reset.fj"]
# M8 (the owner, 2026-10-18: "Add it to e1m1 too"): E1M1's menu has the MAP item (down from HELP, up from EXIT) -- the
# machine is run as E1M1 emits it, `amap` printed beside `menu_scr` (menu.program_cells: the oracle's map states)
AUTOMAP = has_page("E1M1")
POLLS, FRAMES = 4, 8 + AUTOMAP          # M8: one more frame for the extra down to EXIT past MAP
ENTER, ESC, UP, DOWN, W_KEY, S_KEY = 0x0D, 0x1B, KC_UP, KC_DOWN, 0x77, 0x73
H_KEY = 0x68                                        # M7 P3.4: help
Q_KEY = 0x71                                        # P10: a key the poll's table discards -- still "any key"
M32 = 0xFFFFFFFF

# the synthetic level: the spawn (a NEGATIVE y, so the 32-bit wrap is checked), two doors, three
# runtime things on two leaves, two flagged (baked vanishable) things
SPAWN = type("Spawn", (), {"x": 100 << 16, "y": -(200 << 16), "angle": 0x40000000})()
NDOORS, NSS = 2, 2
NLIFT = 2
BINDS = [0, 1, 0]                                   # each runtime thing's spawn leaf
POS = [0x0005000600070008, 0x0001000200030004, 0xFFF0FFF1FFF2FFF3]
# which runtime things each skill spawns, and each flag, for easy, medium, hard. Things 0 and 2
# share leaf 0, so hard -- which has both -- LINKS them (thnext[0] = 3): a non-zero link, so the
# per-skill blocks' thnext bit flips are generated and run.
PRESENT = ([0, 1, 1], [1, 1, 0], [1, 1, 1])
VIS = ([1, 0], [0, 1], [1, 1])
PER_SKILL = [(*spawn_leaf_lists(BINDS, NSS, present=p), list(v)) for p, v in zip(PRESENT, VIS)]
NT, NVIS = len(BINDS), len(VIS[0])

# EVERY cell the restart block writes, in the order the dump prints it: (label, nibbles, count);
# element i sits at `label + i*nibbles*dw`. The byte arrays are read through a pointer.
HEX_TARGETS = [("viewx", 8, 1), ("viewy", 8, 1), ("viewangle", 8, 1),
               ("dstate", NDOORS, 1), ("ddir", NDOORS, 1), ("dsub", NDOORS, 1),
               ("dwait", WAIT_NIBBLES * NDOORS, 1),
               ("thss_rt", 16, NT), ("thpos_rt", 16, NT), ("thvis", 2, NVIS),
               # M7 P2a.1's door cells and P2a.2's exit cells (restart_lines' nwalk=1: one W1 bit)
               ("dreq", NDOORS, 1), ("pcard", 1, 1), ("wfired", 1, 1), ("lvdone", 1, 1),
               ("pusedn", 1, 1),
               # M7 P2b's movers (restart_lines' nlift=NLIFT)
               ("lstate", NLIFT, 1), ("ldir", NLIFT, 1), ("lsub", NLIFT, 1),
               ("lwait", WAIT_NIBBLES * NLIFT, 1), ("lreq", NLIFT, 1), ("fswitch", 1, 1),
               # M7 P7 (doomfj.restartcode): the level time and the restart request back to 0; the skill the
               # restart restores to = the one NEW GAME chose
               ("lvtime", LVTIME_NIBBLES, 1), ("g_rs", 1, 1), ("g_skill", 1, 1),
               # M7 P6+P7: the turn's held flag (reference_model.turn_step) -- no turn held at the level start
               ("p_tnh", 1, 1)]
BYTE_TARGETS = [("sshead", NSS), ("thnext", NT)]
FIELDS = "msvl " + " ".join([f"{lb}[{i}]" for lb, _n, c in HEX_TARGETS for i in range(c)]
                           + [f"{lb}[{i}]" for lb, c in BYTE_TARGETS for i in range(c)])

# the cells start DIRTY: each at a value no skill's level start holds
DIRTY = {"viewx": [0x12345678], "viewy": [0x0BADF00D], "viewangle": [0x76543210],
         "dstate": [0x33], "ddir": [0x21], "dsub": [0x55], "dwait": [0x9A9A],
         "thss_rt": [0x9999, 0x8888, 0x7777], "thpos_rt": [0x1111, 0x2222, 0x3333],
         "thvis": [0x5A, 0xA5], "sshead": [0xA5, 0x5A], "thnext": [0x77, 0x66, 0x55],
         "dreq": [0x11], "pcard": [1], "wfired": [1], "lvdone": [1], "pusedn": [0],
         "lstate": [0x93], "ldir": [0x21], "lsub": [0x11], "lwait": [0x1A1A], "lreq": [0x11],
         "fswitch": [1], "lvtime": [0xBEEF], "g_rs": [1], "g_skill": [1], "p_tnh": [1]}
# the menu's own declarations less the exit's two cells and P7's three, which the harness declares DIRTY (P10: and
# `g_live`, which the harness boots: 0 on the boot menu, 1 on LEVEL COMPLETE -- a game was in progress)
MENU_DECLS_CLEAN = [d for d in MENU_STATE_DECLS
                    if not d.startswith(("lvdone:", "pusedn:", "lvtime:", "g_rs:", "g_skill:", "g_live:"))]


def level_start(k) -> dict:
    """skill k's level start: the value of every restart target"""
    head, nxt, vis = PER_SKILL[k]
    return {"viewx": [SPAWN.x & M32], "viewy": [SPAWN.y & M32], "viewangle": [SPAWN.angle & M32],
            "dstate": [0], "ddir": [0], "dsub": [0], "dwait": [0],
            "thss_rt": list(BINDS), "thpos_rt": list(POS), "thvis": list(vis),
            "sshead": list(head), "thnext": list(nxt),
            "dreq": [0], "pcard": [0], "wfired": [0], "lvdone": [0], "pusedn": [1],
            "lstate": [0], "ldir": [0], "lsub": [0], "lwait": [0], "lreq": [0], "fswitch": [0],
            "lvtime": [0], "g_rs": [0], "g_skill": [k], "p_tnh": [0]}


def _dump():
    """print: mode menu_scr menu_sel g_live (P10), then every HEX_TARGETS element and every BYTE_TARGETS byte,
    space-separated -- `_fmt` is the same line"""
    out = ["    hex.print_as_digit 1, mode, 0", "    hex.print_as_digit 1, menu_scr, 0",
           "    hex.print_as_digit 1, menu_sel, 0", "    hex.print_as_digit 1, g_live, 0",
           "    hex.print_as_digit 1, amap, 0"]                                           # M8
    for label, n, count in HEX_TARGETS:
        for i in range(count):
            out += ["    stl.output_char 32", f"    hex.print_as_digit {n}, {label} + {i * n}*dw, 0"]
    for label, count in BYTE_TARGETS:
        for i in range(count):
            out += ["    stl.output_char 32",
                    f"    hex.set w/4, tm_base, {label}", f"    hex.set w/4, tm_idx, {i}",
                    "    hex.ptr_index tm_p, tm_base, tm_idx", "    hex.read_byte tm_v, tm_p",
                    "    hex.print_as_digit 2, tm_v, 0"]
    return out + ["    stl.output 10"]


def _fmt(st) -> str:
    ms, am = program_cells(st["scr"])                                                 # M8: (menu_scr, amap)
    return " ".join(["%d%x%d%d%d" % (st["mode"], ms, st["sel"], st["live"], am)]     # P10: the hold's codes are hex
                    + ["%0*x" % (n, v) for label, n, _c in HEX_TARGETS for v in st[label]]
                    + ["%02x" % v for label, _c in BYTE_TARGETS for v in st[label]])


def _program(state_lines, routines, scr0=0):
    cells = []
    for label, n, _count in HEX_TARGETS:
        cells += [f"{label}:"] + [f"    hex.vec {n}, {v}" for v in DIRTY[label]]
    for label, _count in BYTE_TARGETS:
        cells += [f"{label}:"] + [f";{v} * dw" for v in DIRTY[label]]
    return "\n".join([
        "stl.startup_and_init_all",
        "tm_frame:",
        "    hex.zero 1, ev_enter", "    hex.zero 1, ev_esc", "    hex.zero 1, ev_up",
        "    hex.zero 1, ev_dn", "    hex.zero 1, ev_help", "    hex.zero 1, ev_any",    # P10: ev_any
        f"    rep({POLLS}, i) kb.poll kstat, kcode, kb_f, kb_b, kb_l, kb_r, kb_u, kb_sl, kb_sr, kb_fi, kb_w1, kb_w2, kb_w3, kb_w4, kb_w5, kb_now, "
        "ev_enter, ev_esc, ev_up, ev_dn, ev_help, ev_any, bad",
        *state_lines,
        *_dump(),
        "    hex.inc 2, tm_count",
        "    hex.cmp 2, tm_count, tm_frames, tm_frame, tm_done, tm_done",
        "tm_done:", "    stl.loop",
        "bad:", "    stl.output_char 0x21", "    stl.loop",
        *routines,                                      # fcall'd only (M7 P7: restartcode.routine_lines)
        "mode: hex.vec 1, 1",
        f"g_live: hex.vec 1, {_boot_live(scr0)}",                  # P10
        *[f"menu_scr: hex.vec 1, {scr0}" if d.startswith("menu_scr:") else d for d in MENU_DECLS_CLEAN],
        *AUTOMAP_STATE_DECLS,                                       # M8: amap, ev_map (no script presses M)
        "kstat: hex.vec 1", "kcode: hex.vec 2", "kb_f: hex.vec 1", "kb_b: hex.vec 1",
        "kb_l: hex.vec 1", "kb_r: hex.vec 1", "kb_u: hex.vec 1",
        "kb_sl: hex.vec 1", "kb_sr: hex.vec 1", "kb_fi: hex.vec 1", "kb_w1: hex.vec 1", "kb_w2: hex.vec 1", "kb_w3: hex.vec 1", "kb_w4: hex.vec 1", "kb_w5: hex.vec 1",   # M7 P4.1
        "kb_now: hex.vec 13",                                       # P9: the press latch kb.poll sets
        "tm_count: hex.vec 2", f"tm_frames: hex.vec 2, {FRAMES}",
        "tm_base: hex.vec w/4", "tm_idx: hex.vec w/4", "tm_p: hex.vec w/4", "tm_v: hex.vec 2",
        *cells,
    ]) + "\n"


def _assemble(tmp, name, state_lines, restart, scr0=0):
    """`restart`: the (common, skills) pair whose routines the program places"""
    src = tmp / f"{name}.fj"
    src.write_text(_program(state_lines, routine_lines(restart), scr0), encoding="utf-8")
    consts = Config().emit_fj_consts(tmp / "fj_consts.fj")
    out = tmp / f"{name}.fjm"
    fj.assemble([consts.resolve(), *[p.resolve() for p in SRC], src.resolve()], out,
                memory_width=W, show_progress=False)
    return out


def _run(fjm, events):
    io = KeyboardIO(ScriptedKeyEventSource([KeyEvent(*e) for e in events]))
    fj.run(fjm, io_device=io, show_progress=False, print_termination=False)
    return io.get_output(allow_incomplete_output=True).decode("ascii").split("\n")[:FRAMES]


def _boot_live(scr0) -> int:
    """P10: `g_live` at the harness's boot -- the boot menu has no game; LEVEL COMPLETE (the exit switch's state, its
    hold included) had"""
    return int(scr0 in LEVEL_DONE_SCREENS)


def _expected(events, scr0=0):
    """docs/gp-skill-menu.md's rules in plain Python, frame by frame -> (lines, states); `scr0`:
    the screen the program boots on (LEVEL_DONE_SCR: as the exit switch leaves it). P10: the skill screen's
    highlight boots at MEDIUM (BOOT_MENU_SKILL), and every key's down edge is "any" (keyboard.frame_keys' rule)"""
    pending = sorted((KeyEvent(*e) for e in events), key=lambda e: e.tic)
    st = {"mode": 1, "scr": scr0, "sel": SKILLS.index(BOOT_MENU_SKILL), "live": _boot_live(scr0),
          **{label: list(v) for label, v in DIRTY.items()}}
    lines, states, index = [], [], 0
    for frame in range(FRAMES):
        ev = set()
        for tic in range(frame * POLLS, (frame + 1) * POLLS):
            if index < len(pending) and pending[index].tic <= tic:
                e = pending[index]
                index += 1
                if e.is_down and e.keycode in MENU_KEYS:
                    ev.add(MENU_KEYS[e.keycode])
                if e.is_down:
                    ev.add(ANY_KEY_EVENT)           # P10
        st["mode"], st["scr"], st["sel"], new_game, st["live"] = menu_step(st["mode"], st["scr"], st["sel"], ev,
                                                                           st["live"], automap=AUTOMAP)
        if st["scr"] == MENU_HALTED:                # P9: EXIT halts the program mid-frame: no dump, no later frame --
            lines.append("")                        # the output ends with the last frame's newline
            states.append(dict(st))
            break
        if new_game is not None:                    # the chosen skill's level start
            st.update(level_start(new_game))
        lines.append(_fmt(st))
        states.append({k: list(v) if isinstance(v, list) else v for k, v in st.items()})
    return lines, states


def _first_difference(name, got, want) -> str:
    for f, (g, w) in enumerate(zip(got, want)):
        if g != w:
            return "%s, frame %d:\n  cell %s\n  fj   %s\n  want %s" % (name, f, FIELDS, g, w)
    return "%s: %d frames printed, %d expected" % (name, len(got), len(want))


SCRIPTS = {
    "idle: the menu, medium highlighted, nothing reset": [],
    "esc at boot is no rule: no game in progress (P10)": [(0, True, ESC), (1, False, ESC), (4, True, ESC),
                                                          (5, False, ESC)],
    "new game at medium (enter, enter)": [(0, True, ENTER), (1, False, ENTER), (5, True, ENTER),
                                          (6, False, ENTER)],
    "down to hard, down clamps; new game at hard": [
        (0, True, ENTER), (1, False, ENTER), (4, True, DOWN), (5, False, DOWN),
        (8, True, S_KEY), (9, False, S_KEY), (12, True, ENTER), (13, False, ENTER)],
    "up to easy, up clamps; new game at easy": [
        (0, True, ENTER), (1, False, ENTER), (4, True, UP), (5, False, UP),
        (8, True, W_KEY), (9, False, W_KEY), (12, True, ENTER), (13, False, ENTER)],
    "easy, back out, in again, easy kept": [
        (0, True, ENTER), (1, False, ENTER), (4, True, UP), (5, False, UP),
        (8, True, ESC), (9, False, ESC), (12, True, ENTER), (13, False, ENTER),
        (16, True, ENTER), (17, False, ENTER)],
    "in the world, enter opens the main menu on RESUME; enter resumes": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ENTER), (9, False, ENTER), (12, True, ENTER), (13, False, ENTER)],
    # the P1.5 review: esc FROM THE WORLD (`mn_world` -> `mn_open`) was reached by no fj test and no
    # gate -- every script above left the world with enter or never entered it
    "in the world, esc opens the main menu on RESUME; esc resumes": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, ESC), (13, False, ESC)],
    "after a new game, esc opens the main menu, not the skill screen": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC)],
    "two events in one frame: esc wins over enter": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ESC), (5, True, ENTER), (6, False, ESC),
        (7, False, ENTER)],
    "a new game over a game in progress: RESUME, down, enter, up, enter (easy)": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, DOWN), (13, False, DOWN),
        (16, True, ENTER), (17, False, ENTER), (20, True, UP), (21, False, UP),
        (24, True, ENTER), (25, False, ENTER)],
}

# M7 P2a.2 -- from the LEVEL COMPLETE screen (a program booted on it: the exit switch's state)
LEVEL_DONE_SCRIPTS = {
    "level complete: nothing held stays": [],
    "level complete: up leaves for the boot menu (any key); down there highlights HELP": [
        (0, True, UP), (1, False, UP), (4, True, DOWN), (5, False, DOWN)],
    "level complete: enter -> the main menu -> new game at medium": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ENTER), (9, False, ENTER)],
    "level complete: esc -> the main menu; esc again is no rule (no game in progress)": [
        (0, True, ESC), (1, False, ESC), (4, True, ESC), (5, False, ESC)],
    "level complete: a key the poll discards (q) leaves too": [(0, True, Q_KEY), (1, False, Q_KEY)],
    "level complete: a key released, not pressed, does nothing": [(1, False, Q_KEY), (5, False, ENTER)],
}


# M7 P3.4 -- the help screen and the main menu's HELP item (docs/gp-help.md). P10: the world through NEW GAME
HELP_SCRIPTS = {
    "help: h in the world opens it; h closes it back to the world": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, H_KEY), (9, False, H_KEY), (12, True, H_KEY), (13, False, H_KEY)],
    "help: from the world, esc closes it back to the world, not the menu": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, H_KEY), (9, False, H_KEY), (16, True, ESC), (17, False, ESC)],
    "help: down to HELP, enter opens it, esc back to the menu on HELP, up to NEW GAME": [
        (0, True, DOWN), (1, False, DOWN), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, W_KEY), (13, False, W_KEY),
        (16, True, ENTER), (17, False, ENTER)],
    "help: the main menu clamps at both ends (P9: EXIT is the last item)": [
        (0, True, UP), (1, False, UP), (4, True, S_KEY), (5, False, S_KEY),
        (8, True, DOWN), (9, False, DOWN), (12, True, DOWN), (13, False, DOWN),
        (16, True, UP), (17, False, UP), (20, True, W_KEY), (21, False, W_KEY),
        (24, True, W_KEY), (25, False, W_KEY)],
    "help: h on the main menu opens it, h closes it; esc on HELP is no rule without a game": [
        (0, True, H_KEY), (1, False, H_KEY), (4, True, H_KEY), (5, False, H_KEY),
        (8, True, ESC), (9, False, ESC), (12, True, H_KEY), (13, False, H_KEY)],
    "help: with a game, esc on HELP resumes the world": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, DOWN), (13, False, DOWN),
        (16, True, DOWN), (17, False, DOWN), (20, True, ESC), (21, False, ESC)],
    "help: h on HELP opens it too; up / down / enter do nothing on the help": [
        (0, True, DOWN), (1, False, DOWN), (4, True, H_KEY), (5, False, H_KEY),
        (8, True, UP), (9, False, UP), (10, True, DOWN), (11, False, DOWN),
        (12, True, ENTER), (13, False, ENTER), (20, True, H_KEY), (21, False, H_KEY)],
    "help: the skill screen ignores h; new game, then the world's help": [
        (0, True, ENTER), (1, False, ENTER), (4, True, H_KEY), (5, False, H_KEY),
        (8, True, ENTER), (9, False, ENTER), (12, True, H_KEY), (13, False, H_KEY),
        (16, True, ESC), (17, False, ESC)],
    "help: esc and h in one frame in the world: esc wins (the main menu, not the help)": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, True, H_KEY), (10, False, ESC), (11, False, H_KEY)],
    "help: new game from the help-opened menu still starts the skill": [
        (0, True, H_KEY), (1, False, H_KEY), (4, True, ESC), (5, False, ESC),
        (8, True, UP), (9, False, UP), (12, True, ENTER), (13, False, ENTER),
        (16, True, ENTER), (17, False, ENTER)],
}
LEVEL_DONE_HELP_SCRIPT = [(0, True, H_KEY), (1, False, H_KEY), (4, True, ENTER), (5, False, ENTER)]


# P10 (the owner's play-test, 2026-10-12: "Add menu resume when possible") -- RESUME, with a game in progress
RESUME_SCRIPTS = {
    "resume: down to NEW GAME, up back to RESUME, up clamps, enter resumes": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, DOWN), (13, False, DOWN),
        (16, True, UP), (17, False, UP), (20, True, W_KEY), (21, False, W_KEY),
        (24, True, ENTER), (25, False, ENTER)],
    "resume: h on RESUME opens the help, which closes to HELP; esc there resumes": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, H_KEY), (13, False, H_KEY),
        (16, True, ESC), (17, False, ESC), (20, True, ESC), (21, False, ESC)],
    "resume: the boot menu's up is clamped (no RESUME); the game's reaches it": [
        (0, True, UP), (1, False, UP), (4, True, ENTER), (5, False, ENTER),
        (8, True, ENTER), (9, False, ENTER), (12, True, ESC), (13, False, ESC),
        (16, True, DOWN), (17, False, DOWN), (20, True, UP), (21, False, UP)],
}


# P9 (the owner's play-test, 2026-10-10) -- the main menu's EXIT item: enter on it HALTS the program
_EXIT_SCRIPTS = {
    "exit: down, down, enter halts on frame 3 (nothing printed for it or after)": [
        (0, True, DOWN), (1, False, DOWN), (4, True, S_KEY), (5, False, S_KEY),
        (12, True, ENTER), (13, False, ENTER), (20, True, ESC), (21, False, ESC)],
    "exit: esc on EXIT is no rule without a game": [
        (0, True, DOWN), (1, False, DOWN), (4, True, DOWN), (5, False, DOWN),
        (8, True, ESC), (9, False, ESC), (12, True, ESC), (13, False, ESC)],
    "exit: with a game, esc on EXIT resumes the world; esc, the menu on RESUME": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, DOWN), (13, False, DOWN),
        (16, True, DOWN), (17, False, DOWN), (20, True, DOWN), (21, False, DOWN),
        (24, True, ESC), (25, False, ESC), (28, True, ESC), (29, False, ESC)],
    "exit: h on EXIT opens the help, which closes to HELP; up to NEW GAME": [
        (0, True, DOWN), (1, False, DOWN), (4, True, DOWN), (5, False, DOWN),
        (8, True, H_KEY), (9, False, H_KEY), (12, True, ESC), (13, False, ESC),
        (16, True, UP), (17, False, UP)],
    "exit: up from EXIT is HELP, enter there opens the help (no halt)": [
        (0, True, DOWN), (1, False, DOWN), (4, True, DOWN), (5, False, DOWN),
        (8, True, UP), (9, False, UP), (12, True, ENTER), (13, False, ENTER)],
    "exit: with a game, esc and enter in one frame on EXIT: esc wins": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ENTER), (5, False, ENTER),
        (8, True, ESC), (9, False, ESC), (12, True, DOWN), (13, False, DOWN),
        (16, True, DOWN), (17, False, DOWN), (20, True, DOWN), (21, False, DOWN),
        (24, True, ESC), (25, True, ENTER), (26, False, ESC), (27, False, ENTER)],
    "exit: without a game, esc and enter in one frame on EXIT: esc is no rule, enter halts": [
        (0, True, DOWN), (1, False, DOWN), (4, True, DOWN), (5, False, DOWN),
        (8, True, ESC), (9, True, ENTER), (10, False, ESC), (11, False, ENTER)],
}


def _past_map(script, tic):
    """M8: on a menu with MAP (between HELP and EXIT), one more DOWN before the down at `tic` (the one that reached
    EXIT from HELP), every later event a frame later -- the script then reaches EXIT where it did on a menu without"""
    if not AUTOMAP:
        return script
    return ([(t + POLLS if t >= tic else t, d, k) for t, d, k in script]
            + [(tic, True, DOWN), (tic + 1, False, DOWN)])


# the tic of each script's down that reaches EXIT from HELP (M8: MAP comes first)
_EXIT_DOWN = {"exit: down, down, enter halts on frame 3 (nothing printed for it or after)": 4,
              "exit: esc on EXIT is no rule without a game": 4,
              "exit: with a game, esc on EXIT resumes the world; esc, the menu on RESUME": 20,
              "exit: h on EXIT opens the help, which closes to HELP; up to NEW GAME": 4,
              "exit: up from EXIT is HELP, enter there opens the help (no halt)": 4,
              "exit: with a game, esc and enter in one frame on EXIT: esc wins": 20,
              "exit: without a game, esc and enter in one frame on EXIT: esc is no rule, enter halts": 4}
EXIT_SCRIPTS = {n: _past_map(sc, _EXIT_DOWN[n]) for n, sc in _EXIT_SCRIPTS.items()}
# M8: up from EXIT reaches MAP on a menu with it, HELP on one without
UP_FROM_EXIT = MAIN_MAP_SCR if AUTOMAP else MAIN_HELP_SCR


def _restart():
    return restart_lines(SPAWN, NDOORS, BINDS, POS, NSS, PER_SKILL, nlift=NLIFT)


@pytest.fixture(scope="module")
def shipped(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("skillmenu")
    return _assemble(tmp, "menu", menu_state_lines(_restart(), AUTOMAP), _restart())


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_menu_follows_the_rules(shipped, name):
    got, want = _run(shipped, SCRIPTS[name]), _expected(SCRIPTS[name])[0]
    assert got == want, _first_difference(name, got, want)


@pytest.fixture(scope="module")
def shipped_done(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("leveldone")
    return _assemble(tmp, "menu_done", menu_state_lines(_restart(), AUTOMAP), _restart(), scr0=LEVEL_DONE_SCR)


@pytest.fixture(scope="module")
def shipped_hold(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("leveldone_hold")
    return _assemble(tmp, "menu_hold", menu_state_lines(_restart(), AUTOMAP), _restart(), scr0=LEVEL_DONE_ENTER)


# P10: LEVEL COMPLETE as the exit opens it -- its hold's first code: eight frames whatever is pressed
HOLD_SCRIPTS = {
    "hold: every frame's key ignored, the screen after it": [
        (0, True, ENTER), (1, False, ENTER), (4, True, ESC), (5, False, ESC), (8, True, UP), (9, False, UP),
        (12, True, Q_KEY), (13, False, Q_KEY), (20, True, H_KEY), (21, False, H_KEY), (28, True, ENTER),
        (29, False, ENTER)],
}


@pytest.mark.parametrize("name", sorted(HOLD_SCRIPTS))
def test_the_level_complete_hold_follows_the_rules(shipped_hold, name):
    ev = HOLD_SCRIPTS[name]
    got, want = _run(shipped_hold, ev), _expected(ev, LEVEL_DONE_ENTER)[0]
    assert got == want, _first_difference(name, got, want)
    assert [ln[1] for ln in want[:8]] == ["e", "d", "c", "b", "a", "9", "8", "2"], want     # the countdown, keys or not


def test_a_level_complete_without_its_hold_is_caught(tmp_path):
    """R9 (P10): the hold's countdown jumping straight to the screen -- its keys then read -- must show"""
    lines = menu_state_lines(_restart(), AUTOMAP)
    bad_lines = _mutate_once(lines, "hex.dec 1, menu_scr", "hex.set 1, menu_scr, %d" % LEVEL_DONE_SCR)
    bad = _assemble(tmp_path, "nohold", bad_lines, _restart(), scr0=LEVEL_DONE_ENTER)
    ev = HOLD_SCRIPTS["hold: every frame's key ignored, the screen after it"]
    assert _run(bad, ev) != _expected(ev, LEVEL_DONE_ENTER)[0]


@pytest.mark.parametrize("name", sorted(LEVEL_DONE_SCRIPTS))
def test_the_level_complete_screen_follows_the_rules(shipped_done, name):
    ev = LEVEL_DONE_SCRIPTS[name]
    got, want = _run(shipped_done, ev), _expected(ev, LEVEL_DONE_SCR)[0]
    assert got == want, _first_difference(name, got, want)


@pytest.mark.parametrize("name", sorted(HELP_SCRIPTS))
def test_the_help_screen_follows_the_rules(shipped, name):
    """M7 P3.4: the help and the main menu's two items, the RUN lines against `menu_step`"""
    got, want = _run(shipped, HELP_SCRIPTS[name]), _expected(HELP_SCRIPTS[name])[0]
    assert got == want, _first_difference(name, got, want)


@pytest.mark.parametrize("name", sorted(EXIT_SCRIPTS))
def test_the_exit_item_follows_the_rules(shipped, name):
    """P9: the main menu's EXIT, the RUN lines against `menu_step` -- the halting script's output stops at the frame
    before the halt (the program never reaches its dump, nor the frames the script still has keys for)"""
    got, want = _run(shipped, EXIT_SCRIPTS[name]), _expected(EXIT_SCRIPTS[name])[0]
    assert got == want, _first_difference(name, got, want)


def test_the_exit_scripts_halt_once_and_reach_every_exit_move():
    """R9 against a vacuous EXIT script set: one script halts (and prints 3 frames, then nothing), the others pass
    through EXIT and leave it every way -- up to HELP, esc to the world, h to the help"""
    runs = {n: _expected(EXIT_SCRIPTS[n])[1] for n in EXIT_SCRIPTS}
    halted = sorted(n for n, r in runs.items() if r[-1]["scr"] == MENU_HALTED)
    assert halted == ["exit: down, down, enter halts on frame 3 (nothing printed for it or after)",
                      "exit: without a game, esc and enter in one frame on EXIT: esc is no rule, enter halts"], halted
    want = _expected(EXIT_SCRIPTS[halted[0]])[0]
    assert len(want) == 4 + AUTOMAP and want[-1] == "" and all(want[:-1]), want     # M8: the extra down
    steps = {((a["mode"], a["scr"]), (b["mode"], b["scr"])) for r in runs.values() for a, b in zip(r, r[1:])}
    assert ((1, MAIN_EXIT_SCR), (1, UP_FROM_EXIT)) in steps and ((1, MAIN_EXIT_SCR), (0, 0)) in steps
    assert ((1, MAIN_EXIT_SCR), (1, HELP_MENU_SCR)) in steps and ((1, MAIN_EXIT_SCR), (1, MENU_HALTED)) in steps


EXIT_MUTANTS = {
    "enter on EXIT does not halt": ("mn_exit: stl.loop", "mn_exit: ;mn_done"),
    "down from HELP stays clamped (no EXIT)": ("mn_q4:", "mn_q4: ;mn_done"),
    "up from EXIT goes to NEW GAME": ("mn_x3:", "mn_x3: hex.if0 1, ev_up, mn_done\nhex.zero 1, menu_scr\n;mn_done"),
    "h on EXIT halts": ("mn_x2:", "mn_x2: hex.if0 1, ev_help, mn_x3\n;mn_exit"),
}


@pytest.mark.parametrize("name", sorted(EXIT_MUTANTS))
def test_a_broken_exit_is_caught(tmp_path, name):
    """R9: each mutant of P9's lines, assembled through the same harness, must disagree with the mirror on some
    EXIT script"""
    lines = menu_state_lines(_restart(), AUTOMAP)
    old, new = EXIT_MUTANTS[name]
    bad_lines = _mutate(lines, old, new)
    bad = _assemble(tmp_path, "exitbad", bad_lines, _restart())
    caught = [n for n in EXIT_SCRIPTS if _run(bad, EXIT_SCRIPTS[n]) != _expected(EXIT_SCRIPTS[n])[0]]
    assert caught, "a menu where %s passed every EXIT script" % name


def test_level_complete_leaves_on_h_like_any_key(shipped_done):
    """P10: h is a key -- LEVEL COMPLETE leaves on it for the boot's menu (no game: g_live 0), whose enter then opens
    the skill screen (before P10 the screen ignored h)"""
    got, want = _run(shipped_done, LEVEL_DONE_HELP_SCRIPT), _expected(LEVEL_DONE_HELP_SCRIPT,
                                                                      LEVEL_DONE_SCR)[0]
    assert got == want, _first_difference("level complete leaves on h", got, want)
    assert [ln[:4] for ln in want[:2]] == ["1010", "1110"], want[:2]


@pytest.mark.parametrize("name", sorted(RESUME_SCRIPTS))
def test_the_resume_item_follows_the_rules(shipped, name):
    """P10: RESUME, the RUN lines against `menu_step`"""
    got, want = _run(shipped, RESUME_SCRIPTS[name]), _expected(RESUME_SCRIPTS[name])[0]
    assert got == want, _first_difference(name, got, want)


def test_the_resume_scripts_reach_every_resume_move():
    """R9 against a vacuous RESUME script set: the world opens the menu on RESUME; RESUME is left every way (down to
    NEW GAME, h to the help, enter to the world), NEW GAME's up reaches it, and the boot menu's up does not"""
    runs = {n: _expected(RESUME_SCRIPTS[n])[1] for n in RESUME_SCRIPTS}
    boot = {"mode": 1, "scr": 0}
    steps = {((a["mode"], a["scr"]), (b["mode"], b["scr"])) for r in runs.values() for a, b in zip([boot] + r, r)}
    R = (1, MAIN_RESUME_SCR)
    assert ((0, 0), R) in steps and (R, (1, 0)) in steps and ((1, 0), R) in steps
    assert (R, (1, HELP_MENU_SCR)) in steps and (R, (0, 0)) in steps and (R, R) in steps
    first = runs["resume: the boot menu's up is clamped (no RESUME); the game's reaches it"]
    assert (first[0]["scr"], first[0]["live"]) == (0, 0), "the boot menu's up moved"


LIVE_MUTANTS = {
    "NEW GAME does not start a game (g_live stays 0)": ("hex.set 1, g_live, 1", ";mn_done"),
    "the world opens the menu on NEW GAME": ("hex.if0 1, g_live, mn_done", ";mn_done"),
    "esc on NEW GAME resumes without a game": ("hex.if0 1, g_live, mn_m1", "// P10 mutant: no g_live test"),
    "up from NEW GAME reaches RESUME without a game": ("hex.if0 1, g_live, mn_m4", "// P10 mutant: no g_live test"),
    "esc on HELP resumes without a game": ("hex.if0 1, g_live, mn_q1", "// P10 mutant: no g_live test"),
    "esc on EXIT resumes without a game": ("hex.if0 1, g_live, mn_x1", "// P10 mutant: no g_live test"),
    "LEVEL COMPLETE leaves the game in progress": ("hex.zero 1, g_live", "hex.zero 1, menu_scr"),
    "LEVEL COMPLETE leaves on enter only": ("hex.if0 1, ev_any, mn_done", "hex.if0 1, ev_enter, mn_done"),
    "enter on RESUME opens the skill screen": ("mn_c1:", "mn_c1: hex.if0 1, ev_enter, mn_c2\n"
                                                         "hex.set 1, menu_scr, 1\n;mn_done"),
}


@pytest.mark.parametrize("name", sorted(LIVE_MUTANTS))
def test_a_broken_live_rule_is_caught(tmp_path, name):
    """R9: each P10 mutant -- of `g_live`'s three writes and its reads, RESUME's rules and the any-key exit --
    assembled through the same harness, must disagree with the mirror on some script"""
    lines = menu_state_lines(_restart(), AUTOMAP)
    old, new = LIVE_MUTANTS[name]
    bad_lines = _mutate(lines, old, new) if old in lines else _mutate_once(lines, old, new)
    pool = {**SCRIPTS, **RESUME_SCRIPTS, **HELP_SCRIPTS, **EXIT_SCRIPTS}
    bad = _assemble(tmp_path, "livebad", bad_lines, _restart())
    caught = [n for n in pool if _run(bad, pool[n]) != _expected(pool[n])[0]]
    bad_done = _assemble(tmp_path, "livebad_done", bad_lines, _restart(), scr0=LEVEL_DONE_SCR)
    caught += [n for n in LEVEL_DONE_SCRIPTS
               if _run(bad_done, LEVEL_DONE_SCRIPTS[n]) != _expected(LEVEL_DONE_SCRIPTS[n], LEVEL_DONE_SCR)[0]]
    assert caught, "a menu where %s passed every script" % name


def test_the_help_scripts_reach_every_new_state():
    """R9 against a vacuous script set: the help scripts pass through both help ids, the main menu
    on both items, the world and the skill screen, and close the help BOTH ways -- to the world from
    HELP_GAME_SCR and to the main menu on HELP from HELP_MENU_SCR"""
    runs = {n: _expected(HELP_SCRIPTS[n])[1] for n in HELP_SCRIPTS}
    seen = {(s["mode"], s["scr"]) for r in runs.values() for s in r}
    assert seen - ({(1, MAIN_MAP_SCR)} if AUTOMAP else set()) == {(0, 0), (1, 0), (1, 1), (1, MAIN_HELP_SCR), (1, HELP_MENU_SCR),
                    (1, HELP_GAME_SCR), (1, MAIN_EXIT_SCR), (1, MAIN_RESUME_SCR)}, seen   # P9: EXIT; P10: RESUME
    boot = {"mode": 1, "scr": 0}                    # every script starts on the main menu
    steps = {((a["mode"], a["scr"]), (b["mode"], b["scr"])) for r in runs.values()
             for a, b in zip([boot] + r, r)}
    assert ((1, HELP_GAME_SCR), (0, 0)) in steps and ((1, HELP_MENU_SCR), (1, MAIN_HELP_SCR)) in steps
    assert ((0, 0), (1, HELP_GAME_SCR)) in steps and ((1, 0), (1, HELP_MENU_SCR)) in steps
    assert ((1, MAIN_HELP_SCR), (1, HELP_MENU_SCR)) in steps and ((1, MAIN_HELP_SCR), (1, 0)) in steps
    assert ((1, 0), (1, MAIN_HELP_SCR)) in steps and ((1, MAIN_HELP_SCR), (0, 0)) in steps


def _mutate(lines, old, new):
    assert lines.count(old) == 1, old
    return [new if ln == old else ln for ln in lines]


def _mutate_once(lines, old, new):
    """`old` inside exactly ONE line (P10's mutants name a statement, not a whole line)"""
    hits = [i for i, ln in enumerate(lines) if old in ln]
    assert len(hits) == 1, (old, hits)
    return [ln.replace(old, new) if i == hits[0] else ln for i, ln in enumerate(lines)]


HELP_MUTANTS = {
    # the world's help closes to the main menu instead of the world
    "closing the world's help goes to the menu": ("mn_hgame:", "mn_hgame: ;mn_hmenu"),
    # h in the world does nothing
    "the world ignores h": ("mn_w2:", "mn_w2: ;mn_done"),
    # enter on HELP starts the skill screen (NEW GAME's action)
    "enter on HELP acts as NEW GAME": ("mn_q1:", "mn_q1: ;mn_m1"),
    # down on the main menu does not reach HELP
    "the main menu's down is dropped": ("mn_m3:", "mn_m3: ;mn_done"),
}


@pytest.mark.parametrize("name", sorted(HELP_MUTANTS))
def test_a_broken_help_is_caught(tmp_path, name):
    """R9: each mutant of the new state lines, assembled through the same harness, must disagree
    with the mirror on some help script"""
    lines = menu_state_lines(_restart(), AUTOMAP)
    bad_lines = _mutate(lines, *HELP_MUTANTS[name])
    bad = _assemble(tmp_path, "helpbad", bad_lines, _restart())
    caught = [n for n in HELP_SCRIPTS if _run(bad, HELP_SCRIPTS[n]) != _expected(HELP_SCRIPTS[n])[0]]
    assert caught, "a menu where %s passed every help script" % name


def test_a_level_complete_screen_that_ignores_any_key_is_caught(tmp_path):
    """R9 (P10): the screen's ANY-key way out dropped must show"""
    lines = menu_state_lines(_restart(), AUTOMAP)
    bad_lines = _mutate_once(lines, "hex.if0 1, ev_any, mn_done", ";mn_done")
    bad = _assemble(tmp_path, "lvbad", bad_lines, _restart(), scr0=LEVEL_DONE_SCR)
    name = "level complete: enter -> the main menu -> new game at medium"
    assert _run(bad, LEVEL_DONE_SCRIPTS[name]) != _expected(LEVEL_DONE_SCRIPTS[name], LEVEL_DONE_SCR)[0]


def test_the_scripts_reach_every_skill_and_every_screen():
    """R9 against a vacuous script set: every skill's WHOLE level start is some script's final state
    (reached from the dirty cells), the scripts pass through the world, the main menu and the skill
    screen, and some skill links two things -- or the per-skill link flips would never run"""
    runs = {n: _expected(SCRIPTS[n])[1] for n in SCRIPTS}
    for k in range(len(SKILLS)):
        want = level_start(k)
        assert any(all(r[-1][c] == v for c, v in want.items()) for r in runs.values()), (
            "skill %d's level start is never reached" % k)
    assert {(s["mode"], s["scr"]) for r in runs.values() for s in r} == {(0, 0), (1, 0), (1, 1),
                                                                         (1, MAIN_RESUME_SCR)}   # P10
    done = {n: _expected(LEVEL_DONE_SCRIPTS[n], LEVEL_DONE_SCR)[1] for n in LEVEL_DONE_SCRIPTS}
    assert {(s["mode"], s["scr"]) for r in done.values() for s in r} == {
        (1, LEVEL_DONE_SCR), (1, 0), (1, 1), (0, 0), (1, MAIN_HELP_SCR)}
    assert any(r[-1]["live"] == 0 and r[-1]["mode"] == 1 for r in done.values()), "no script left with g_live 0"
    assert any(any(nxt) for _head, nxt, _vis in PER_SKILL)
    assert any("thnext +" in ln for block in _restart()[1] for ln in block)
    # ... and esc from the world is taken: a frame in the world, then the main menu on esc
    for n in ("in the world, esc opens the main menu on RESUME; esc resumes",
              "after a new game, esc opens the main menu, not the skill screen"):
        modes = [(s["mode"], s["scr"]) for s in runs[n]]
        assert (0, 0) in modes and (1, MAIN_RESUME_SCR) in modes, (n, modes)


def test_a_broken_menu_is_caught(tmp_path):
    """R9: the same harness must say no to swapped up / down moves"""
    lines = menu_state_lines(_restart(), AUTOMAP)
    swapped = [l.replace("hex.dec 1, menu_sel", "@@").replace("hex.inc 1, menu_sel", "hex.dec 1, menu_sel")
               .replace("@@", "hex.inc 1, menu_sel") for l in lines]
    assert swapped != lines
    bad = _assemble(tmp_path, "swapped", swapped, _restart())
    name = "up to easy, up clamps; new game at easy"
    assert _run(bad, SCRIPTS[name]) != _expected(SCRIPTS[name])[0], "swapped moves passed"


def _drop(block, *needles):
    """`block` without its lines that name any of `needles` -- one group of the restart's writes"""
    return [ln for ln in block if not any(n in ln for n in needles)]


def _broken(name):
    """the restart block with one group of its writes dropped: (common, [each skill's block])"""
    common, skills = _restart()
    if name == "the lists are not zeroed":
        return _drop(common, "m1.zerobyte sshead"), skills
    if name == "the doors are not shut":
        return _drop(common, "dstate", "ddir", "dsub", "dwait"), skills
    if name == "the positions are not reset":
        return _drop(common, "thpos_rt"), skills
    if name == "the bindings are not reset":
        return _drop(common, "thss_rt"), skills
    if name == "the view's y and angle are not reset":
        return _drop(common, "viewy", "viewangle"), skills
    if name == "the door cells of P2a.1 are not reset":
        return _drop(common, "dreq", "pcard", "wfired"), skills
    if name == "the exit's cells are not reset":
        return _drop(common, "lvdone", "pusedn"), skills
    if name == "the movers are not reset":
        return _drop(common, "lstate", "ldir", "lsub", "lwait", "lreq", "fswitch"), skills
    if name == "the level time and the restart request are not reset":       # M7 P7
        return _drop(common, "lvtime", "g_rs"), skills
    if name == "the turn's held flag is not reset":                  # M7 P6+P7
        return _drop(common, "p_tnh"), skills
    if name == "no skill links its things":
        return common, [_drop(s, "thnext +") for s in skills]
    assert name == "no skill sets its flags", name
    return common, [_drop(s, "thvis +") for s in skills]


BROKEN = ["the lists are not zeroed", "the doors are not shut", "the positions are not reset",
          "the bindings are not reset", "the view's y and angle are not reset",
          "the door cells of P2a.1 are not reset", "the exit's cells are not reset",
          "the movers are not reset", "the level time and the restart request are not reset",
          "the turn's held flag is not reset",
          "no skill links its things", "no skill sets its flags"]


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_restart_is_caught(tmp_path, name):
    """R9: each group of the restart block's writes, dropped, must show on some script"""
    common, skills = _broken(name)
    good_common, good_skills = _restart()
    assert (common, skills) != (good_common, good_skills), "the control removed nothing"
    bad = _assemble(tmp_path, "broken", menu_state_lines((common, skills)), (common, skills))
    caught = [n for n in SCRIPTS if _run(bad, SCRIPTS[n]) != _expected(SCRIPTS[n])[0]]
    assert caught, "a restart block where %s passed every script" % name
