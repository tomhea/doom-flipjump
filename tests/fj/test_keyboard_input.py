"""M5 — `kb.poll` (src/fj/input.fj) against the flipjump keyboard device, with no renderer.

The standalone `.fjm` has no host to hand it the player's state, so it learns about the player from
the keyboard device: one input hex per poll, a keycode byte on an event, and four PERSISTENT flag
cells that hold "this key is held". Everything that can go wrong there is checkable in a program
that assembles in seconds, so none of it has to be debugged inside a 60-minute renderer build.

The two failure modes worth naming:
  * a poll that reads the status hex but not the keycode byte leaves every LATER poll reading a
    byte out of phase -- the whole input stream desynchronises after one unrecognised key;
  * a flag driven by the frame rather than by the transition makes holding a key take one step and
    then stop.
Both show up as a wrong digit line here.

The expected flags come from a plain-Python mirror of the device's own contract (one event per
tic, due when tic >= event.tic), NOT from the program -- so this compares two independent things.

M7 P1.5: the poll no longer toggles the menu's `mode`; it records the menu's EVENTS -- enter, esc,
and the down edges of forward and back as up / down -- which the caller zeroes before a frame's
polls. The printed line is the four held flags, then the four events of that frame.

M7 P3.4: 'e' is a second USE key (space's held flag) and 'h' the HELP event (docs/gp-help.md); the
line now prints the use flag after the four and the help event after the four events. And the help
screen lists ONLY keys that work: every key it names must do something here, and every key this
macro binds must be on it (`test_the_help_screen_lists_exactly_the_keys_that_work`).

P9 (the owner's play-test, 2026-10-10): the PRESS LATCH. A key's down edge also sets its nibble of the `now` vector
(doomfj.keyboard.HELD_KEYS' order), which the caller zeroes before a frame's polls -- so a tap whose down and up both
land in one frame is no longer invisible. The printed line ends with the twelve latch digits ("pressed during this
frame's polls"); the OR with the held flags, and what the frame does with it, is tests/fj/test_key_latch.py's.
"""
from pathlib import Path

import flipjump as fj
import pytest
from flipjump.interpreter.io_devices.FixedIO import FixedIO
from flipjump.interpreter.io_devices.KeyboardIO import KeyboardIO, KeyEvent, ScriptedKeyEventSource

from doomfj.config import Config
from doomfj import keyboard as KB
from doomfj.harness import W
from doomfj.keyboard import HELD_KEYS
from doomfj.menu import HELP_KEYCODES, MENU_KEYS, help_key_names

SRC = [Path("src/fj") / "input.fj"]
CFG = Config()

POLLS = 8          # polls per "frame", the same unroll the emitter uses
FRAMES = 6
KEYS = ("f", "b", "l", "r", "u", "sl", "sr", "fi", "w1", "w2", "w3", "w4", "w5")   # M7 P4.1; P9: '5' 
EVENTS = ("E", "X", "U", "D", "H")  # the menu's events: enter, esc, up (forward), down (back), help
assert KEYS == HELD_KEYS, "the latch's nibble order is the held flags' order (doomfj.keyboard)"
DIGITS = len(KEYS) + len(EVENTS) + len(KEYS)      # held flags, events, P9's press latch

# keycode -> which flag, mirroring the macro's own comment table. M7 P3.4: space and 'e' are USE. M7 P4.1 (the owner's
# key map): A / D and ',' / '.' STRAFE, only the arrows turn, ctrl fires, '1'..'4' are the weapon keys.
BINDING = {0x77: "f", KB.KC_UP: "f", 0x73: "b", KB.KC_DOWN: "b", KB.KC_LEFT: "l", KB.KC_RIGHT: "r", 0x20: "u", 0x65: "u",
           0x61: "sl", 0x2C: "sl", 0x64: "sr", 0x2E: "sr", KB.KC_LCTRL: "fi", KB.KC_RCTRL: "fi",
           0x31: "w1", 0x32: "w2", 0x33: "w3", 0x34: "w4", 0x35: "w5"}          # P9: '5', the launcher
