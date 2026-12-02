"""M7 P4.0 -- the game screen's weapon overlay and status bar, emitted as REAL fj (`doomfj.hudcode`) and presented by
the REAL device, against the oracle's picture (`doomfj.hud`). docs/gp-combat.md section 2.

Each frame of the program: a synthetic VIEW (84 rows of column records, some of them PARTIAL DITTOS, as the game
tier's renderer writes them), the frame's bar values set into the cells, then the game tier's tail -- the weapon
records and the bar's changed columns -- and the frame's 0xFF. A "menu" frame paints all 100 rows and sets
`hud_full`, as the menu producer does. Every presented frame must equal the oracle's composition of the same view and
values. The device keeps rows nobody writes, so a slot the fj forgets to redraw shows its OLD digit: the script
changes every slot at least once and covers the redraw after a menu.

R9: three mutants of the real emitted text, each caught at the frame stated in advance --
  * slot 0's change test inverted (redrawn only when it did NOT change): its boot draw is skipped -> frame 0
  * the full redraw leaves the shadows alone: after the menu the slots are not redrawn  -> frame 6, the first world
    frame after the menu (frame 5 is the menu itself)
  * the bar's KEEP stops one row short: the bar's first run paints the view's last row  -> frame 0
"""
from pathlib import Path

import flipjump as fj
import pytest
from flipjump.interpreter.io_devices.ScreenIO import InMemoryScreen

from doomfj import hud, hudcode
from doomfj import screenwire as SW
from doomfj.config import GAME_CFG
from doomfj.harness import W
from doomfj.wad import WadFile

ROOT = Path(__file__).resolve().parents[2]
SRC = []
VH, H, WIDTH = GAME_CFG.VIEW_H, GAME_CFG.H, GAME_CFG.W
MENU_COLOUR = 77

# the bar values per frame: None = a MENU frame (all 100 rows, sets hud_full)
SCRIPT = [
    dict(hudcode.LEVEL_START),                                                             # 0: boot (hud_full)
    dict(hudcode.LEVEL_START),                                                             # 1: nothing changed
    # P9: `owned` is DOOM's six ARMS digits 2..7 (hud.arms_owned)
    dict(ammo=8, health=57, armor=0, owned=(True, True, False, True, False, False), blue=True),   # 2: every kind changes
    dict(ammo=0, health=100, armor=200, owned=(True,) * 6, blue=True),                            # 3
    dict(ammo=None, health=5, armor=7, owned=(True, False, False, False, False, False), blue=False),  # 4: no ammo, no card
    None,                                                                                          # 5: a menu frame
    dict(ammo=None, health=5, armor=7, owned=(True, False, False, False, False, False), blue=False),  # 6: the bar again
    dict(ammo=123, health=0, armor=99, owned=(False, False, True, False, True, True), blue=True),     # 7
]


class _Screen(InMemoryScreen):
    def read_bit(self):
        from flipjump.utils.exceptions import IOReadOnEOF
        raise IOReadOnEOF("no input")


def _view_column(f, x):
    """frame f's synthetic view column x: (records, pixels) -- a 3-run column, or a partial ditto of x - 1"""
    if x % 7 == 3:
        return [x, 0xFD, VH, 0xFF], None
    a, b = 10 + (x * 3 + f) % 40, 50 + (x + 5 * f) % 30
    cols = [(a, (x + f) % 256), (b, (2 * x + 1) % 256), (VH, (3 * x + f + 7) % 256)]
    out, px, y = [x], [], 0
    for y2, c in cols:
        out += [y2, c]
        px += [c] * (y2 - y)
        y = y2
    return out + [0xFF], px