# keycode -> the event its DOWN edge records (enter, esc, and M7 P3.4's help)
EVENT_KEYS = {0x0D: "E", 0x1B: "X", 0x68: "H"}


def _program() -> str:
    lines = ["stl.startup_and_init_all"]
    for _ in range(FRAMES):
        lines += [f"hex.zero 1, {e}" for e in ("kent", "kesc", "kup", "kdn", "khelp", "kany")]   # P10: kany
        lines.append(f"hex.zero {len(KEYS)}, know")                  # P9: the press latch, zeroed like the events
        lines.append(f"rep({POLLS}, i) kb.poll kstat, kcode, kfwd, kback, kleft, kright, kuse, "
                     "ksl, ksr, kfi, kw1, kw2, kw3, kw4, kw5, know, kent, kesc, kup, kdn, khelp, kany, bad")
        lines += [f"hex.print_as_digit k{name}, 0" for name in
                  ("fwd", "back", "left", "right", "use", "sl", "sr", "fi", "w1", "w2", "w3", "w4", "w5",
                   "ent", "esc", "up", "dn", "help")]
        lines += [f"hex.print_as_digit know + {i}*dw, 0" for i in range(len(KEYS))]
        lines.append("stl.output 10")
    lines += ["stl.loop",
              # the halt a non-keyboard input stream gets -- '!' so a rejected run is visible
              "bad:", "stl.output_char 0x21", "stl.loop",
              "kstat: hex.vec 1", "kcode: hex.vec 2",
              "kent: hex.vec 1", "kesc: hex.vec 1", "kup: hex.vec 1", "kdn: hex.vec 1",
              "khelp: hex.vec 1",                     # M7 P3.4
              "kany: hex.vec 1",                      # P10: any key's down edge
              "kfwd: hex.vec 1", "kback: hex.vec 1", "kleft: hex.vec 1", "kright: hex.vec 1",
              # M2-R4: the USE key (space, 0x20) is a held flag like the four above
              "kuse: hex.vec 1",
              # M7 P4.1: strafe, fire, the number keys
              "ksl: hex.vec 1", "ksr: hex.vec 1", "kfi: hex.vec 1",
              "kw1: hex.vec 1", "kw2: hex.vec 1", "kw3: hex.vec 1", "kw4: hex.vec 1",
              "kw5: hex.vec 1",                       # P9: '5', the launcher
              f"know: hex.vec {len(KEYS)}"]                 # P9
    return "\n".join(lines) + "\n"


@pytest.fixture(scope="module")
def kb_fjm(tmp_path_factory) -> Path:
    tmp = tmp_path_factory.mktemp("kb")
    src = tmp / "kb.fj"
    src.write_text(_program(), encoding="utf-8")
    out = tmp / "kb.fjm"
    fj.assemble([*[p.resolve() for p in SRC], src.resolve()], out, memory_width=W,
                show_progress=False)
    return out


def _run(fjm: Path, events) -> list:
    """run the program on a scripted key script; returns one "fblr" string per frame."""
    io = KeyboardIO(ScriptedKeyEventSource([KeyEvent(*e) for e in events]))
    fj.run(fjm, io_device=io, show_progress=False, print_termination=False)
    text = io.get_output(allow_incomplete_output=True).decode("ascii")
    return text.split("\n")[:FRAMES]


def _expected(events, binding=None, event_keys=None, latch=True) -> list:
    """the same thing in plain python, from the DEVICE's contract: at most one event per tic, due
    once the tic clock reaches it; the program prints its flags after every POLLS polls. P9: and
    which held keys went DOWN during the frame's polls (`latch=False`: the pre-P9 poll, the control)."""
    binding = BINDING if binding is None else binding
    event_keys = EVENT_KEYS if event_keys is None else event_keys
    pending = sorted((KeyEvent(*e) for e in events), key=lambda e: e.tic)
    held = {name: 0 for name in KEYS}
    ev = {name: 0 for name in EVENTS}
    pressed = {name: 0 for name in KEYS}
    out, index = [], 0
    for tic in range(FRAMES * POLLS):
        if tic % POLLS == 0:
            ev = {name: 0 for name in EVENTS}      # zeroed before each frame's polls
            pressed = {name: 0 for name in KEYS}   # P9: ...and so is the latch
        if index < len(pending) and pending[index].tic <= tic:
            event = pending[index]
            index += 1
            if event.keycode in event_keys:        # enter / esc / help: events, DOWN edge only
                if event.is_down:
                    ev[event_keys[event.keycode]] = 1
            else:
                name = binding.get(event.keycode)
                if name is not None:
                    held[name] = 1 if event.is_down else 0
                    if event.is_down and latch:
                        pressed[name] = 1                     # P9: pressed during this frame
                    if event.is_down and name in ("f", "b"):   # forward / back are up / down too
                        ev["U" if name == "f" else "D"] = 1
        if tic % POLLS == POLLS - 1:
            out.append("".join(str(held[name]) for name in KEYS)
                       + "".join(str(ev[name]) for name in EVENTS)
                       + "".join(str(pressed[name]) for name in KEYS))
    return out