def _program(mutate=None):
    art = WadFile.from_path(str(ROOT / "assets" / "freedoom1.wad"))
    colours = hud.bar_colours(bytes(b for rgb in art.playpal(0) for b in rgb))
    overlay = hud.psprite_columns(art.get_data(hudcode.READY_WEAPON))
    row = art.colormap()[0]
    tail = hudcode.hud_tail_lines(colours, overlay, row, view_rows=VH)
    text = "\n".join(tail)
    if mutate is not None:
        text = mutate(text)
    start = hudcode.slot_codes(hud.slot_values(**hudcode.LEVEL_START))
    lines = ["stl.startup_and_init_all", "stl.screen.init_screen W, H, 8", ";frames", *hudcode.hud_decls(start),
             "pcard: hex.vec 1", "hud_ret: hex.vec w/4",
             "hud_tail_leaf:", text, "stl.fret hud_ret",
             "frames:"]
    for f, vals in enumerate(SCRIPT):
        lines.append("stl.screen.draw_collines_header")
        if vals is None:
            for x in range(WIDTH):
                lines += [f"stl.output_char {x}", f"stl.output_char {H}", f"stl.output_char {MENU_COLOUR}",
                          "stl.output_char 0xFF"]
            lines += ["hex.set 1, hud_full, 1", "stl.screen.end_frame W, 0"]
            continue
        for x in range(WIDTH):
            rec, _px = _view_column(f, x)
            lines += [f"stl.output_char {b}" for b in rec]
        codes = hudcode.slot_codes(hud.slot_values(**vals))
        lines += [f"hex.set {len(codes)}, hud_v, {sum(c << (4 * i) for i, c in enumerate(codes))}",
                  f"hex.set 1, pcard, {int(vals['blue'])}",
                  "stl.fcall hud_tail_leaf, hud_ret", "stl.screen.end_frame W, 0"]
    lines.append("stl.loop")
    return "\n".join(lines) + "\n", colours, overlay, row


def _expected(colours, overlay, row):
    """the oracle's picture per frame (the device keeps rows nobody writes, and so does this)"""
    screen = [0] * (WIDTH * H)
    frames = []
    for f, vals in enumerate(SCRIPT):
        if vals is None:
            screen = [MENU_COLOUR] * (WIDTH * H)
            frames.append(list(screen))
            continue
        for x in range(WIDTH):
            _rec, px = _view_column(f, x)
            for y in range(VH):
                screen[y * WIDTH + x] = screen[y * WIDTH + x - 1] if px is None else px[y]
        for x, runs in overlay.items():
            for y0, y1, texel in runs:
                for y in range(y0, y1):
                    screen[y * WIDTH + x] = row[texel]
        bar = hud.bar_pixels(colours, **vals)
        for y in range(hud.BAR_ROWS):
            for x in range(WIDTH):
                screen[(VH + y) * WIDTH + x] = bar[y][x]
        frames.append(list(screen))
    return frames


def _run(tmp_path, name, mutate=None):
    text, colours, overlay, row = _program(mutate)
    src = tmp_path / (name + ".fj")
    src.write_text(text, encoding="utf-8")
    out = tmp_path / (name + ".fjm")
    consts = GAME_CFG.emit_fj_consts(tmp_path / "fj_consts.fj")
    fj.assemble([consts.resolve(), *[p.resolve() for p in SRC], src.resolve()], out, memory_width=W,
                show_progress=False)
    frames = []

    class Rec(_Screen):
        def _present(self):
            super()._present()
            frames.append(list(self.pixel_indices))
    screen = Rec()
    fj.run(out, io_device=screen, show_progress=False, print_termination=False)
    return frames, _expected(colours, overlay, row)


def _first_bad(frames, want):
    assert len(frames) == len(want), "presented %d frames, the script has %d" % (len(frames), len(want))
    return next((f for f, (a, b) in enumerate(zip(frames, want)) if a != b), None)


def test_every_frame_is_the_oracle_picture(tmp_path):
    frames, want = _run(tmp_path, "hud")
    bad = _first_bad(frames, want)
    assert bad is None, "frame %d differs from the oracle's screen" % bad