SCRIPTS = {
    "nothing at all": [],
    "hold w across frames": [(0, True, 0x77)],
    "press and release w": [(0, True, 0x77), (10, False, 0x77)],
    "every key down, then up": [(0, True, 0x77), (1, True, 0x73), (2, True, KB.KC_LEFT),
                                (3, True, KB.KC_RIGHT), (16, False, 0x77), (17, False, 0x73),
                                (18, False, KB.KC_LEFT), (19, False, KB.KC_RIGHT)],
    "the arrows bind the same": [(0, True, KB.KC_UP), (1, True, KB.KC_LEFT), (12, False, KB.KC_UP),
                                 (13, False, KB.KC_LEFT)],
    # M7 P4.1: the owner's key map -- A / D strafe (not turn), ',' / '.' strafe too, ctrl fires, 1..4 are held
    "a and d strafe, the arrows turn": [(0, True, 0x61), (1, True, KB.KC_RIGHT), (9, False, 0x61), (10, True, 0x64),
                                        (17, False, 0x64), (18, False, KB.KC_RIGHT), (19, True, KB.KC_LEFT), (25, False, KB.KC_LEFT)],
    "comma and period strafe like a and d": [(0, True, 0x2C), (9, False, 0x2C), (10, True, 0x2E), (20, False, 0x2E)],
    "ctrl holds fire": [(0, True, KB.KC_LCTRL), (17, False, KB.KC_LCTRL)],
    # P9: '5' (0x35), the rocket launcher, is held like 1..4 -- after 4 in the 0x3_ row
    "5 is held like the other number keys": [(0, True, 0x35), (1, True, 0x34), (9, False, 0x35), (10, True, 0x35),
                                             (18, False, 0x34), (27, False, 0x35)],
    "the number keys are held": [(0, True, 0x31), (1, True, 0x32), (9, False, 0x31), (10, True, 0x33),
                                 (11, True, 0x34), (18, False, 0x32), (19, False, 0x33), (27, False, 0x34)],
    # the 0x3_ row's unbound digits and the 0x8_ row's shift / alt / gui (left and right) are read and discarded, in
    # phase -- the 0x8_ row binds only the two ctrls
    "the unbound digits, shift, alt and gui are discarded": [(0, True, 0x30), (1, True, 0x36), (2, True, KB.KC_LSHIFT),
                                                             (3, True, KB.KC_LALT), (4, True, 0x39), (5, True, 0x2D),
                                                             (6, True, KB.KC_RSHIFT), (7, True, KB.KC_RALT),
                                                             (8, True, KB.KC_LGUI), (9, True, KB.KC_RGUI),
                                                             (10, True, 0x31), (16, False, 0x31)],
    # the 0xD_ row binds only the four arrows: Insert (0xD1), Delete (0xD4), Num Lock (0xDB), keypad / (0xDC) and the
    # 0xE_ row's keypad keys and 0xC_ row's F-keys are read and discarded, in phase
    "the arrows' row and its neighbours are discarded": [(0, True, 0xD1), (1, True, 0xD4), (2, True, 0xDB),
                                                         (3, True, 0xDC), (4, True, 0xE1), (5, True, 0xC2),
                                                         (6, True, 0xD6), (7, True, KB.KC_UP), (14, False, KB.KC_UP)],
    "right ctrl holds fire like left ctrl": [(0, True, KB.KC_RCTRL), (9, False, KB.KC_RCTRL), (10, True, KB.KC_LCTRL),
                                             (11, True, KB.KC_RCTRL), (12, False, KB.KC_LCTRL),
                                             (20, False, KB.KC_RCTRL)],
    # THE PHASE TEST: unrecognised keycodes between real ones. If a poll ever skipped the keycode
    # byte, every event after the first junk key would be read out of phase and the flags would be
    # garbage from there on.
    "junk keys between real ones": [(0, True, 0x71), (1, True, 0x77), (2, True, 0x2F),
                                    (3, True, 0x64), (9, False, 0x5B), (10, False, 0x77),
                                    (20, True, 0xFF), (21, True, 0x73)],
    "a key held down twice never sticks off": [(0, True, 0x77), (1, True, 0x77),
                                               (9, False, 0x77)],
    # M3 / M7 P1.5: the menu's events. Enter and esc are recorded on the DOWN edge only -- acting
    # on both edges would act twice -- and only in the frame whose polls saw them.
    "enter is an event on its down edge only": [(0, True, 0x0D), (1, False, 0x0D)],
    "enter twice, two frames' events": [(0, True, 0x0D), (1, False, 0x0D),
                                        (8, True, 0x0D), (9, False, 0x0D)],
    "esc is its own event": [(0, True, 0x1B), (1, False, 0x1B)],
    # ... and an event is a FLAG, so a press and release inside ONE frame cannot tell the down edge
    # from the up edge: acting on both, or only on the up, sets the same flag. These hold the key
    # ACROSS a frame boundary -- down in one frame, up in the next -- and the second frame must have
    # no event (the P1.5 review: no script did this).
    "enter held across frames: no event on its up edge": [(0, True, 0x0D), (9, False, 0x0D)],
    "esc held across frames: no event on its up edge": [(0, True, 0x1B), (9, False, 0x1B)],
    "the menu's events do not disturb the keys": [(0, True, 0x77), (1, True, 0x0D),
                                                  (2, False, 0x0D), (16, False, 0x77)],
    "forward and back are the menu's up and down": [(0, True, KB.KC_UP), (1, False, KB.KC_UP),
                                                    (9, True, 0x73), (10, False, 0x73)],
    # M7 P3.4: 'e' is a second use key -- the SAME held flag as space -- and 'h' the help event
    "space holds use": [(0, True, 0x20), (12, False, 0x20)],
    "e holds use like space": [(0, True, 0x65), (12, False, 0x65)],
    "space and e share one flag": [(0, True, 0x20), (9, False, 0x20), (10, True, 0x65),
                                   (20, False, 0x65)],
    "h is an event on its down edge only": [(0, True, 0x68), (1, False, 0x68)],
    "h held across frames: no event on its up edge": [(0, True, 0x68), (9, False, 0x68)],
    "h does not disturb the held keys": [(0, True, 0x77), (1, True, 0x68), (2, False, 0x68),
                                         (3, True, 0x65), (16, False, 0x77), (17, False, 0x65)],
    # the 0x6_ row's other keys are NOT bound: 'b' 'c' 'f' 'g' 'i' between a, d, e and h, read
    # and discarded -- and the stream stays in phase after them
    "the 0x6_ row's unbound keys are discarded": [(0, True, 0x62), (1, True, 0x66), (2, True, 0x67),
                                                  (3, True, 0x69), (4, True, 0x63), (5, True, 0x68),
                                                  (6, True, 0x61), (9, False, 0x61)],
    # P9: THE PRESS LATCH -- a tap inside one frame's polls leaves the held flag where it was and sets the latch
    "a tap of fire inside one frame latches it": [(0, True, KB.KC_LCTRL), (1, False, KB.KC_LCTRL)],
    "a tap of every held key inside one frame each": [
        (POLLS * (k // 3) + (k % 3) * 2, d, c) for k, c in enumerate((0x77, 0x73, KB.KC_LEFT, KB.KC_RIGHT, 0x20, 0x61, 0x64, KB.KC_LCTRL,
                                                                  0x31, 0x32, 0x33, 0x34, 0x35))
        for d in (True, False)],
    "a release with no press in its frame latches nothing": [(0, True, 0x32), (9, False, 0x32)],
    "press, release, press inside one frame: held and latched": [(0, True, 0x31), (1, False, 0x31),
                                                                 (2, True, 0x31), (12, False, 0x31)],
    "a tap spilling into the next frame latches there": [(0, True, 0x61), (0, True, 0x64), (0, True, 0x2C),
                                                         (0, True, 0x2E), (0, True, 0x20), (0, True, 0x65),
                                                         (0, True, KB.KC_LCTRL), (0, True, 0x34), (0, True, 0x33),
                                                         (0, False, 0x33)],
}


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_flags_track_the_key_script(kb_fjm, name):
    events = SCRIPTS[name]
    assert _run(kb_fjm, events) == _expected(events)


def test_a_non_keyboard_input_stream_halts_at_bad(kb_fjm):
    """The status alphabet is {0x0, 0x8, 0x9}. Anything else means the program is not reading a
    keyboard -- a piped file, or the wrong --io mode -- and it must halt loudly rather than render
    from garbage. This is also what keeps `bad:` referenced in a build that has no wire, and what
    lets `build_wall_renderer`'s R0 gate keep halting the program with a junk byte."""
    io = FixedIO(bytes([0x71, 0x0A]))                     # 'q' = 0x71: the first status hex is 0x1
    fj.run(kb_fjm, io_device=io, show_progress=False, print_termination=False)
    assert io.get_output(allow_incomplete_output=True) == b"!"


def test_the_mirror_is_not_vacuous():
    """R9 — a check whose two sides are both "all zeros" proves nothing. At least one script must
    drive every flag both up and down."""
    slots = KEYS + EVENTS + tuple("now_" + k for k in KEYS)
    seen_high = {name: False for name in slots}
    for events in SCRIPTS.values():
        for frame in _expected(events):
            for name, digit in zip(slots, frame):
                seen_high[name] |= digit == "1"
    assert all(seen_high.values()), seen_high
    assert any(frame != "0" * DIGITS
               for frame in _expected(SCRIPTS["hold w across frames"]))


def test_the_up_edge_scripts_straddle_a_frame():
    """R9 for the two held-across-frames scripts: the key must go down in one frame and up in the
    NEXT, with the event in the first frame only -- a pair inside one frame could not tell a poll
    that acts on the up edge from one that acts on the down edge."""
    for name, event in (("enter held across frames: no event on its up edge", "E"),
                        ("esc held across frames: no event on its up edge", "X"),
                        ("h held across frames: no event on its up edge", "H")):
        slot = len(KEYS) + EVENTS.index(event)          # the digit that event prints in
        (t0, down0, _), (t1, down1, _) = SCRIPTS[name]
        assert down0 and not down1 and t1 // POLLS == t0 // POLLS + 1, name
        frames = _expected(SCRIPTS[name])
        assert (frames[0][slot], frames[1][slot]) == ("1", "0"), (name, frames[:2])


def test_negative_control_a_wrong_binding_is_caught(kb_fjm):
    """R9 — the differential must FAIL when the mirror and the program disagree. 'q' (0x71) is
    deliberately unbound in the macro; a mirror that bound it would have to be rejected."""
    events = [(0, True, 0x71)]
    assert _run(kb_fjm, events) != _expected(events, {**BINDING, 0x71: "f"})


def test_negative_control_the_new_keys_are_caught(kb_fjm):
    """R9 (M7 P3.4): a mirror without 'e' as use, or without 'h' as help, must be rejected"""
    for script in ("e holds use like space", "h is an event on its down edge only"):
        events = SCRIPTS[script]
        assert _run(kb_fjm, events) == _expected(events)
        no_e = {k: v for k, v in BINDING.items() if k != 0x65}
        no_h = {k: v for k, v in EVENT_KEYS.items() if k != 0x68}
        assert _run(kb_fjm, events) != _expected(events, no_e, no_h), script