@pytest.mark.parametrize("name, mutate, frame", [
    ("inverted", lambda t: t.replace("hex.cmp 1, hud_v + 0*dw, hud_s + 0*dw, hud_d0, hud_n0, hud_d0",
                                     "hex.cmp 1, hud_v + 0*dw, hud_s + 0*dw, hud_n0, hud_d0, hud_n0"), 0),
    ("noinval", lambda t: t.replace("hex.set %d, hud_s, " % len(hud.bar_slots()), "hex.xor_by %d, hud_s, 0 // " %
                                    len(hud.bar_slots()), 1), 6),
    ("keepshort", lambda t: t.replace("stl.output_char %d\nstl.output_char %d\n" % (SW.KEEP, VH),
                                      "stl.output_char %d\nstl.output_char %d\n" % (SW.KEEP, VH - 1)), 0),
])
def test_the_checks_catch_a_broken_tail(tmp_path, name, mutate, frame):
    text, *_ = _program()
    assert mutate(text) != text, "the mutant %s changed nothing -- its pattern no longer matches the emitter" % name
    frames, want = _run(tmp_path, name, mutate)
    assert _first_bad(frames, want) == frame


# ---- M7 P4.1: the overlay chosen per frame -- the weapon frame `wp_frm`, the flash frame `fl_frm` over it ----------
# P9: the launcher's frames 15 / 16 (MISGA0 / MISGB0: wp_frm's high nibble 1) with its flashes 4..7 (MISFA0..D0)
# P10: the chaingun's frames 17 / 18 (CHGGA0 / CHGGB0) with its flashes 8 / 9 (CHGFA0 / CHGFB0)
PSPRITES = [(0, 0), (1, 1), (4, 0), (5, 2), (5, 3), (7, 0), (13, 0), (2, 1),
            (15, 0), (16, 4), (16, 5), (16, 7), (15, 6),
            (17, 0), (17, 8), (18, 9), (0, 0)]                                       # (wp_frm, fl_frm) per frame


def _psprite_program(mutate=None):
    from doomfj import weaponcode as WC
    art = WadFile.from_path(str(ROOT / "assets" / "freedoom1.wad"))
    colours = hud.bar_colours(bytes(b for rgb in art.playpal(0) for b in rgb))
    cols = lambda lump: hud.psprite_columns(art.get_data(lump))      # noqa: E731
    weapons, flashes = [cols(l) for l in WC.overlay_frames()], [cols(l) for l in WC.flash_frames()]
    row = art.colormap()[0]
    text = "\n".join(hudcode.hud_tail_lines(colours, (weapons, flashes), row, view_rows=VH))
    if mutate is not None:
        text = mutate(text)
    start = hudcode.slot_codes(hud.slot_values(**hudcode.LEVEL_START))
    lines = ["stl.startup_and_init_all", "stl.screen.init_screen W, H, 8", ";frames", *hudcode.hud_decls(start),
             "pcard: hex.vec 1", "hud_ret: hex.vec w/4", "wp_frm: hex.vec 2", "fl_frm: hex.vec 1",
             "hud_tail_leaf:", text, "stl.fret hud_ret", "frames:"]
    for f, (wf, ff) in enumerate(PSPRITES):
        lines.append("stl.screen.draw_collines_header")
        for x in range(WIDTH):
            rec, _px = _view_column(f, x)
            lines += [f"stl.output_char {b}" for b in rec]
        lines += [f"hex.set 2, wp_frm, {wf}", f"hex.set 1, fl_frm, {ff}",
                  "stl.fcall hud_tail_leaf, hud_ret", "stl.screen.end_frame W, 0"]
    lines.append("stl.loop")
    return "\n".join(lines) + "\n", colours, weapons, flashes, row