def test_a_tap_inside_one_frame_latches_every_held_key(kb_fjm):
    """P9: each held key, tapped (down and up) inside ONE frame's polls, ends that frame with its held flag 0 and its
    latch digit 1 -- in the RUN program -- and the next frame with both 0 (the caller re-zeroes the latch); the frame
    each key's tap lands in is the one whose latch it sets, in HELD_KEYS' nibble order"""
    events = SCRIPTS["a tap of every held key inside one frame each"]
    got = _run(kb_fjm, events)
    assert got == _expected(events)
    lat = len(KEYS) + len(EVENTS)
    for k, key in enumerate(KEYS):
        f = k // 3
        assert got[f][KEYS.index(key)] == "0" and got[f][lat + k] == "1", (key, got[f])
    assert set(got[-1]) == {"0"}, got[-1]


def test_negative_control_a_mirror_without_the_latch_is_caught(kb_fjm):
    """R9 (P9): the pre-P9 poll -- no latch -- must be told apart from the program on every tap script, and agree with
    it on the held flags and events (the latch is the only difference)"""
    for name in ("a tap of fire inside one frame latches it", "a tap of every held key inside one frame each",
                 "press, release, press inside one frame: held and latched"):
        events = SCRIPTS[name]
        got, old = _run(kb_fjm, events), _expected(events, latch=False)
        assert got != old, name
        lat = len(KEYS) + len(EVENTS)
        assert [g[:lat] for g in got] == [o[:lat] for o in old], name


def test_negative_control_a_poll_that_does_not_latch_is_caught(tmp_path):
    """R9 (P9): kb.poll with fire's latch write dropped, assembled through the same harness, disagrees with the mirror
    on the fire tap"""
    text = Path("src/fj/input.fj").read_text(encoding="utf-8")
    old = "hex.set 1, now + 7*dw, 1"
    assert text.count(old) == 1
    bad_src = tmp_path / "input_nolatch.fj"
    bad_src.write_text(text.replace(old, "hex.zero 1, stat"), encoding="utf-8")
    src = tmp_path / "kb.fj"
    src.write_text(_program(), encoding="utf-8")
    out = tmp_path / "kb.fjm"
    fj.assemble([bad_src.resolve(), src.resolve()], out, memory_width=W, show_progress=False)
    events = SCRIPTS["a tap of fire inside one frame latches it"]
    assert _run(out, events) != _expected(events)


def _does_something(kb_fjm, code) -> bool:
    """the key, pressed, sets a held flag or records an event in kb.poll (the RUN program)"""
    return _run(kb_fjm, [(0, True, code)])[0] != "0" * DIGITS


def test_the_help_screen_lists_exactly_the_keys_that_work(kb_fjm):
    """M7 P3.4 (the owner: list ONLY the keys that work today). Every key the help screen draws a
    cap for (`menu.help_key_names`) has a keycode (`menu.HELP_KEYCODES`), and kb.poll -- RUN, not
    read -- does something on each; and every keycode the macro binds (the held flags and the
    events) is named on the screen. R9: an unbound key ('q', and 'g' in the 0x6_ row) does nothing,
    so `_does_something` can say no."""
    named = help_key_names()
    assert sorted(named) == sorted(HELP_KEYCODES), (sorted(named), sorted(HELP_KEYCODES))
    dead = [n for n in named if not _does_something(kb_fjm, HELP_KEYCODES[n])]
    assert not dead, "the help screen names keys kb.poll ignores: %r" % dead
    bound = set(BINDING) | set(EVENT_KEYS)
    # the help's CTRL cap is EITHER ctrl: HELP_KEYCODES names the left one's code, the poll binds both
    assert _does_something(kb_fjm, KB.KC_RCTRL)
    assert bound == set(HELP_KEYCODES.values()) | {KB.KC_RCTRL}, sorted(bound ^ set(HELP_KEYCODES.values()))
    assert set(MENU_KEYS) <= bound, "a menu key the poll does not bind"
    assert not _does_something(kb_fjm, 0x71) and not _does_something(kb_fjm, 0x67)


def _map_poll_program(automap: bool) -> str:
    """M8: the game tier's prologue (wall_renderer.standalone_key_lines -- kb.poll and, with the map page, M read after
    each poll) printing `ev_map` per frame"""
    from doomfj import keyboard as KB
    from doomfj.wall_renderer import standalone_key_lines
    body = ["stl.startup_and_init_all", "tm_frame:", *standalone_key_lines(POLLS, automap=automap),
            "hex.print_as_digit ev_map, 0" if automap else "stl.output_char 0x30", "stl.output 10",
            "hex.inc 2, tm_count", "hex.cmp 2, tm_count, tm_frames, tm_frame, tm_done, tm_done", "tm_done:"]
    body += ["stl.loop", "bad:", "stl.output_char 0x21", "stl.loop", "kbstat: hex.vec 1", "kbcode: hex.vec 2",
             "tm_count: hex.vec 2", f"tm_frames: hex.vec 2, {FRAMES}",
             "pkeys: hex.vec 2", *[f"{KB.flag(k)}: hex.vec 1" for k in KB.HELD_KEYS], KB.NOW_DECL,
             *[f"{e}: hex.vec 1" for e in ("ev_enter", "ev_esc", "ev_up", "ev_dn", "ev_help", "ev_any", "ev_map")]]
    return "\n".join(body) + "\n"


def _map_poll_run(tmp_path, automap, events):
    src = tmp_path / ("mp%d.fj" % automap)
    src.write_text(_map_poll_program(automap), encoding="utf-8")
    out = tmp_path / ("mp%d.fjm" % automap)
    fj.assemble([*[p.resolve() for p in SRC], src.resolve()], out, memory_width=W, show_progress=False)
    return _run(out, events)


def test_e1m1s_help_names_m_and_the_game_poll_records_it(kb_fjm, tmp_path):
    """M8 (the owner, 2026-10-18: the map page on E1M1 too): E1M1's help names every key it did and M
    (`help_key_names(has_page("E1M1"))`); kb.poll does something on each of the others, and the game tier's prologue
    -- kb.poll with M read after each poll -- records M's DOWN edge as `ev_map` on exactly its frame: tapped in frame 1,
    pressed in 3 and released in 4. R9: 'n' (0x6E), 'h' and M's release record nothing, and the prologue without the
    map page (E1M1 before) never records M"""
    from doomfj.automap import has_page
    from doomfj.menu import MAP_KEY, help_keycodes
    am = has_page("E1M1")
    assert am, "E1M1 has the map page (config.MAP_CONFIG)"
    named, codes = help_key_names(am), help_keycodes(am)
    assert sorted(named) == sorted(codes) and codes["M"] == MAP_KEY == 0x6D
    dead = [n for n in named if n != "M" and not _does_something(kb_fjm, codes[n])]
    assert not dead, "the help screen names keys kb.poll ignores: %r" % dead
    events = [(POLLS * 1, True, MAP_KEY), (POLLS * 1 + 1, False, MAP_KEY),       # M tapped in frame 1
              (POLLS * 2, True, 0x6E), (POLLS * 2 + 1, False, 0x6E),             # 'n' in frame 2
              (POLLS * 3 + 2, True, MAP_KEY), (POLLS * 4 + 1, False, MAP_KEY),   # M down in 3, up in 4
              (POLLS * 5, True, 0x68), (POLLS * 5 + 1, False, 0x68)]             # 'h' in frame 5
    assert _map_poll_run(tmp_path, True, events) == ["0", "1", "0", "1", "0", "0"]
    assert _map_poll_run(tmp_path, False, events) == ["0"] * FRAMES


def test_negative_control_a_mirror_without_key_5_is_caught(kb_fjm):
    """R9 (P9): '5' is the launcher's key -- a mirror that leaves it unbound (the pre-P9 table) is rejected on its
    script, which the program passes"""
    events = SCRIPTS["5 is held like the other number keys"]
    assert _run(kb_fjm, events) == _expected(events)
    assert _run(kb_fjm, events) != _expected(events, {k: v for k, v in BINDING.items() if k != 0x35})