def _psprite_expected(colours, weapons, flashes, row):
    screen, frames = [0] * (WIDTH * H), []
    bar = hud.bar_pixels(colours, **hudcode.LEVEL_START)
    for f, (wf, ff) in enumerate(PSPRITES):
        for x in range(WIDTH):
            _rec, px = _view_column(f, x)
            for y in range(VH):
                screen[y * WIDTH + x] = screen[y * WIDTH + x - 1] if px is None else px[y]
        for ov in [weapons[wf]] + ([flashes[ff - 1]] if ff else []):
            for x, runs in ov.items():
                for y0, y1, texel in runs:
                    for y in range(y0, y1):
                        screen[y * WIDTH + x] = row[texel]
        for y in range(hud.BAR_ROWS):
            for x in range(WIDTH):
                screen[(VH + y) * WIDTH + x] = bar[y][x]
        frames.append(list(screen))
    return frames


def _psprite_run(tmp_path, name, mutate=None):
    text, colours, weapons, flashes, row = _psprite_program(mutate)
    src = tmp_path / (name + ".fj")
    src.write_text(text, encoding="utf-8")
    out = tmp_path / (name + ".fjm")
    consts = GAME_CFG.emit_fj_consts(tmp_path / "fj_consts.fj")
    fj.assemble([consts.resolve(), *[p.resolve() for p in SRC], src.resolve()], out, memory_width=W,
                show_progress=False)
    frames = []

    class Rec(_Screen):
        def _present(self):
            super()._present()
            frames.append(list(self.pixel_indices))
    fj.run(out, io_device=Rec(), show_progress=False, print_termination=False)
    return frames, _psprite_expected(colours, weapons, flashes, row)


def test_every_psprite_frame_is_the_oracle_picture(tmp_path):
    frames, want = _psprite_run(tmp_path, "psp")
    bad = _first_bad(frames, want)
    assert bad is None, "frame %d differs: weapon frame / flash %s" % (bad, PSPRITES[bad])


def test_the_control_a_flash_drawn_under_the_weapon(tmp_path):
    """R9: the psprites in the wrong order (the flash's records first) part at the first frame whose flash overlaps
    its weapon frame in another colour"""
    def swap(t):
        i, j = t.index("hex.if_flags wp_frm"), t.index("hex.if_flags fl_frm")
        k = t.index("hff_end:") + len("hff_end:")
        w_end = t.index("hwf_end:") + len("hwf_end:")
        return t[:i] + t[j:k] + "\n" + t[i:w_end] + t[k:]
    frames, want = _psprite_run(tmp_path, "pspswap", swap)
    # the first frame where the order can show: its flash covers weapon pixels in another colour
    _t, _c, weapons, flashes, row = _psprite_program()

    def px(ov):
        return {(x, y): row[t] for x, runs in ov.items() for y0, y1, t in runs for y in range(y0, y1)}
    first = next(f for f, (wf, ff) in enumerate(PSPRITES)
                 if ff and any(px(weapons[wf]).get(k, c) != c for k, c in px(flashes[ff - 1]).items()))
    assert _first_bad(frames, want) == first


def test_the_launcher_frames_are_the_two_nibble_ones():
    """P9: the weapon psprite's frames grew to 17 with the launcher's MISGA0 / MISGB0 -- `wp_frm` is two nibbles, the
    flash's MISFA0..D0 are fl_frm 4..7 -- and PSPRITES draws both launcher frames and every launcher flash.
    P10: and to 19 with the chaingun's CHGGA0 / CHGGB0 (17 / 18), its flashes CHGFA0 / CHGFB0 fl_frm 8 / 9 -- drawn
    too, each over its own weapon frame"""
    from doomfj import weaponcode as WC
    fr, fl = WC.overlay_frames(), WC.flash_frames()
    assert len(fr) == 19 and fr[15:17] == ["MISGA0", "MISGB0"] and WC.FRAME_NIBBLES == 2
    assert fl[3:7] == ["MISFA0", "MISFB0", "MISFC0", "MISFD0"]
    assert {wf for wf, _f in PSPRITES} >= {15, 16} and {ff for _w, ff in PSPRITES} >= {4, 5, 6, 7}
    assert fr[17:] == ["CHGGA0", "CHGGB0"] and fl[7:] == ["CHGFA0", "CHGFB0"]
    assert {(17, 8), (18, 9)} <= set(PSPRITES)
