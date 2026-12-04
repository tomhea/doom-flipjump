"""probe.py -- S2 of docs/plan-gameplay.md: the STATE PROBE / INJECTOR for a RUNNING game binary.

    python scratchpad/gp/probe.py --selftest            # R9: controls C0..C4 (takes the binary lock)
    python scratchpad/gp/probe.py --demo                # read a walk, inject a viewpoint (blocked27)

WHAT IT IS. The harness holds a `device_memory` view (what a device is attached: read_word/write_word) for
the whole run, and the frame loop calls back into Python on every input bit and every present. So a
gate can READ any cell of the running program by LABEL, and WRITE one, at a known point of the frame
-- with no change to the program at all. That is what makes gates state-exact (plan section 9) and
what drives B0 (scratchpad/gp/b0.py) and, later, fuzzing.

API (see the class docstrings):
    table = LabelTable.load(labels_tsv_gz, names)            # label -> bit address
    probe = Probe(cells, table)                               # cells: {key: Cell(...)}
    probe.on_frame_start(fn) / on_present(fn) / on_end(fn)    # fn(probe, frame_index)
    probe.read_cells([keys]) -> {key: value}   probe.write_cells({key: value})
    probe.read_word(w) / write_word(w, v)                     # raw memory words
    probe.verify_known({key: value})                          # raises LabelTableRejected
    probe.frame_ops()                                         # per-frame ops, +/- 2^18 (below)
    GameBinary(fjm).run(frames, events, probe, pre_run=fn, key_source=src) -> RunResult(frames, ops EXACT, ...)

WHEN THE HOOKS FIRE (the game frame is: 8 polls -> menu branch -> doors -> player -> render ->
present -> M1 reset -> loop):
  on_frame_start  the FIRST INPUT READ of frame f, before its polls. The previous frame's M1 reset
                  has finished: every restored cell is pristine and every persisted cell (view,
                  key flags, mode, doors) holds what frame f's tic will read. A write here is what
                  frame f simulates and draws.
  on_present      frame f's picture is out; the reset has NOT run. Persisted cells hold the
                  post-tic state the frame was drawn from.
  on_end          the first input read after the LAST requested frame (after its reset); the run
                  then stops with IOReadOnEOF, exactly like the gates' Stopper.

OPS PER FRAME, AND ITS GRANULARITY. The only live op counter is `_fjcore.Memory.last_run_op_count`.
The engine refreshes it once per strip of SIGNAL_CHECK_MASK + 1 = 2^18 = 262,144 ops
(flipjump-151 _fjcore.c: `#define SIGNAL_CHECK_MASK 0x3FFFFull`, stored at the top of each strip),
not per op and not at IO. A frame-start reading is the count at the start of the current strip: it
LAGS the truth by 0..262,143 ops, so a per-frame difference is within +/-262,143 of the true count.
The run TOTAL (core.run's return value) is exact. Control C4 measures EXACT per-frame counts by
prefix runs and checks the readings against them, so the bound is tested, not assumed.

THE CELL LAYOUT (w=32, dw=2w=64 bits; docs/handoff-m1-reset.md section 1, measured by
scratchpad/m1a_stride.py). A cell at bit address A is two words: the FLIP word A//w and the JUMP
word A//w+1. A hex (nibble) cell holds its nibble as `v << 6` in the jump word (v * dw); a BYTE cell
(the write_byte arrays -- sshead, pclm, ...) holds its byte the same way, `b << 6`, one cell per
index. A data cell's flip word is 0.
  In a BLOCKED build the jump word also carries a per-cell BASE: `base | (v << 6)` (MEASURED on
blocked27: viewx's cells read 0xaa700000 .. 0xaaf103c0; see Probe._field). The probe records every
cell's base when it attaches to the pristine image, writes only the value field, and is STRICT on
reads: a non-zero flip word, or a base that differs from the recorded one, is an error -- which is
what makes a label table that is off by one WORD fail loudly instead of reading garbage.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import hashlib
import os
import sys
import time
from array import array
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _q in (ROOT / "tests", ROOT / "src", ROOT / "scratchpad", ROOT / "scratchpad" / "12m", ROOT):
    if str(_q) not in sys.path:
        sys.path.insert(0, str(_q))

DEFAULT_FJM = ROOT / "build" / "doom_e1m1_blocked27.fjm"
DEFAULT_LABELS = ROOT / "scratchpad" / "12m" / "atlas" / "blocked27.labels.tsv.gz"
# M8 (docs/level-pipeline.md 3): the map from doomfj.mapprofile (DOOMFJ_MAP; E1M1 when unset)
from doomfj.mapprofile import profile as _map_profile                       # noqa: E402
from doomfj.mapprofile import check_checkout as _check_checkout            # noqa: E402
_check_checkout(__file__)       # M8: this checkout's doomfj (the installed one is the main repo's)
DEFAULT_WAD = _map_profile().wad
DEFAULT_ASSET = "assets/freedoom1.wad"
DEFAULT_MAP = _map_profile().map

OPS_GRANULARITY = 1 << 18     # _fjcore.c SIGNAL_CHECK_MASK + 1: how often last_run_op_count moves
# what docs/ship-evidence/padB_gamespeed.log recorded for these bytes (padB.fjm == blocked27):
# control C5 replays them to prove the lean loader loads the shipped program
RECORDED_SHA16 = "38b09a7331f4f52b"
RECORDED_CALIBRATION = 518_147          # startup + 2 menu frames
RECORDED_RUN, RECORDED_RUN_OPS = 1, 1_001_952_090
LOCK_PATH = Path(r"C:\Users\tomhe\AppData\Local\Temp\claude\C--Users-tomhe-Documents-doom-flipjump"
                 r"\29ddbecf-cbb7-4734-805a-36c0e391327d\scratchpad\gp_binary.lock")


# ================================================================================================
# the binary lock (one agent runs the game binary at a time)
# ================================================================================================

class LockTimeout(RuntimeError):
    pass


@contextmanager
def binary_lock(stream: str, lock_path: Path = LOCK_PATH, poll_s: float = 30.0,
                max_wait_s: float = 40 * 60, quiet: bool = False):
    """O_CREAT|O_EXCL the lock file with our stream name in it; while someone else holds it, poll
    every `poll_s` for up to `max_wait_s`; on exit delete it -- but only if it is still OURS."""
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            tag = "%s pid %d since %s" % (stream, os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S"))
            break
        except FileExistsError:
            waited = time.time() - t0
            if waited >= max_wait_s:
                raise LockTimeout("lock %s still held after %.0f s (holder: %r)"
                                  % (lock_path, waited, _read_quiet(lock_path)))
            if not quiet:
                print("  lock held by %r -- waited %.0f s, polling every %.0f s"
                      % (_read_quiet(lock_path), waited, poll_s), flush=True)
            time.sleep(min(poll_s, max(0.01, max_wait_s - waited)))
    os.write(fd, tag.encode("ascii"))
    os.close(fd)
    try:
        yield tag
    finally:
        if _read_quiet(lock_path) == tag:
            os.remove(str(lock_path))


def _read_quiet(p: Path) -> str:
    try:
        return Path(p).read_text(encoding="ascii", errors="replace")
    except OSError:
        return "<gone>"


# ================================================================================================
# the label table
# ================================================================================================

# M7 P1.5 gave the game tier two persisted cells, the skill menu's screen and highlight. A binary
# built before that rung -- the shipped blocked27 (DEFAULT_FJM) and every baseline before it -- has
# neither label, and these tools still read those binaries: so a table may LACK them, together (one
# without the other is not an older binary but a broken table). A Probe then drops the cells they
# would address, and the known-value check skips their values. Every other label stays required.
#
# M7 P2a.1 adds a second GROUP the same way: `dreq`, `pcard`, `wfired` (the walk-over press, the blue
# card, the walk-over triggers' W1 bits) -- every binary before P2a.1 lacks all three. Each group
# comes whole or not at all.
OPTIONAL_GROUPS = (frozenset({"menu_scr", "menu_sel"}), frozenset({"dreq", "pcard", "wfired"}),
                   frozenset({"amap"}),                   # M8: the map page's state (a map with the page only)
                   frozenset({"lvdone", "pusedn"}),       # M7 P2a.2: the exit's two cells
                   frozenset({"lstate", "ldir", "lsub", "lwait", "lreq", "fswitch"}),  # M7 P2b
                   frozenset({"mon_state", "mon_tics", "mon_facing", "mon_active"}),  # M7 P3.1
                   frozenset({"mon_target", "mon_reaction", "mon_threshold", "mon_movedir", "sched_cursor",
                              "thseen"}),                                               # M7 P3.2a
                   frozenset({"mon_movecount", "mon_rng", "mon_floorz", "msec"}),       # M7 P3.2b
                   frozenset({"mon_justattacked"}),                                     # M7 P3.2c
                   # M7 P4.1: the player's weapon (doomfj.weaponcode.PERSIST, the cells' widths below)
                   frozenset({"wp_rdy", "wp_pend", "wp_st", "wp_tics", "wp_sy", "fl_st", "fl_tics", "wp_rf", "wp_ad", "am_clip", "am_shell", "wp_own", "rng_pl", "wp_frm", "fl_frm"}),
                   frozenset({"aim_sid"}),                                              # M7 P4.2a: the window
                   frozenset({"mon_health", "mon_shootable", "mon_solid", "mon_justhit"}),   # M7 P4.2a: the damage
                   frozenset({"mon_ambush", "snd_alert"}),                              # M7 P4.2b: the noise
                   # M7 P5 (docs/gp-p5-interface.md): the attacks -- hurtcode's player cells and the palette ...
                   frozenset({"p_hp", "p_ar", "p_at", "p_dc", "p_dead", "pal_cur"}),
                   # ... projcode's fireball pool ...
                   frozenset({"pj_act", "pj_x", "pj_y", "pj_mx", "pj_my", "pj_st", "pj_ti"}),
                   # ... and its blood pool with the effects' stream
                   frozenset({"fx_act", "fx_x", "fx_y", "fx_st", "fx_ti", "rng_fx"}),
                   # M7 P6 / P7 (docs/gp-p67-interface.md 4.5; monsters.MonsterPhase.loot_state / barrel_state /
                   # game_state): the player's loot (package B) ...
                   frozenset({"p_bc", "p_str", "p_bp", "am_misl", "am_cell"}),
                   # ... the barrels and the world stream, the drops (C) ...
                   frozenset({"bar_st", "bar_ti", "bar_hp", "rng_wd"}),
                   frozenset({"mdrop", "dr_live"}),
                   # ... the game's cells (D) ...
                   frozenset({"lvtime", "g_rs", "g_skill"}),
                   # ... and P3.2b's barrel presence, which no gate read before P6 (a binary before P3.2b lacks it)
                   frozenset({"bar_solid"}),
                   # M7 P7: the dead view turns to the killer -- the attacker (hurtcode) and each fireball's shooter
                   frozenset({"p_atk", "pj_src"}),
                   # M7 P8a (V, docs/gp-final-plan.md 4.1): P6+P7's turn flag, which no gate read before (#123 F1) ...
                   frozenset({"p_tnh"}),
                   # ... the dying view's sink (package A: world.player_sinks) ...
                   frozenset({"p_vd"}),
                   # ... knockback's cells (package K: world.knockback_on, knockcode.PERSIST) ...
                   frozenset({"p_kmx", "p_kmy", "mkx", "mky", "mfx", "mfy", "kb_live", "pj_z"}),
                   # ... and infighting's barrel source (package I: world.infighting_on; `mon_target` widens in place)
                   frozenset({"bar_src"}),
                   # P9: key 5's held flag (the rocket launcher; fight_gate's R scenarios press it)
                   frozenset({"kb_w5"}),
                   # P10 (docs/gp-p10-plan.md): a game in progress (the main menu's RESUME) ...
                   frozenset({"g_live"}),
                   # ... and LEVEL COMPLETE's counters (doomfj.statcode)
                   frozenset({"st_kill", "st_item", "st_secn", "st_secm"}),
                   # M8 L4: the player's reactiontime after a teleport (doomfj.teleportcode; a map with a WR teleport)
                   frozenset({"p_rct"}),
                   # M8 C5: the W1 monster teleports' latches (doomfj.teleportcode; a map with a 125 line: E1M7)
                   frozenset({"tp_w1"}),
                   # M8: the sector light thinkers' cells (doomfj.lightcode; a map whose lights animate: E1M2)
                   frozenset({"ltst", "ltct", "rng_lt"}),
                   # M8: the switch textures (doomfj.switchcode; a SWITCH_TEX map: MonsterPhase.switch_state) -- two
                   # groups: a map with no SR switch line (E1M2) declares `swpr` alone
                   frozenset({"swpr"}), frozenset({"swtm"}),
                   # M8 C6: the timed powers' counters (doomfj.powercode; a map holding 2024 / 2025, each its own)
                   frozenset({"p_inv"}), frozenset({"p_rad"}),
                   # M8 C8: the lost souls' cells (doomfj.soulcode; a map with a soul only)
                   frozenset({"sk_fly", "sk_inf", "sk_z", "sk_momz", "sk_ceil"}))
OPTIONAL_LABELS = frozenset().union(*OPTIONAL_GROUPS)


class LabelTable:
    """`name -> bit address` for the names asked for, plus every label ADDRESS in the table (sorted),
    so a cell spec can be checked against its label's declared extent (the next label up).
    `absent` is the OPTIONAL_LABELS asked for that this table does not have."""

    def __init__(self, addrs: dict, all_addrs: array, source: str, absent=frozenset()):
        self.addrs = dict(addrs)
        self.all_addrs = all_addrs
        self.source = source
        self.absent = frozenset(absent)

    @classmethod
    def load(cls, path, names) -> "LabelTable":
        want = set(names)
        got, every = {}, array("Q")
        with gzip.open(str(path), "rt", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                name, _t, addr = line.rstrip("\n").rpartition("\t")
                a = int(addr)
                every.append(a)
                if name in want:
                    got[name] = a
        missing = sorted(want - set(got))
        required = [n for n in missing if n not in OPTIONAL_LABELS]
        if required:
            raise KeyError("label table %s has no %s" % (path, required[:8]))
        absent = frozenset(missing)                      # optional, every one of them
        for group in OPTIONAL_GROUPS:
            if absent & group and group & set(got):
                raise KeyError("label table %s has %s but not %s -- a group's labels come "
                               "together (the skill menu's: M7 P1.5; the doors' P2a.1 cells)"
                               % (path, sorted(group & set(got)), sorted(absent & group)))
        return cls(got, array("Q", sorted(set(every))), str(path), absent)

    def shifted(self, delta_bits: int) -> "LabelTable":
        """THE NEGATIVE CONTROL'S INPUT: the same table with every address moved by `delta_bits`."""
        return LabelTable({k: v + delta_bits for k, v in self.addrs.items()},
                          array("Q", (a + delta_bits for a in self.all_addrs)),
                          "%s (shifted %+d bits)" % (self.source, delta_bits), self.absent)

    def __getitem__(self, name):
        return self.addrs[name]

    def extent_bits(self, name) -> int:
        """bits from `name` to the next DISTINCT label address: the most its declaration spans"""
        a = self.addrs[name]
        i = bisect.bisect_right(self.all_addrs, a)
        return (self.all_addrs[i] - a) if i < len(self.all_addrs) else (1 << 62)


# ================================================================================================
# cells
# ================================================================================================

class CellLayoutError(ValueError):
    """a word that is not laid out the way the cell kind says (see the module docstring)"""


def same_reading(a, b) -> bool:
    """a cell read off the binary and the oracle's value are the same reading -- a count-1 cell reads as its value
    (read_cells) while an oracle array of one element is a 1-tuple (E1M8 has ONE door: (0,) vs 0)"""
    def one(v):
        return v[0] if isinstance(v, tuple) and len(v) == 1 else v
    return one(a) == one(b)


class LabelTableRejected(RuntimeError):
    """the known-value check failed: this label table does not describe this binary"""


@dataclass(frozen=True)
class Cell:
    """One probed quantity.
      kind 'hex'  : `count` numbers of `n` nibbles each in consecutive hex cells (hex.vec); nibble i
                    of a number sits in its i-th cell (little-endian).
                    viewx = Cell('viewx', 'hex', 8, signed=True); dstate = Cell('dstate', 'hex', 1,
                    count=13); dwait = Cell('dwait', 'hex', 2, count=13).
      kind 'byte' : `count` BYTE cells at a one-cell stride (the write_byte arrays).
      kind 'cell' : `count` cells at a one-cell stride, each holding ONE number of `n` nibbles in its jump word
                    (M8 F1.5: a wide-list map's 12-bit sshead / thnext, n = 3 -- Config.LIST_NIB; 'byte' is n = 2).
      kind 'raw'  : `count` raw memory words from word (label // w) + index.
    `index` offsets the first element: in CELLS for hex (nibble cells) and byte, in WORDS for raw.
    A count of 1 reads as an int; more reads as a tuple."""
    label: str
    kind: str = "hex"
    n: int = 1
    count: int = 1
    signed: bool = False
    index: int = 0
    array: bool = False     # a per-map array (count = ndoors, nlift, ...): read_arrays keeps a 1-tuple

    def span_cells(self) -> int:
        if self.kind == "hex":
            return self.index + self.n * self.count
        if self.kind in ("byte", "cell"):
            return self.index + self.count
        return 0


class Probe:
    """Reads and writes named cells of a running program; carries the per-frame hooks and the op
    readings. `GameBinary.run` attaches it (attach(device_memory, core))."""

    def __init__(self, cells: dict, labels: LabelTable, width: int = 32, strict: bool = True):
        # a cell whose OPTIONAL label the table lacks (a binary before M7 P1.5: see OPTIONAL_LABELS)
        # is not probed; `absent` names it, and check_known skips its known value
        self.absent = frozenset(k for k, c in cells.items() if c.label in labels.absent)
        self.cells = {k: c for k, c in cells.items() if k not in self.absent}
        self.labels = labels
        self.w = width
        self.dw = 2 * width
        self.dshift = self.dw.bit_length() - 1          # 6 at w=32: a cell's value sits at v * dw
        self.strict = strict
        self.dm = None
        self.core = None
        self._hooks = {"frame_start": [], "present": [], "end": []}
        self.readings = []            # last_run_op_count at each frame start (+ one at the end)
        self.frame = -1
        self.bases = {}               # jump-word address -> the cell's base (see _field)
        for key, c in self.cells.items():
            if c.kind not in ("hex", "byte", "cell", "raw"):
                raise ValueError("cell %s: unknown kind %r" % (key, c.kind))
            if c.kind != "raw":
                need, have = c.span_cells() * self.dw, labels.extent_bits(c.label)
                if need > have:
                    raise ValueError("cell %s spans %d bits but label %s extends %d bits -- the spec "
                                     "is wider than the declaration" % (key, need, c.label, have))

    # ---- attach / raw access -------------------------------------------------------------------
    def attach(self, device_memory, core=None):
        """Attach to a memory -- normally the PRISTINE image, before the run (GameBinary.run does
        that). Every probed cell's BASE (its jump word outside the value field) is recorded here;
        see _field for why a cell has one and what reading it later checks."""
        self.dm = device_memory
        self.core = core
        self.readings = []
        self.frame = -1
        self.bases = {}
        for key, c in self.cells.items():
            if c.kind == "raw":
                continue
            fbits = 4 if c.kind == "hex" else 8 if c.kind == "byte" else 4 * c.n
            mask = ((1 << fbits) - 1) << self.dshift
            for e in range(c.count):
                for i in range(c.n if c.kind == "hex" else 1):
                    jwa = self.cell_bits(key, e, i) // self.w + 1
                    self.bases[jwa] = self.read_word(jwa) & ~mask

    def read_word(self, word_address: int) -> int:
        return self.dm.read_word(word_address)

    def write_word(self, word_address: int, value: int) -> None:
        self.dm.write_word(word_address, value)

    def ops_now(self) -> int:
        """the engine's live counter (refreshed every OPS_GRANULARITY ops -- see the docstring)"""
        return int(self.core.last_run_op_count)

    # ---- addresses -------------------------------------------------------------------------------
    def cell_bits(self, key: str, element: int = 0, nib: int = 0) -> int:
        c = self.cells[key]
        base = self.labels[c.label]
        if c.kind == "hex":
            return base + (c.index + element * c.n + nib) * self.dw
        if c.kind in ("byte", "cell"):
            return base + (c.index + element) * self.dw
        raise ValueError("raw cells have word addresses: use word_of")

    def word_of(self, key: str, element: int = 0) -> int:
        c = self.cells[key]
        return self.labels[c.label] // self.w + c.index + element

    def jump_word(self, key: str, element: int = 0, nib: int = 0) -> int:
        return self.cell_bits(key, element, nib) // self.w + 1

    # ---- one cell's field ----------------------------------------------------------------------
    def _field(self, cell_bits: int, width_bits: int) -> int:
        """The value field of one cell: bits dshift .. dshift+width-1 of its JUMP word.

        ⚠ A CELL HAS A BASE (MEASURED on blocked27, 2026-09-26). In a blocked build the jump word
        of a state cell is `base | (v << 6)`: viewx's eight cells read 0xaa700000 .. 0xaaf103c0,
        i.e. a per-cell base with bits 0..15 clear plus the nibble at bit 6 (0xaaf20180 = base
        0xaaf20000 + 6<<6). The base is the pinned table the cell dispatches into (build_blocked's
        --pin-state-cells); in an unblocked build it is 0, which is the layout the M1 handoff
        measured. So the strict check is not "no other bits" but: the flip word is 0, and the base
        is the one recorded at attach -- a read that finds a different base has lost track of the
        cell (a wrong table, a wrong kind, or the program rewrote a base mid-frame)."""
        jwa = cell_bits // self.w + 1
        jw = self.read_word(jwa)
        mask = ((1 << width_bits) - 1) << self.dshift
        if self.strict:
            fw = self.read_word(jwa - 1)
            base = self.bases.get(jwa)
            if fw != 0 or (base is not None and (jw & ~mask) != base):
                raise CellLayoutError("cell at bit %d: flip word %#x, jump word %#x, recorded base %s"
                                      " -- not this %d-bit data cell"
                                      % (cell_bits, fw, jw, "none" if base is None else hex(base),
                                         width_bits))
        return (jw & mask) >> self.dshift

    def _set_field(self, cell_bits: int, width_bits: int, v: int) -> None:
        jw_addr = cell_bits // self.w + 1
        mask = ((1 << width_bits) - 1) << self.dshift
        jw = self.read_word(jw_addr)
        self.write_word(jw_addr, (jw & ~mask) | ((v << self.dshift) & mask))

    # ---- the API ----------------------------------------------------------------------------------
    def read_cells(self, names=None) -> dict:
        out = {}
        for key in (self.cells if names is None else names):
            if key not in self.cells and key in OPTIONAL_LABELS:
                continue            # M8: an optional cell this binary lacks (E1M2 has no SR switch: no `swtm`)
            c = self.cells[key]
            vals = []
            for e in range(c.count):
                if c.kind == "hex":
                    v = 0
                    for i in range(c.n):
                        v |= self._field(self.cell_bits(key, e, i), 4) << (4 * i)
                    if c.signed and v >> (4 * c.n - 1):
                        v -= 1 << (4 * c.n)
                elif c.kind == "byte":
                    v = self._field(self.cell_bits(key, e), 8)
                elif c.kind == "cell":
                    v = self._field(self.cell_bits(key, e), 4 * c.n)
                else:
                    v = self.read_word(self.word_of(key, e))
                vals.append(v)
            out[key] = vals[0] if c.count == 1 else tuple(vals)
        return out

    def read_arrays(self, names=None) -> dict:
        """read_cells, but a per-map array of ONE element (E1M8's one door) stays a 1-tuple, as the oracle holds it"""
        out = self.read_cells(names)
        return {k: (v,) if self.cells.get(k) is not None and self.cells[k].array and not isinstance(v, tuple) else v
                for k, v in out.items()}

    def write_cells(self, values: dict) -> None:
        """`values` may name `absent` cells (an optional group this binary predates): none is written"""
        for key, val in values.items():
            if key in self.absent:
                continue
            c = self.cells[key]
            # a one-door map: the oracle hands its 1-element arrays as 1-tuples (same_reading)
            vals = list(val) if isinstance(val, (tuple, list)) else [val]
            if len(vals) != c.count:
                raise ValueError("cell %s takes %d values, got %d" % (key, c.count, len(vals)))
            for e, v in enumerate(vals):
                if c.kind == "hex":
                    v &= (1 << (4 * c.n)) - 1
                    for i in range(c.n):
                        self._set_field(self.cell_bits(key, e, i), 4, (v >> (4 * i)) & 0xF)
                elif c.kind == "byte":
                    self._set_field(self.cell_bits(key, e), 8, v & 0xFF)
                elif c.kind == "cell":
                    self._set_field(self.cell_bits(key, e), 4 * c.n, v & ((1 << 4 * c.n) - 1))
                else:
                    self.write_word(self.word_of(key, e), v & ((1 << self.w) - 1))

    # ---- the known-value check (control C3) ---------------------------------------------------------
    def check_known(self, expected: dict) -> list:
        """[(cell, want, got_or_layout_error)] for every cell that does not hold its known value
        (a cell this binary has no label for -- `absent` -- has no value to hold)"""
        bad = []
        for key, want in expected.items():
            if key in self.absent:
                continue
            try:
                got = self.read_cells([key])[key]
            except CellLayoutError as e:
                bad.append((key, want, "LAYOUT %s" % e))
                continue
            if not same_reading(got, want):
                bad.append((key, want, got))
        return bad

    def verify_known(self, expected: dict) -> None:
        bad = self.check_known(expected)
        if bad:
            raise LabelTableRejected("%d of %d known cells disagree (table %s), e.g. %s"
                                     % (len(bad), len(expected), self.labels.source, bad[:3]))

    # ---- hooks ----------------------------------------------------------------------------------
    def on_frame_start(self, fn):
        self._hooks["frame_start"].append(fn)
        return fn

    def on_present(self, fn):
        self._hooks["present"].append(fn)
        return fn

    def on_end(self, fn):
        self._hooks["end"].append(fn)
        return fn

    def _fire(self, kind, frame):
        for fn in self._hooks[kind]:
            fn(self, frame)

    def _frame_start(self, frame):                   # called by ProbeKeyboard
        self.frame = frame
        self.readings.append(self.ops_now())
        self._fire("frame_start", frame)

    def _end(self, frame):                           # called by ProbeKeyboard, then EOF
        self.readings.append(self.ops_now())
        self._fire("end", frame)

    def _present(self, frame):                       # called by ProbeScreen
        self._fire("present", frame)

    def frame_ops(self) -> list:
        """per-frame op counts from the frame-start readings; element f is frame f, each within
        +/-(2^18 - 1) of the true count (see the module docstring and control C4)"""
        r = self.readings
        return [r[i + 1] - r[i] for i in range(len(r) - 1)]


# ================================================================================================
# running the binary with the probe attached
# ================================================================================================

def _device_memory(core):
    """the device memory `core` attaches to a device (read_word / write_word), for the harness itself"""
    from flipjump import BrokenIO

    class Keeps(BrokenIO):                           # a device that does no io: it only keeps what it is attached
        def attach_memory(self, device_memory):
            self.device_memory = device_memory

    keeps = Keeps()
    core.attach_device(keeps)
    return keeps.device_memory


def _devices():
    from flipjump import InMemoryScreen, IOReadOnEOF, KeyboardIO

    class ProbeScreen(InMemoryScreen):
        """the stock headless screen + a snapshot of every presented frame + the present hook"""

        def __init__(self, probe=None, **kw):
            super().__init__(**kw)
            # `shown_palettes`, not `palettes`: that is the device's own (its 256 slots, reset by init_screen)
            self.frames, self.shown_palettes, self._probe = [], [], probe

        def present(self):
            super().present()
            self.frames.append(bytes(self.pixel_indices))
            self.shown_palettes.append(hashlib.sha1(bytes(b for rgb in self.palette for b in rgb))
                                 .hexdigest()[:12])
            if self._probe is not None:
                self._probe._present(len(self.frames) - 1)

    class ProbeKeyboard(KeyboardIO):
        """the scripted keyboard; its first read after each present IS the frame-start hook, and it
        EOFs once the screen has presented `limit` frames (the standalone program has no end)"""

        def __init__(self, source, screen, limit, probe=None):
            super().__init__(source)
            self._screen, self._limit, self._probe, self._started = screen, limit, probe, -1

        def read_bit(self):
            n = len(self._screen.frames)
            if n != self._started:
                self._started = n
                if n >= self._limit:
                    if self._probe is not None:
                        self._probe._end(n)
                    raise IOReadOnEOF("the probe has the %d frames it asked for" % self._limit)
                if self._probe is not None:
                    self._probe._frame_start(n)
            return super().read_bit()

    return ProbeScreen, ProbeKeyboard, IOReadOnEOF


@dataclass
class RunResult:
    frames: list                # presented pixel indices, one bytes object per frame
    palettes: list              # sha1[:12] of the palette at each present
    ops: int                    # EXACT: core.run's own count, startup included
    readings: list              # the probe's frame-start readings (+/- OPS_GRANULARITY each)
    seconds: float
    cause: int = -1             # P9: core.run's termination cause (_fjcore.TERM_*): LOOPING = the program HALTED
                                # (EXIT on the main menu), EOF = the scripted frames ran out


def _lean_fjm(path):
    """(width, [(segment_start, segment_length, array('I') of the data words)]) -- flipjump's
    fjm_reader._init_memory, vectorised: jump words of a RelativeJump/Compressed image are stored
    relative to their own bit address and are rebuilt here the same way. The file is read by
    flipjump's own lean loader (fjm_reader.read_fjm_raw: header, segments, decompressed data), so
    version 4 -- flipjump 1.6.0's default, its segment table compressed too -- reads as 3 did (A11)."""
    import numpy as np
    from flipjump.fjm.fjm_reader import read_fjm_raw
    header, data = read_fjm_raw(Path(path))
    width, segs, relative = header.memory_width, header.segments, header.version.relative_jumps
    if width != 32:
        raise ValueError("the lean loader is written for w=32; use loader='fjmrunner'")
    words = np.frombuffer(data, dtype="<u4")
    assert array("I").itemsize == 4
    out = []
    for seg_start, seg_len, data_start, data_len in segs:
        chunk = words[data_start:data_start + data_len].astype(np.uint64)
        if relative:
            pos = np.arange(1, data_len, 2, dtype=np.uint64) + np.uint64(seg_start)
            chunk[1::2] = (chunk[1::2] + pos * np.uint64(width)) & np.uint64((1 << width) - 1)
        a = array("I")
        a.frombytes(chunk.astype("<u4").tobytes())
        out.append((seg_start, seg_len, a))
    return width, out


class GameBinary:
    """A game .fjm loaded ONCE and run many times from its pristine image (the engine's
    freeze()/reset() snapshot, one memcpy per run -- the FjmRunner idiom).

    loader="lean" (default) decodes the .fjm with numpy straight into the engine: ~0.4 GB of
    Python-side memory instead of FjmRunner's dict of every word (several GB for this 43M-word
    image). It mirrors flipjump's fjm_reader (header, segments, LZMA, relative jump words) and is
    checked by selftest control C5, which replays gamespeed runs and requires the op totals the
    ship-gate evidence recorded for these bytes, to the op. loader="fjmrunner" is the stock path."""

    def __init__(self, fjm=DEFAULT_FJM, flat_max_words: int | None = None, loader: str = "lean"):
        from doomfj.config import RENDER_FLAT_MAX_WORDS
        # M8 (gates-ready): a binary NAMED for another map than the one this process's oracles measure is refused
        from doomfj.mapprofile import check_binary
        check_binary(fjm, _counts_map()[1])
        from doomfj.fastrun import _fjcore
        t = time.time()
        self.fjm = Path(fjm)
        self.sha = hashlib.sha256(self.fjm.read_bytes()).hexdigest()
        self.flat_max_words = flat_max_words or RENDER_FLAT_MAX_WORDS
        self.loader = loader
        if loader == "lean":
            self.width, segments = _lean_fjm(self.fjm)
            core = _fjcore.Memory(self.width, flat_max_words=self.flat_max_words)
            for seg_start, seg_len, words in segments:
                core.add_segment(seg_start, seg_len)
            for seg_start, seg_len, words in segments:
                core.set_words(seg_start, words)
            del segments
        else:
            from doomfj.fastrun import FjmRunner
            r = FjmRunner(self.fjm, flat_max_words=self.flat_max_words)
            assert r.native, "the probe needs the native engine"
            self.width = r.width
            core = _fjcore.Memory(r.width, flat_max_words=r.flat_max_words)
            for seg, n in r._segments:
                core.add_segment(seg, n)
            for start, vals in r._runs:
                core.set_words(start, vals)
            r._runs = []
            del r
        core.freeze()                    # the pristine snapshot; every run starts with reset()
        self.core = core
        self.load_seconds = time.time() - t

    def memory(self):
        """a device-memory view of the core, for reading the image outside a run"""
        return _device_memory(self.core)

    def run(self, frames: int, events=(), probe: Probe | None = None, pre_run=None, key_source=None) -> RunResult:
        """`key_source`: the keyboard's event source in place of `events`, for a caller that adds events to it while
        the binary runs (scripts/play.py)"""
        from flipjump import PcIO, ScriptedKeyEventSource
        ProbeScreen, ProbeKeyboard, IOReadOnEOF = _devices()
        self.core.reset()
        screen = ProbeScreen(probe)
        source = key_source if key_source is not None else ScriptedKeyEventSource(list(events))
        kb = ProbeKeyboard(source, screen, frames, probe)
        io = PcIO(screen, kb)
        self.core.attach_device(io)
        if probe is not None:
            # the probe's view of memory is the harness's own: the screen never reads program memory (flipjump
            # io_devices/README.md), so it does not keep the view it is attached
            probe.attach(self.memory(), self.core)
        if pre_run is not None:
            pre_run(probe)                       # e.g. the known-value check on the pristine image
        t = time.time()
        _c, ops, _e, _l, _p = self.core.run(io.read_bit, io.write_bit, IOReadOnEOF,
                                            last_ops_length=0)
        return RunResult(list(screen.frames), list(screen.shown_palettes), int(ops),
                         list(probe.readings) if probe is not None else [], time.time() - t, int(_c))


# ================================================================================================
# the game tier's cells and known values, and the oracle side
# ================================================================================================

def game_cells(ndoors: int, nwalk: int = 1, nlift: int = 2, nmon: int = 0, nrt: int = 0, nthvis: int = 0,
               modes: tuple | None = None) -> dict:
    """the persisted world state of the standalone game tier (build.STANDALONE_PERSIST +
    DOOR_PERSIST) as probe cells. `menu_scr` / `menu_sel` are OPTIONAL_LABELS: a Probe on a binary
    built before M7 P1.5 drops them (its label table has neither); so are M7 P2a.1's `dreq`
    (per door), `pcard` and `wfired` (per walk-over trigger, `nwalk`; the fj declares at least one).
    M7 P8a (V): `modes` = (player mode, monster mode) of the BINARY read (None: the game tier's, wall_renderer's
    PLAYER_MODE / MONSTER_MODE) -- infighting (world.infighting_on) widens `mon_target` to 2 nibbles, and a spec
    wider than the binary's declaration is refused by the Probe, so the width must be the binary's"""
    from doomfj.doorcode import WAIT_NIBBLES
    if modes is None:
        from doomfj.wall_renderer import MONSTER_MODE, PLAYER_MODE
        modes = (PLAYER_MODE, MONSTER_MODE)
    from doomfj.world import infighting_on
    fight = infighting_on(modes[1])
    sn, cn = _slot_nibbles(), _count_nibbles()        # M8 C2: slot ids and LEVEL COMPLETE's counters, by the map
    cells = {"viewx": Cell("viewx", "hex", 8, signed=True),
             "viewy": Cell("viewy", "hex", 8, signed=True),
             "viewangle": Cell("viewangle", "hex", 8),
             "mode": Cell("mode", "hex", 1),
             # M7 P1.5: the skill menu's screen and highlight, persisted like `mode`
             "menu_scr": Cell("menu_scr", "hex", 1), "menu_sel": Cell("menu_sel", "hex", 1),
             # M8 (doomfj.automap): the map page's state nibble, on a map with the page (OPTIONAL elsewhere)
             "amap": Cell("amap", "hex", 1)}
    for k in ("kb_f", "kb_b", "kb_l", "kb_r", "kb_u"):
        cells[k] = Cell(k, "hex", 1)
    cells["dstate"] = Cell("dstate", "hex", 1, count=ndoors, array=True)
    cells["ddir"] = Cell("ddir", "hex", 1, count=ndoors, array=True)
    cells["dsub"] = Cell("dsub", "hex", 1, count=ndoors, array=True)
    cells["dwait"] = Cell("dwait", "hex", WAIT_NIBBLES, count=ndoors, array=True)
    cells["dreq"] = Cell("dreq", "hex", 1, count=ndoors, array=True)
    cells["pcard"] = Cell("pcard", "hex", 1)
    cells["wfired"] = Cell("wfired", "hex", 1, count=max(nwalk, 1), array=True)
    cells["lvdone"] = Cell("lvdone", "hex", 1)            # M7 P2a.2: the level is done
    cells["pusedn"] = Cell("pusedn", "hex", 1)            # ...and use held last tic
    # M7 P2b: the movers -- each lift's four door-shaped cells and its trigger, and the switch
    for name in ("lstate", "ldir", "lsub", "lreq"):
        cells[name] = Cell(name, "hex", 1, count=nlift, array=True)
    cells["lwait"] = Cell("lwait", "hex", WAIT_NIBBLES, count=nlift, array=True)
    # M8 F1.3: the fswitch VECTOR on a map in the wide layout (movers.fswitch_nibbles: each floor group's state, then
    # its step timer, a nibble each -- read as a tuple, movers.MoverPhase's `switched`); E1M1's one nibble, an int
    cells["fswitch"] = Cell("fswitch", "hex", 1, count=_fswitch_count())
    # M7 P3.1: the monsters' cells, `nmon` slots (monstercode.monster_decls, the schema's widths)
    if nmon:
        cells["mon_state"] = Cell("mon_state", "hex", 2, count=nmon, array=True)
        for name in ("mon_tics", "mon_facing", "mon_active"):
            cells[name] = Cell(name, "hex", 1, count=nmon, array=True)
        # M7 P3.2a: the wake mode's cells; `thseen` is per monster SLOT (nmon), the render's marks
        for name in ("mon_target", "mon_reaction", "mon_movedir"):
            cells[name] = Cell(name, "hex", 1, count=nmon, array=True)
        if fight:                       # M7 P8a I: 0 none, 1 the player, 2 + slot (docs/gp-final-plan.md 4.1)
            cells["mon_target"] = Cell("mon_target", "hex", sn, count=nmon, array=True)
        cells["mon_threshold"] = Cell("mon_threshold", "hex", 2, count=nmon, array=True)
        cells["sched_cursor"] = Cell("sched_cursor", "hex", sn)
        cells["thseen"] = Cell("thseen", "hex", 1, count=nmon, array=True)     # per SLOT, written by the render
        # M7 P3.2b: the chase's per-slot cells (monstercode.p32b_decls)
        for name, width in (("mon_movecount", 2), ("mon_rng", 2), ("mon_floorz", 4), ("msec", _sec_nibbles())):
            cells[name] = Cell(name, "hex", width, count=nmon, array=True)
        cells["mon_justattacked"] = Cell("mon_justattacked", "hex", 1, count=nmon, array=True)   # M7 P3.2c
        cells["mon_health"] = Cell("mon_health", "hex", 3, count=nmon, array=True)               # M7 P4.2a: the damage
        cells["mon_ambush"] = Cell("mon_ambush", "hex", 1, count=nmon, array=True)               # M7 P4.2b: the noise
        cells["snd_alert"] = Cell("snd_alert", "hex", 1, count=_nsound())
        for name in ("mon_shootable", "mon_solid", "mon_justhit"):
            cells[name] = Cell(name, "hex", 1, count=nmon, array=True)
    # M7 P3.2b: the runtime things' positions and leaves (THING_PERSIST), `nrt` of them, 16 nibbles each
    # M7 P4.1: the player's weapon -- one cell each, `wp_own` the owned flags as one value (P9: five, the launcher's
    # last: weaponcode.WEAPONS), `wp_frm` two nibbles (P9: the launcher's frames made 17 -- weaponcode.FRAME_NIBBLES)
    from doomfj import weaponcode as _WC
    for name, width in (("wp_rdy", 1), ("wp_pend", 1), ("wp_st", 2), ("wp_tics", 1), ("wp_sy", 2), ("fl_st", 2), ("fl_tics", 1), ("wp_rf", 2), ("wp_ad", 1), ("am_clip", 3), ("am_shell", 3), ("wp_own", len(_WC.WEAPONS)), ("rng_pl", 2), ("wp_frm", _WC.FRAME_NIBBLES), ("fl_frm", 1)):
        cells[name] = Cell(name, "hex", width)
    from doomfj.world import AIM_COLUMNS                             # issue #119 item 6: ONE definition
    cells["aim_sid"] = Cell("aim_sid", "hex", sn, count=AIM_COLUMNS)  # M7 P4.2a: the aim window (doomfj.aimcode)
    # M7 P5 (docs/gp-p5-interface.md, "the cells' units"; monsters.MonsterPhase.hurt_state / proj_state / fx_state):
    # the player's health (12 bits, read unsigned -- the oracle masks), armor, armor type, damage count, death, and
    # the palette the last present showed (hurtcode); the fireball pool and the blood pool (projcode), rng_fx
    for name, width in (("p_hp", 3), ("p_ar", 2), ("p_at", 1), ("p_dc", 2), ("p_dead", 1), ("pal_cur", 1),
                        ("rng_fx", 2), ("p_atk", sn)):                     # M7 P7: p_atk, 0 or 1 + the slot
        cells[name] = Cell(name, "hex", width)
    from doomfj.world import FIREBALL_POOL, FX_POOL
    for pool, n in (("pj", FIREBALL_POOL), ("fx", FX_POOL)):
        cells[pool + "_act"] = Cell(pool + "_act", "hex", 1, count=n, array=True)
        for name, width in (("_x", 8), ("_y", 8), ("_st", 2), ("_ti", 1)) + ((("_mx", 8), ("_my", 8), ("_src", sn))
                                                                             if pool == "pj" else ()):
            cells[pool + name] = Cell(pool + name, "hex", width, count=n, array=True)
    if nrt:
        cells["thpos_rt"] = Cell("thpos_rt", "hex", 16, count=nrt, array=True)
        cells["thss_rt"] = Cell("thss_rt", "hex", 16, count=nrt, array=True)
    # M7 P6 / P7 (docs/gp-p67-interface.md 4.5): the loot, the barrels, the drops, the game's cells -- each group an
    # OPTIONAL_GROUP (a binary before P6 has none of them); widths and counts are the cells' units
    # (monsters.MonsterPhase.loot_state / barrel_state / game_state)
    for name, width in (("p_bc", 2), ("p_str", 4), ("p_bp", 1), ("am_misl", 3), ("am_cell", 3), ("dr_live", 2),
                        ("rng_wd", 2), ("lvtime", 5), ("g_rs", 1), ("g_skill", 1)):     # P10: lvtime 5 nibbles
        cells[name] = Cell(name, "hex", width)
    # P10: the menu's `g_live`, and the stats (statcode.PERSIST; MonsterPhase.game_state's units)
    cells["g_live"] = Cell("g_live", "hex", 1)
    # M8 (gates-ready): the emitter's width, never a copied literal -- M8 C2: statcode.count_nibbles, by the map
    for name, width in (("st_kill", cn), ("st_item", cn), ("st_secn", 1)):
        cells[name] = Cell(name, "hex", width)
    cells["st_secm"] = Cell("st_secm", "hex", 1, count=_nsecret())
    ndrop, nbar = _loot_counts()
    cells["mdrop"] = Cell("mdrop", "hex", 1, count=ndrop, array=True)
    for name, width in (("bar_st", 2), ("bar_ti", 1), ("bar_hp", 2), ("bar_solid", 1)):
        cells[name] = Cell(name, "hex", width, count=nbar, array=True)
    # M7 P6: `thvis` (every game binary has it -- M14.5 / P1.5 / P2a.1 write it; no gate read it): 2 nibbles a
    # slot, the baked vanishable things' slots, then (P6) one per runtime pickup (monsters.MonsterViews.vis_state).
    # Asked for only with its count (`nthvis`: MonsterViews.nvis), which a binary before P6 does not have
    if nthvis:
        cells["thvis"] = Cell("thvis", "hex", 2, count=nthvis, array=True)
    # M7 P8a (V, docs/gp-final-plan.md 4.1; monsters.MonsterPhase.p8a_state documents the units): P6+P7's turn flag,
    # the sink, knockback's cells (the per-slot ones only with `nmon`), infighting's barrel source -- each group an
    # OPTIONAL_GROUP (a binary built without the rule has none of its labels)
    for name, width in (("p_tnh", 1), ("p_vd", 2), ("p_kmx", 8), ("p_kmy", 8), ("kb_live", sn)):
        cells[name] = Cell(name, "hex", width)
    if nmon:
        for name, width in (("mkx", 8), ("mky", 8), ("mfx", 4), ("mfy", 4)):
            cells[name] = Cell(name, "hex", width, count=nmon, array=True)
    cells["pj_z"] = Cell("pj_z", "hex", 4, count=FIREBALL_POOL)
    cells["bar_src"] = Cell("bar_src", "hex", sn, count=nbar, array=True)
    cells["p_rct"] = Cell("p_rct", "hex", 2)          # M8 L4 (monsters.MonsterPhase.p8a_state: 0..18)
    cells["tp_w1"] = Cell("tp_w1", "hex", 1, count=_nonce())   # M8 C5: a W1 monster teleport's latch, 0 / 1
    # M8 (doomfj.lightcode; MonsterPhase.p8a_state's units): a state nibble and a 2-nibble count a thinker, the stream
    cells["ltst"] = Cell("ltst", "hex", 1, count=_nlight())
    cells["ltct"] = Cell("ltct", "hex", 2, count=_nlight())
    cells["rng_lt"] = Cell("rng_lt", "hex", 2)
    # M8: the switch textures (MonsterPhase.switch_state's units; a map without them declares neither label: OPTIONAL)
    from doomfj.switches import BUTTON_NIBBLES
    nsw, nsr = _nswitch()
    cells["swpr"] = Cell("swpr", "hex", 1, count=max(nsw, 1), array=True)
    cells["swtm"] = Cell("swtm", "hex", BUTTON_NIBBLES, count=max(nsr, 1), array=True)
    # M8 C6 (MonsterPhase.p8a_state's units): the timed powers' counters, 3 nibbles each (OPTIONAL: their maps only)
    from doomfj.powers import NIBBLES as _PWN
    cells["p_inv"] = Cell("p_inv", "hex", _PWN)
    cells["p_rad"] = Cell("p_rad", "hex", _PWN)
    # M8 C8 (doomfj.soulcode.PERSIST; MonsterPhase.soul_state's units): the lost souls, one row each (OPTIONAL: a map
    # without a soul declares none of them)
    nsk = max(1, len(getattr(_idle_world(), "soul_slots", ())))
    for name, width in (("sk_fly", 1), ("sk_inf", 1), ("sk_z", 8), ("sk_momz", 8), ("sk_ceil", 4)):
        cells[name] = Cell(name, "hex", width, count=nsk, array=True)
    return cells


from doomfj.monsters import view_drop_kw                                     # noqa: E402,F401  (M7 P8a)


# M8 (docs/level-pipeline.md 1): the per-map cell counts below came from `World()` with NO map -- E1M1's, whatever map
# the gate's oracle was on. They now come from THE map the process's oracles use (`Oracle.__init__` registers it;
# DEFAULT_MAP before any oracle), and a process whose oracles use two maps is refused rather than sized for one.
_ORACLE_MAPS: set = set()
_IDLE_WORLDS: dict = {}


def _counts_map() -> tuple:
    """(wad, mapname) the cell counts are taken from"""
    maps = {m for _w, m in _ORACLE_MAPS}
    assert len(maps) <= 1, "probe: oracles on several maps %s -- the game cells are sized per map" % sorted(maps)
    return next(iter(_ORACLE_MAPS)) if _ORACLE_MAPS else (DEFAULT_WAD, DEFAULT_MAP)


def _idle_world():
    """the counts map's World (idle monsters), built once"""
    wad, mapname = _counts_map()
    if (wad, mapname) not in _IDLE_WORLDS:
        from doomfj.wad import WadFile
        from doomfj.world import World
        _IDLE_WORLDS[wad, mapname] = World(WadFile.from_path(str(ROOT / wad)), mapname, monsters="idle")
    return _IDLE_WORLDS[wad, mapname]


_FSWITCH: dict = {}


def _fswitch_count() -> int:
    """M8 F1.3: the counts map's fswitch nibbles (movers.fswitch_nibbles: 1 on E1M1, 2 x the floor groups on E1M2)"""
    wad, mapname = _counts_map()
    if (wad, mapname) not in _FSWITCH:
        from doomfj import movers as MV
        from doomfj.wad import WadFile
        mw = WadFile.from_path(str(ROOT / wad))
        _FSWITCH[wad, mapname] = MV.fswitch_nibbles(MV.floor_groups(mw.sectors(mapname), mw.linedefs(mapname),
                                                                    mw.sidedefs(mapname)))
    return _FSWITCH[wad, mapname]


def _fswitch_zero():
    """M8 F1.3: the fswitch cells at the level start, as `game_cells` reads them -- E1M1's one nibble 0, the wide
    layout's vector of zeros"""
    n = _fswitch_count()
    return 0 if n == 1 else (0,) * n


def _loot_counts() -> tuple:
    """M7 P6: (droppers, barrels) -- `mdrop`'s and the barrel cells' counts, from the model"""
    from doomfj.monsters import droppers
    w = _idle_world()
    return len(droppers(w)), w.layout.nbarrel


def _nlight() -> int:
    """M8: the animated sector light thinkers (World.light_thinkers) -- `ltst` / `ltct`'s count (one at least: a map
    without them has no such label, an OPTIONAL group)"""
    return max(1, len(_idle_world().light_thinkers))


def _nonce() -> int:
    """M8 C5: the W1 monster teleports (World.tele_once) -- `tp_w1`'s count (one at least: a map without them has no
    such label, an OPTIONAL group)"""
    return max(1, len(_idle_world().tele_once))


def _nsecret() -> int:
    """P10: the secret sectors (World.secret_sectors) -- `st_secm`'s count"""
    return max(1, len(_idle_world().secret_sectors))


def _slot_nibbles() -> int:
    """M8 C2 (docs/c2-slot-ids.md): a monster / barrel slot id's width (world.slot_nibbles) -- aim_sid, mon_target
    (infighting), sched_cursor, p_atk, pj_src, kb_live, bar_src: 2 on E1M1 / E1M2, 3 past 254 slots"""
    from doomfj.world import slot_nibbles
    return slot_nibbles(_idle_world().layout)


def _count_nibbles() -> int:
    """M8 C2: st_kill / st_item's width (statcode.count_nibbles: 3 when the map's monsters or pickups pass a byte)"""
    from doomfj.statcode import count_nibbles
    return count_nibbles(_idle_world())


def _sec_nibbles() -> int:
    """M8 L1: the sector-id width (World.sec_nibbles) -- `msec`'s cell width"""
    return _idle_world().sec_nibbles


def _nswitch() -> tuple:
    """M8: (latched switches, SR ones) on the counts map (World.switch_cells / switch_sr; (0, 0) without SWITCH_TEX)"""
    w = _idle_world()
    return len(w.switch_cells), len(w.switch_sr)


def _nsound() -> int:
    """M7 P4.2b: the sound nodes (World.layout.nsound) -- `snd_alert`'s count"""
    return _idle_world().layout.nsound


def wfired_value(fired) -> object:
    """the `wfired` cell's reading for a per-trigger tuple: a probe reads a one-element cell as a
    scalar (and the fj declares at least one element)"""
    fired = tuple(fired)
    return fired if len(fired) > 1 else (fired[0] if fired else 0)


KEYS_UP = {"kb_f": 0, "kb_b": 0, "kb_l": 0, "kb_r": 0, "kb_u": 0}


def palette_sha(wad, index: int) -> str:
    """M7 P5: the sha1[:12] `ProbeScreen` records for a present that shows `wad`'s PLAYPAL[index] -- the oracle's side
    of `RunResult.palettes` (combat.palette_index on a world frame, 0 on a menu frame)"""
    return hashlib.sha1(bytes(b for rgb in wad.playpal(index) for b in rgb)).hexdigest()[:12]


class Oracle:
    """the reference model as the gates use it: the static world, the render keywords of
    m2_std_gate/m3_gate, door POSES, and the door-aware stepper (onewalk.DoorSim = the M2 order)"""

    from doomfj.reference_model import GAME_RENDER_KW as _GRK
    RENDER_KW = dict(_GRK)          # the ONE game-tier keyword set (reference_model, PR #87)

    def __init__(self, wad=DEFAULT_WAD, asset=DEFAULT_ASSET, mapname=DEFAULT_MAP):
        from doomfj.config import Config
        from doomfj.doors import door_states
        from doomfj.reference_model import ReferenceModel, build_scene, spawn_state
        from doomfj.wad import WadFile
        self.mw = WadFile.from_path(str(ROOT / wad))
        self.art = WadFile.from_path(str(ROOT / asset))
        self.mapname = mapname
        _ORACLE_MAPS.add((wad, mapname))           # M8: game_cells' per-map counts follow the oracle's map
        # M7 P4.0: the GAME tier's config -- the 84-row view under the status bar (config.GAME_CFG)
        from doomfj.config import GAME_CFG
        self.rm = ReferenceModel(GAME_CFG)
        self.secs = self.mw.sectors(mapname)
        self.lds, self.sds = self.mw.linedefs(mapname), self.mw.sidedefs(mapname)
        self.door_order = sorted(door_states(self.secs, self.lds, self.sds))
        self.spawn = spawn_state(self.mw, mapname)
        self._scenes = {((), ()): build_scene(self.mw, self.mw, mapname)}
        # M7 P1.5: the game tier boots at BOOT_SKILL's level start; the oracle hides what it
        # does not spawn (things.skill_hidden, the set the emitter baked from)
        from doomfj.things import skill_hidden
        from doomfj.wall_renderer import BOOT_SKILL
        self.hidden = skill_hidden(self.rm, self.mw.things(mapname), self.art, BOOT_SKILL)

    @property
    def ndoors(self):
        return len(self.door_order)

    @property
    def automap(self):
        """M8: the map's page (doomfj.automap.Pages), None on a map without it -- its main menu has MAP, its help M"""
        if not hasattr(self, "_automap"):
            from doomfj.automap import pages_for
            self._automap = pages_for(self.mw, self.mapname, bytes(b for rgb in self.mw.playpal(0) for b in rgb))
        return self._automap

    @property
    def lift_order(self):
        """M7 P2b: the lifts (doomfj.movers), in sector order"""
        from doomfj.movers import lift_states
        return sorted(lift_states(self.secs, self.lds, self.sds))

    @property
    def nmon(self):
        """M7 P3.1: the monster slots of the union image (world.World's layout)"""
        if getattr(self, "_nmon", None) is None:
            from doomfj.world import World
            self._nmon = World(self.mw, self.mapname).layout.nmon
        return self._nmon

    @property
    def nlift(self):
        return len(self.lift_order)

    @property
    def nwalk(self):
        """M7 P2a.1: the walk-over triggers (doors.walkover_triggers), one wfired bit each -- M8 C3: and the S1
        switch latches' after them (doors.wfired_count: the cell's count, as the emitter declares it)"""
        from doomfj.doors import wfired_count
        return wfired_count(self.secs, self.lds, self.sds, self.mw.vertexes(self.mapname))

    def known_pristine(self) -> dict:
        """what the game tier BAKES, from sources independent of the binary: the WAD's player
        start, the menu mode, every key up, every door shut and idle (doors.initial_states) --
        and M7 P1.5's menu cells, which Probe.check_known skips on a binary that predates them"""
        from doomfj.doors import IDLE
        nd = self.ndoors
        from doomfj.wall_renderer import BOOT_MENU_SKILL, SKILLS
        # P10: the skill screen's highlight boots at MEDIUM (BOOT_MENU_SKILL), and no game is in progress
        return {"viewx": self.spawn.x, "viewy": self.spawn.y, "viewangle": self.spawn.angle,
                "mode": 1, "menu_scr": 0, "menu_sel": SKILLS.index(BOOT_MENU_SKILL), "g_live": 0, **KEYS_UP,
                "dstate": (0,) * nd, "ddir": (IDLE,) * nd, "dsub": (0,) * nd, "dwait": (0,) * nd,
                # M7 P2a.1: no press pending, no card, no trigger fired
                "dreq": (0,) * nd, "pcard": 0, "wfired": wfired_value((0,) * self.nwalk),
                # M7 P2a.2: the level not done; use counts as held (G_PlayerReborn)
                "lvdone": 0, "pusedn": 1,
                # M7 P2b: every lift at its top, idle; the switch not fired
                "lstate": (0,) * self.nlift, "ldir": (0,) * self.nlift, "lsub": (0,) * self.nlift,
                "lwait": (0,) * self.nlift, "lreq": (0,) * self.nlift, "fswitch": _fswitch_zero()}

    def door_pose(self, dstate: tuple) -> dict:
        """cells that hold every door STILL at `dstate` for a frame: idle, no timer -- door_tic
        leaves (k, IDLE, 0, 0) unchanged when use is not pressed"""
        from doomfj.doors import IDLE
        nd = self.ndoors
        return {"dstate": tuple(dstate) if dstate else (0,) * nd, "ddir": (IDLE,) * nd,
                "dsub": (0,) * nd, "dwait": (0,) * nd, "dreq": (0,) * nd}

    def scene_for(self, dstate: tuple = (), movers=None):
        """the RENDER scene with the doors at `dstate` (a tuple in door_order); shut if empty.
        M7 P2b: `movers` = `{sector: (floor, ceil)}` of the movers off their stored floors"""
        from doomfj.doors import heights_for_states
        from doomfj.reference_model import build_scene
        key = tuple(dstate) if dstate and any(dstate) else ()
        mkey = tuple(sorted((movers or {}).items()))
        if (key, mkey) not in self._scenes:
            h = heights_for_states(self.secs, self.lds, self.sds,
                                   {si: k for si, k in zip(self.door_order, key)})
            self._scenes[(key, mkey)] = build_scene(self.mw, self.mw, self.mapname,
                                                    {**h, **(movers or {})})
        return self._scenes[(key, mkey)]

    def render(self, x, y, angle, dstate: tuple = (), hidden_extra=(), movers=None,
               views=None, seen_out=None, positions=None, screen_kw=None, aim_things=None, aim_out=None,
               mobiles=None, card=None, removed=None, barrel_views=None, skill=None, view_drop=0,
               sector_lights=None, wall_scroll=0, switch_on=None) -> bytes:
        """`hidden_extra`: drawable indices gone too (M7 P2a.1: the blue card, once taken);
        `movers`: M7 P2b, the movers' heights (`scene_for`); `views`: M7 P3.1, a drawable-order
        `thing_views` list (`monster_views`), None for every thing's type art.
        M7 P4.0: the GAME SCREEN -- the view with the weapon over it and the status bar below
        (`hud.GameScreen`); the bar's card is lit when `card` (the player OWNS it: `pcard`, the cell the binary's bar
        reads -- hudcode.VALUE_CELLS) and, when `card` is None, when the card is gone from the world (`hidden_extra`
        names the card and nothing else -- P2a.1's one use of it). The two agree in play; a gate that POKES pcard
        without taking the card (p2a S3) must pass `card`.
        M7 P5: `mobiles` -- `monsters.MonsterPhase.mobiles()`, the fireballs and the blood (M7 P6: and the drops).
        M7 P6: `removed` -- the drawables the game removed (`monster_removed`: the pickups taken, the barrels gone),
        and `barrel_views` (`monster_barrel_views`: each standing barrel's frame); both opt-in (render_wall_frame's
        `thing_removed` / `barrel_views`). A gate that passes `removed` passes `card` too (the bar's card).
        M7 P6+P7 (2026-10-07): `skill` -- the skill the game is AT (the model world's `ws.skill`): its absent set is
        hidden instead of BOOT_SKILL's (`self.hidden`). A NEW GAME or a restart at another skill spawns other things;
        drawn with the boot skill's set the oracle drew (and SAW) monsters the binary's skill leaf lists do not hold --
        fight F5 / die D4s at medium (the imp, slot 23) and die D5 at easy (the hard trio 21-23, and not slot 50).
        None keeps BOOT_SKILL's set.
        M7 P8a (V): `view_drop` -- the dying view's sink this frame (`MonsterPhase.view_drop`, map units, package A's
        `render_wall_frame(view_drop=)`); 0 draws today's call unchanged (the keyword is not passed).
        M8: `sector_lights` -- the world's animated sector lights (`World.lights_now`; a map whose lights animate, E1M2:
        an E1M2 scenario set passes it); None draws today's call unchanged.
        M8: `wall_scroll` -- the scrolling wall's slide this frame (`MonsterPhase.wall_scroll`, doomfj.scrollcode); 0
        (E1M1, or a map without special 48) is not passed.
        M8: `switch_on` -- the switch lines showing their other texture (`MonsterPhase.switch_kw`'s set, doomfj.switches);
        empty or None draws today's call unchanged."""
        from doomfj.reference_model import SimState
        hidden = self.hidden if skill is None else self.hidden_at(skill)
        view = bytes(self.rm.render_wall_frame(SimState(x, y, angle, self.mapname),
                                               self.scene_for(dstate, movers), sprite_wad=self.art,
                                               thing_hidden=set(hidden) | set(hidden_extra),
                                               thing_views=views, seen_out=seen_out,
                                               thing_positions=positions,              # M7 P3.2b
                                               aim_things=aim_things, aim_out=aim_out,  # M7 P4.2a
                                               mobiles=mobiles,                         # M7 P5
                                               thing_removed=removed, barrel_views=barrel_views,   # M7 P6
                                               **({"view_drop": view_drop} if view_drop else {}),   # M7 P8a
                                               **({"sector_lights": sector_lights} if sector_lights else {}),  # M8
                                               **({"wall_scroll": wall_scroll} if wall_scroll else {}),   # M8
                                               **({"switch_on": frozenset(switch_on)} if switch_on else {}),   # M8
                                               **self.RENDER_KW))
        # M7 P4.1: `screen_kw` = monsters.MonsterPhase.screen_kw() -- the weapon's frame and the bar's values
        return self.screen.frame(view, card=bool(hidden_extra) if card is None else bool(card), **(screen_kw or {}))

    def hidden_at(self, skill: int) -> frozenset:
        """M7 P6+P7: the drawables a game at `skill` does not spawn (things.skill_hidden; BOOT_SKILL's is `hidden`)"""
        from doomfj.things import skill_hidden
        cache = self.__dict__.setdefault("_hidden_at", {})
        if skill not in cache:
            cache[skill] = skill_hidden(self.rm, self.mw.things(self.mapname), self.art, skill)
        return cache[skill]

    @property
    def screen(self):
        """M7 P4.0: the oracle's game screen (built once: it bakes the weapon's runs)"""
        if getattr(self, "_screen", None) is None:
            from doomfj.hud import GameScreen
            from doomfj.wall_renderer import plasma_game_on      # M8 C6: the rifle's frames (E1M6, E1M9)
            self._screen = GameScreen(self.rm, self.mw, self.art, self.secs, plasma=plasma_game_on(self.mw, self.mapname))   # the palette the build bakes: the map wad's
        return self._screen

    # -- M7 P3.1: the monsters' views (doomfj.monsters.MonsterViews, the one mapping) -------------
    def _mv(self, world):
        if getattr(self, "_mviews", None) is None:
            from doomfj.monsters import MonsterViews
            self._mviews = MonsterViews(self.rm, self.mw, self.mapname, self.art, world)
        return self._mviews

    def monster_views(self, phase, x16, y16) -> list:
        """`render(views=)` for a `monsters.MonsterPhase` seen from (x16, y16)"""
        return self._mv(phase.world)(phase, x16, y16)

    def monster_positions(self, phase) -> list:
        """M7 P3.2b: `render(positions=)` -- every drawable where it stands, the monsters where the phase has them"""
        return self._mv(phase.world).positions(phase)

    def monster_rt(self, phase) -> dict:
        """M7 P3.2b: the runtime things' thpos_rt / thss_rt as the probe reads them (M7 P6: and `thvis`, once the
        player loots -- MonsterViews.rt_state)"""
        return self._mv(phase.world).rt_state(phase)

    def monster_removed(self, phase) -> list:
        """M7 P6: `render(removed=)` -- the drawables the game removed (MonsterViews.hidden)"""
        return self._mv(phase.world).hidden(phase)

    def monster_barrel_views(self, phase) -> dict:
        """M7 P6: `render(barrel_views=)` -- each standing barrel's frame (MonsterViews.barrel_views)"""
        return self._mv(phase.world).barrel_views(phase)

    @property
    def player_mode(self) -> str:
        """M7 P6: the player mode this oracle's game tier is at -- wall_renderer.PLAYER_MODE, unless a gate's
        --oracle-only run set another (`player_mode = ...`)"""
        if getattr(self, "_pmode", None) is None:
            from doomfj.wall_renderer import PLAYER_MODE
            return PLAYER_MODE
        return self._pmode

    @player_mode.setter
    def player_mode(self, mode: str) -> None:
        from doomfj.world import PLAYER_MODES
        assert mode in PLAYER_MODES, mode
        self._pmode = mode

    @property
    def nthvis(self) -> int:
        """M7 P6: `game_cells(nthvis=)` -- the thvis slots the probe reads once the player loots (MonsterViews.nvis),
        0 before (the cell is not read)"""
        from doomfj.monsters import MonsterPhase
        from doomfj.wall_renderer import MONSTER_MODE
        from doomfj.world import player_loots
        if not player_loots(self.player_mode):
            return 0
        ph = MonsterPhase(self.mw, self.mapname, mode=MONSTER_MODE, rm=self.rm, player=self.player_mode)
        return self._mv(ph.world).nvis

    @property
    def nrt(self) -> int:
        """M7 P3.2b: the runtime things (the index space of thpos_rt / thss_rt).
        M7 P5: and the mobile rows after them when the game tier's modes have mobiles (monsters.mobile_rows)"""
        from doomfj.monsters import MonsterPhase
        from doomfj.wall_renderer import MONSTER_MODE
        ph = MonsterPhase(self.mw, self.mapname, mode=MONSTER_MODE, rm=self.rm, player=self.player_mode)
        return self._mv(ph.world).nrows(ph)

    def palette_sha(self, index: int) -> str:
        """M7 P5: what `GameBinary.run`'s screen records at a present showing PLAYPAL[index] -- the ASSET wad's
        (`self.art`, freedoom1.wad: the fixture map wad carries palette 0 alone, and its palette 0 is the asset
        wad's byte for byte; hurtcode bakes playpal<k> from the asset wad) -- a menu frame shows index 0"""
        return palette_sha(self.art, index)

    def monster_drawable(self, world) -> list:
        from doomfj.monsters import MonsterViews
        return MonsterViews(self.rm, self.mw, self.mapname, self.art, world).mdi

    def menu_picture(self, scr: int, sel: int, live: int, stats=None) -> bytes:
        """P10: any menu state's picture -- wall_renderer.menu_screen_pixels, the one mapping (the main menu by
        `live`'s variant; LEVEL COMPLETE's `stats` = (nsecret, digits))"""
        from doomfj.menu import palette_colours
        from doomfj.wall_renderer import menu_screen_pixels, plasma_game_on
        colours = palette_colours(bytes(b for rgb in self.mw.playpal(0) for b in rgb))
        return bytes(menu_screen_pixels(self.rm.cfg, colours, scr, sel, live, stats,
                                        automap=self.automap,                          # M8: MAP, the help's M
                                        plasma=plasma_game_on(self.mw, self.mapname)))   # M8 C6: the help's key 6

    def menu_frame(self) -> bytes:
        """m3_gate's menu picture"""
        from doomfj.menu import palette_colours, pixels
        from doomfj.wall_renderer import DEFAULT_MENU, menu_entries_for
        cfg = self.rm.cfg
        colours = palette_colours(bytes(b for rgb in self.mw.playpal(0) for b in rgb))
        return bytes(pixels(cfg.VIEW_W, cfg.VIEW_H, menu_entries_for(DEFAULT_MENU, self.automap is not None), 2,
                            colours))                                                  # M8: MAP on its maps

    def door_states_tuple(self, ds: dict) -> tuple:
        return tuple(ds[si][0] for si in self.door_order)


def px_diff(a: bytes, b: bytes) -> int:
    return sum(1 for p, q in zip(a, b) if p != q) + abs(len(a) - len(b))


# ================================================================================================
# the controls (R9)
# ================================================================================================

class _FakeMemory:
    """a word dict with the device-memory interface, for the codec's offline control"""

    def __init__(self, words=None):
        self.words = dict(words or {})

    def read_word(self, a):
        return self.words.get(a, 0)

    def write_word(self, a, v):
        self.words[a] = v & 0xFFFFFFFF


def codec_selftest(check) -> None:
    """C-1, no binary: the codec against a hand-built image whose layout is stated independently
    (a nibble v at jump word `v << 6`, a byte b at `b << 6`, flip words 0)"""
    dw = 64
    img = _FakeMemory()
    base = {"num": 100 * dw, "one": 108 * dw, "arr": 109 * dw, "byt": 112 * dw, "wid": 116 * dw, "end": 118 * dw}
    val = 0xFE600000

    def pin(i):                                           # a blocked cell's BASE (bits 16+)
        return (0xAA70 + 3 * i) << 16
    for i in range(8):                                    # num: hex.vec 8 = 0xFE600000, pinned
        img.words[(base["num"] + i * dw) // 32 + 1] = pin(i) | ((val >> (4 * i)) & 0xF) << 6
    img.words[base["one"] // 32 + 1] = 1 << 6             # one: hex.vec 1 = 1, base 0
    for i, v in enumerate((3, 0, 9)):                     # arr: three 1-nibble entries
        img.words[(base["arr"] + i * dw) // 32 + 1] = v << 6
    for i, v in enumerate((0xA5, 0x00, 0xFF, 0x3C)):      # byt: four byte cells
        img.words[(base["byt"] + i * dw) // 32 + 1] = v << 6
    for i, v in enumerate((0xABC, 0x100)):                # wid: two 12-bit list cells (M8 F1.5, kind 'cell' n=3)
        img.words[(base["wid"] + i * dw) // 32 + 1] = v << 6
    table = LabelTable(base, array("Q", sorted(base.values())), "<synthetic>")
    wide = Probe({"wid": Cell("wid", "cell", 3, count=2)}, table, strict=False)
    wide.attach(img, core=None)
    check("C-1 codec: a 12-bit cell ('cell', n=3) reads its planted 0xABC / 0x100",
          wide.read_cells() == {"wid": (0xABC, 0x100)}, str(wide.read_cells()))
    as_byte = Probe({"wid": Cell("wid", "byte", count=2)}, table, strict=False)
    as_byte.attach(img, core=None)
    check("C-1 codec negative: the same cells read as 'byte' are NOT those values (0xBC / 0x00)",
          as_byte.read_cells() == {"wid": (0xBC, 0x00)}, str(as_byte.read_cells()))
    wide.write_cells({"wid": (0x123, 0xFFF)})
    check("C-1 codec: a 12-bit cell written lands at value << 6 and reads back",
          wide.read_cells() == {"wid": (0x123, 0xFFF)} and img.words[base["wid"] // 32 + 1] == 0x123 << 6)
    cells = {"num": Cell("num", "hex", 8, signed=True), "one": Cell("one", "hex", 1),
             "arr": Cell("arr", "hex", 1, count=3), "byt": Cell("byt", "byte", count=4),
             "raw": Cell("one", "raw", index=1)}
    p = Probe(cells, table)
    p.attach(img, core=None)
    want = {"num": val - (1 << 32), "one": 1, "arr": (3, 0, 9), "byt": (0xA5, 0, 0xFF, 0x3C),
            "raw": 1 << 6}
    check("C-1 codec: a hand-laid image decodes to its stated values", p.read_cells() == want,
          str(p.read_cells()))
    p.write_cells({"num": -2, "arr": (15, 1, 0), "byt": (1, 2, 3, 4), "one": 0})
    check("C-1 codec: written values read back",
          p.read_cells(["num", "arr", "byt", "one"]) == {"num": -2, "arr": (15, 1, 0),
                                                         "byt": (1, 2, 3, 4), "one": 0})
    check("C-1 codec: ... and land at value << 6 in the jump words, bases and flip words kept",
          img.words[(base["num"] + 0 * dw) // 32 + 1] == pin(0) | 0xE << 6
          and img.words[(base["num"] + 7 * dw) // 32 + 1] == pin(7) | 0xF << 6
          and img.words[(base["byt"] + 3 * dw) // 32 + 1] == 4 << 6
          and all(img.words.get((base[k]) // 32, 0) == 0 for k in ("num", "arr", "byt")))
    img.words[(base["num"] + 2 * dw) // 32 + 1] ^= 1 << 20    # the program "moved" a base
    try:
        p.read_cells(["num"])
        check("C-1 codec negative: a base that drifted from the recorded one is a layout ERROR",
              False)
    except CellLayoutError:
        check("C-1 codec negative: a base that drifted from the recorded one is a layout ERROR",
              True)
    img.words[(base["num"] + 2 * dw) // 32 + 1] ^= 1 << 20
    img.words[base["one"] // 32] = 1                      # a non-zero FLIP word
    try:
        p.read_cells(["one"])
        check("C-1 codec negative: a non-zero flip word is a layout ERROR", False)
    except CellLayoutError:
        check("C-1 codec negative: a non-zero flip word is a layout ERROR", True)
    img.words[base["one"] // 32] = 0
    img.words[base["one"] // 32 + 1] = (1 << 6) | 1       # a stray bit outside the nibble field
    try:
        p.read_cells(["one"])
        check("C-1 codec negative: a stray jump-word bit (base 0 recorded) is a layout ERROR",
              False)
    except CellLayoutError:
        check("C-1 codec negative: a stray jump-word bit (base 0 recorded) is a layout ERROR",
              True)
    try:
        Probe({"num": Cell("num", "hex", 9)}, table)
        check("C-1 spec negative: a cell wider than its label's extent is refused", False)
    except ValueError:
        check("C-1 spec negative: a cell wider than its label's extent is refused", True)


def selftest(fjm: Path, labels_path: Path) -> int:
    import gamespeed as GS
    import m2_std_gate as gate
    import onewalk
    from doomfj.reference_model import ANGLE_TURN
    from doomfj.wall_renderer import STANDALONE_POLLS
    fails = []

    def check(name, cond, detail=""):
        print("  %-68s %s%s" % (name, "ok" if cond else "FAIL", ("  " + detail) if detail else ""),
              flush=True)
        if not cond:
            fails.append(name)

    print("probe selftest -- %s" % fjm, flush=True)
    codec_selftest(check)

    # ---- C0 the lock (no binary): a HELD lock times a second taker out; release deletes it ----
    tmp_lock = LOCK_PATH.with_name("gp_selftest.lock")
    if tmp_lock.exists():
        tmp_lock.unlink()
    with binary_lock("selftest-A", tmp_lock, poll_s=0.2, max_wait_s=1.0, quiet=True):
        try:
            with binary_lock("selftest-B", tmp_lock, poll_s=0.2, max_wait_s=0.6, quiet=True):
                timed_out = False
        except LockTimeout:
            timed_out = True
        check("C0 a HELD lock makes a second taker time out", timed_out)
    check("C0 the lock file is gone after release", not tmp_lock.exists())

    orc = Oracle()
    cells = game_cells(orc.ndoors, orc.nwalk, orc.nlift)
    cells["pclm"] = Cell("pclm", "byte", count=4, index=40)        # 4 byte cells of a byte array
    cells["kb_f_jw"] = Cell("kb_f", "raw", count=1, index=1)        # kb_f's raw JUMP word
    t = time.time()
    table = LabelTable.load(labels_path, {c.label for c in cells.values()})
    print("  label table: %d distinct addresses, %d probed labels, %.1f s"
          % (len(table.all_addrs), len(table.addrs), time.time() - t), flush=True)
    gb = GameBinary(fjm)
    print("  binary: %s sha256 %s, loaded in %.1f s" % (fjm.name, gb.sha[:16], gb.load_seconds),
          flush=True)
    known = orc.known_pristine()

    # ---- C3 the known-value check passes on the true table; a table shifted by one cell or one
    #      word is REJECTED ------------------------------------------------------------------------
    dm = gb.memory()
    for label, delta in (("the true table", 0), ("+1 cell", 2 * gb.width), ("-1 cell", -2 * gb.width),
                         ("+1 word", gb.width), ("-1 word", -gb.width)):
        gb.core.reset()
        p = Probe(cells, table.shifted(delta) if delta else table, gb.width)
        p.attach(dm, gb.core)
        bad = p.check_known(known)
        if delta == 0:
            check("C3 the TRUE table passes the known-value check", not bad,
                  "%d of %d known cells agree" % (len(known) - len(bad), len(known)))
        else:
            check("C3 a table shifted %s is REJECTED" % label, bool(bad),
                  "%d of %d known cells disagree, e.g. %s"
                  % (len(bad), len(known), (str(bad[0])[:60] if bad else "-")))

    # the scripted walk C1 runs: menu, enter, walk + turn, stop (m2_std_gate's events)
    walk = ([{"forward": True}] * 6 + [{"forward": True, "turn_left": True}] * 4
            + [{"turn_right": True}] * 3 + [{}] * 3)
    per_frame = [{} for _ in range(gate.MENU_FRAMES)] + walk
    events = GS.events_for(per_frame)
    nfr = len(per_frame)
    k_mut = gate.MENU_FRAMES + 5

    # ---- C1 IDENTITY WRITE-BACK changes nothing (ops AND pixels); a CHANGED write does ----------
    base = gb.run(nfr, events, Probe(cells, table, gb.width),
                  pre_run=lambda pr: pr.verify_known(known))

    def identity(pr, f):
        pr.write_cells(pr.read_cells())                # every cell, the raw word included
    p1 = Probe(cells, table, gb.width)
    p1.on_frame_start(identity)
    p1.on_present(identity)
    same = gb.run(nfr, events, p1)
    check("C1 identity write-back at every frame start AND present: ops identical",
          same.ops == base.ops, "%s vs %s" % (format(same.ops, ","), format(base.ops, ",")))
    check("C1 ... and all %d presented frames byte-identical" % nfr, same.frames == base.frames)

    def mutate(pr, f):
        if f == k_mut:
            v = pr.read_cells(["viewangle"])["viewangle"]
            pr.write_cells({"viewangle": (v + ANGLE_TURN) & 0xFFFFFFFF})
    pm = Probe(cells, table, gb.width)
    pm.on_frame_start(mutate)
    mut = gb.run(nfr, events, pm)
    first = next((i for i, (a, b) in enumerate(zip(mut.frames, base.frames)) if a != b), None)
    check("C1 negative: a CHANGED write (viewangle + one turn) is caught at its frame",
          first == k_mut and mut.ops != base.ops, "first differing frame %s (written at %d)"
          % (first, k_mut))

    # ---- C2 PLANTED VALUES read back, sit where the layout says, and do what the program says ----
    # C2a WORD kind (an 8-nibble 16.16 number): plant a far, fractional viewpoint.
    tx, ty, ta = (1272 << 16) + 0x8000, (-724 << 16) + 0x4000, 0x2E000000   # inside E1M1
    if orc.mapname != "E1M1":       # M8 (the gate-tool audit): another map's own spawn, fractional (E1M1's pose may be void)
        tx, ty = (orc.spawn.x & 0xFFFF0000) + 0x8000, (orc.spawn.y & 0xFFFF0000) + 0x4000
    got = {}

    def plant_view(pr, f):
        if f == k_mut:
            pr.write_cells({"viewx": tx, "viewy": ty, "viewangle": ta, **KEYS_UP})
            got["read"] = pr.read_cells(["viewx", "viewy", "viewangle"])
            got["jw"] = [pr.read_word(pr.jump_word("viewx", 0, i)) for i in range(8)]
            got["fw"] = [pr.read_word(pr.jump_word("viewx", 0, i) - 1) for i in range(8)]
            got["base"] = [pr.bases[pr.jump_word("viewx", 0, i)] for i in range(8)]
    p2 = Probe(cells, table, gb.width)
    p2.on_frame_start(plant_view)
    r2 = gb.run(k_mut + 1, [e for e in events if e.tic < k_mut * STANDALONE_POLLS], p2)
    check("C2a word: planted viewx/viewy/viewangle read back",
          got.get("read") == {"viewx": tx, "viewy": ty, "viewangle": ta}, str(got.get("read")))
    want_jw = [b | ((((tx & 0xFFFFFFFF) >> (4 * i)) & 0xF) << 6)
               for i, b in enumerate(got.get("base") or [0] * 8)]
    check("C2a word: viewx's 8 jump words are base | nibble<<6, flip words 0, bases kept",
          got.get("jw") == want_jw and got.get("fw") == [0] * 8,
          "jw %s" % [hex(v) for v in (got.get("jw") or [])][:3])
    d = px_diff(r2.frames[k_mut], orc.render(tx, ty, ta))
    check("C2a word: that frame IS the oracle's render of the planted viewpoint", d == 0,
          "%d px differ" % d)

    # C2b NIBBLE kind: mode=0 at frame 0 (the world, not the menu), kb_f=1 over frames 1..3.
    def plant_nib(pr, f):
        if f == 0:
            pr.write_cells({"mode": 0})
        elif f == 1:
            pr.write_cells({"kb_f": 1})
        elif f == 4:
            pr.write_cells({"kb_f": 0})
    p3 = Probe(cells, table, gb.width)
    p3.on_frame_start(plant_nib)
    views = []
    p3.on_present(lambda pr, f: views.append(pr.read_cells(["viewx", "viewy", "viewangle", "mode"])))
    r3 = gb.run(6, [], p3)
    dsim = onewalk.DoorSim()
    st = dsim.reset()
    ok_pix = ok_state = True
    for f in range(6):
        if 1 <= f < 4:
            st = dsim.step(st, {"forward": True})
        ok_state &= (views[f]["viewx"], views[f]["viewy"], views[f]["viewangle"],
                     views[f]["mode"]) == (st.x, st.y, st.angle, 0)
        ok_pix &= r3.frames[f] == orc.render(st.x, st.y, st.angle)
    check("C2b nibble: mode=0 planted at frame 0 -> a WORLD frame, byte-exact vs the oracle",
          r3.frames[0] == orc.render(orc.spawn.x, orc.spawn.y, orc.spawn.angle))
    check("C2b nibble: kb_f=1 planted -> 3 steps, state AND pixels = the oracle's, 6 frames",
          ok_pix and ok_state, "ends (%.1f, %.1f)" % (views[-1]["viewx"] / 65536,
                                                       views[-1]["viewy"] / 65536))

    # C2c RAW kind: kb_f's JUMP WORD written raw -- the whole word the nibble plant produces,
    #     base | 1 << 6 (a blocked build's cell has a base: see Probe._field) -- must be the same
    #     program run. MEASURED once (2026-09-26): writing the unblocked M1 layout instead, a bare
    #     1 << 6, into this pinned cell ended the run after ~1 frame (19,840,405 ops against
    #     125,870,339) -- the base is load-bearing, which is why the codec keeps it.
    def plant_raw(pr, f):
        w = pr.word_of("kb_f_jw")
        if f == 0:
            pr.write_cells({"mode": 0})
        elif f == 1:
            pr.write_word(w, pr.bases[w] | (1 << pr.dshift))
        elif f == 4:
            pr.write_cells({"kb_f_jw": pr.bases[w]})
    p4 = Probe(cells, table, gb.width)
    p4.on_frame_start(plant_raw)
    r4 = gb.run(6, [], p4)
    check("C2c raw: kb_f's jump word written raw = the nibble plant, pixels and ops",
          r4.frames == r3.frames and r4.ops == r3.ops,
          "ops %s vs %s" % (format(r4.ops, ","), format(r3.ops, ",")))

    # C2d BYTE kind: plant bytes into pclm at PRESENT (after the picture, before the M1 reset).
    # They must read back, sit at byte<<6, then be CLEARED BY THE PROGRAM'S OWN byte clear
    # (m1.zerobyte jumps through the stl byte table on the cell's value -- a byte in the wrong bits
    # would not come back as zero), and the frames after must equal an unplanted run's.
    blog = {}
    planted = (0xA5, 0x5A, 0xFF, 0x01)

    def zero_mode(pr, f):
        if f == 0:
            pr.write_cells({"mode": 0})

    def plant_byte(pr, f):
        if f == 1:
            pr.write_cells({"pclm": planted})
            blog["read"] = pr.read_cells(["pclm"])["pclm"]
            blog["jw"] = [pr.read_word(pr.jump_word("pclm", e)) for e in range(4)]
            blog["base"] = [pr.bases[pr.jump_word("pclm", e)] for e in range(4)]

    def after_reset(pr, f):
        if f == 2:
            blog["after"] = pr.read_cells(["pclm"])["pclm"]
    p5 = Probe(cells, table, gb.width)
    p5.on_frame_start(zero_mode)
    p5.on_present(plant_byte)
    p5.on_frame_start(after_reset)
    r5 = gb.run(4, [], p5)
    p6 = Probe(cells, table, gb.width)
    p6.on_frame_start(zero_mode)
    r6 = gb.run(4, [], p6)
    check("C2d byte: planted pclm bytes read back", blog.get("read") == planted, str(blog.get("read")))
    check("C2d byte: each byte sits at <<6 in its cell's jump word, the base kept",
          blog.get("jw") == [bb | (b << 6) for b, bb in zip(planted, blog.get("base") or [0] * 4)],
          "%s, bases %s" % ([hex(v) for v in blog.get("jw", [])],
                            [hex(v) for v in blog.get("base", [])]))
    check("C2d byte: the program's own M1 byte clear zeroed all four by the next frame",
          blog.get("after") == (0, 0, 0, 0), str(blog.get("after")))
    check("C2d byte: ... and every frame equals an unplanted run's", r5.frames == r6.frames)

    # ---- C4 THE OPS-PER-FRAME API: readings against EXACT per-frame counts by prefix runs ------
    def one(n):
        pz = Probe(cells, table, gb.width)
        pz.on_frame_start(zero_mode)
        return gb.run(n, [], pz), pz
    totals = [one(n)[0].ops for n in range(1, 5)]              # exact, through frames 0..n-1
    r7, p7 = one(4)
    exact = [totals[i + 1] - totals[i] for i in range(3)]      # frames 1..3, EXACT
    errs = [a - e for a, e in zip(p7.frame_ops()[1:4], exact)]
    check("C4 a run's total equals the same-length prefix run's (determinism)",
          r7.ops == totals[3], "%s vs %s" % (format(r7.ops, ","), format(totals[3], ",")))
    check("C4 every per-frame reading is within +/-2^18 of the EXACT count", all(
        abs(e) < OPS_GRANULARITY for e in errs),
        "exact %s, errors %s" % ([format(x, ",") for x in exact], errs))
    check("C4 negative: the same check at a claimed 2^10 granularity FAILS",
          not all(abs(e) < (1 << 10) for e in errs), "max |error| %s" % max(abs(e) for e in errs))

    # ---- C5 THE LEAN LOADER IS THE SHIPPED PROGRAM: replay what the ship-gate evidence recorded
    #      for these bytes (docs/ship-evidence/padB_gamespeed.log; padB.fjm == blocked27, sha256
    #      38b09a7331f4f52b), with NO probe writes, and require the totals to the op ---------------
    if gb.sha.startswith(RECORDED_SHA16):
        menu_only = [{} for _ in range(gate.MENU_FRAMES)]
        rc = gb.run(len(menu_only), GS.events_for(menu_only))
        check("C5 startup + 2 menu frames = the recorded calibration, to the op",
              rc.ops == RECORDED_CALIBRATION, "%s vs %s" % (format(rc.ops, ","),
                                                           format(RECORDED_CALIBRATION, ",")))
        per_run = GS.full_script(RECORDED_RUN, 100)
        rr = gb.run(len(per_run), GS.events_for(per_run))
        check("C5 gamespeed run %d replayed = the recorded total, to the op" % RECORDED_RUN,
              rr.ops == RECORDED_RUN_OPS and len(rr.frames) == len(per_run),
              "%s vs %s (%d frames, %.1f s)" % (format(rr.ops, ","), format(RECORDED_RUN_OPS, ","),
                                                len(rr.frames), rr.seconds))
        rr2 = gb.run(len(per_run), GS.events_for(GS.full_script(RECORDED_RUN + 1, 100)))
        check("C5 negative: a DIFFERENT run's script does not reproduce it",
              rr2.ops != RECORDED_RUN_OPS, format(rr2.ops, ","))
    elif orc.mapname != "E1M1":     # M8: the recorded totals are E1M1 blocked27's -- another map has none to replay
        print("  C5 SKIPPED on %s: the recorded totals are E1M1 blocked27's (sha256 %s...)"
              % (orc.mapname, RECORDED_SHA16), flush=True)
    else:
        check("C5 recorded totals exist only for sha256 %s..." % RECORDED_SHA16, False,
              "this binary is %s" % gb.sha[:16])

    print("")
    print("PROBE SELFTEST %s%s" % ("PASS" if not fails else "FAIL",
                                   "" if not fails else ": " + ", ".join(fails)), flush=True)
    return 1 if fails else 0


# ================================================================================================
# the demonstration (deliverable 2)
# ================================================================================================

def demo(fjm: Path, labels_path: Path) -> int:
    import gamespeed as GS
    import m2_std_gate as gate
    import onewalk
    orc = Oracle()
    cells = game_cells(orc.ndoors, orc.nwalk, orc.nlift)
    table = LabelTable.load(labels_path, {c.label for c in cells.values()})
    gb = GameBinary(fjm)
    print("demo: %s (sha256 %s), labels %s" % (fjm.name, gb.sha[:16], Path(labels_path).name),
          flush=True)
    known = orc.known_pristine()
    menu = orc.menu_frame()
    ok = True

    # (a) READ the view state at every present of a scripted walk: gamespeed run 0's first 30
    #     frames, delivered as key events after the menu, exactly as m2_std_gate/gamespeed do
    n_walk = 30
    per_frame = [{} for _ in range(gate.MENU_FRAMES)] + GS.script(0)[:n_walk]
    events = GS.events_for(per_frame)
    keys_by_frame, menu_events = gate.held_per_frame(events, len(per_frame))
    # P9: keys_by_frame is what each frame ACTS on (the press latch); the persisted kb_* flags are the HELD keys
    from doomfj.keyboard import frame_keys
    held_by_frame = [fk.held for fk in frame_keys(events, len(per_frame),
                                                  binding=gate.BINDING)]
    p = Probe(cells, table, gb.width)
    seen = []
    p.on_present(lambda pr, f: seen.append(pr.read_cells()))       # EVERY game-tier cell
    r = gb.run(len(per_frame), events, p, pre_run=lambda pr: pr.verify_known(known))
    print("(a) %d frames, %s ops (exact); the probe's persisted state at each present (view, mode, "
          "5 key flags, 13 doors x 4 cells) vs the oracle (onewalk.DoorSim, m2_std_gate's order):"
          % (len(r.frames), format(r.ops, ",")))
    from doomfj.menu import menu_step
    dsim = onewalk.DoorSim()
    st, mode, n_state, n_pix = dsim.reset(), 1, 0, 0
    scr, sel, live = known["menu_scr"], known["menu_sel"], known["g_live"]
    for f in range(len(per_frame)):
        mode, scr, sel, _ng, live = menu_step(mode, scr, sel, menu_events[f], live,
                                              automap=orc.automap is not None)            # M8
        # P10: the boot pick's NEW GAME (at the boot skill: the pristine level start the DoorSim starts from)
        assert _ng is None or f == gate.MENU_FRAMES, "the demo's walk starts no new game but the boot pick's"
        if mode == 0:
            st = dsim.step(st, keys_by_frame[f])
        g = seen[f]
        kd = held_by_frame[f]
        want_s = {"viewx": st.x, "viewy": st.y, "viewangle": st.angle, "mode": mode,
                  "menu_scr": scr, "menu_sel": sel, "g_live": live,                  # P10
                  "kb_f": int(bool(kd.get("forward"))), "kb_b": int(bool(kd.get("back"))),
                  "kb_l": int(bool(kd.get("turn_left"))), "kb_r": int(bool(kd.get("turn_right"))),
                  "kb_u": int(bool(kd.get("use"))),
                  "dstate": tuple(dsim.ds[si][0] for si in orc.door_order),
                  "ddir": tuple(dsim.ds[si][1] for si in orc.door_order),
                  "dsub": tuple(dsim.ds[si][2] for si in orc.door_order),
                  "dwait": tuple(dsim.ds[si][3] for si in orc.door_order)}
        diff = [k for k in want_s if k not in p.absent and g[k] != want_s[k]]
        s_ok = not diff
        pix = r.frames[f] == (orc.render(st.x, st.y, st.angle, orc.door_states_tuple(dsim.ds))
                              if mode == 0 else orc.menu_picture(scr, sel, live))       # P10: the pick's screens
        n_state += s_ok
        n_pix += pix
        if f < 4 or f % 5 == 0 or f == len(per_frame) - 1 or not (s_ok and pix):
            print("   f%-3d %-5s %-4s probe (%9.3f,%9.3f,%08x)  oracle (%9.3f,%9.3f,%08x)  %s  %s"
                  % (f, "menu" if mode else "world",
                     "".join(k[0] for k in sorted(keys_by_frame[f]) if keys_by_frame[f][k]) or "-",
                     g["viewx"] / 65536, g["viewy"] / 65536, g["viewangle"],
                     st.x / 65536, st.y / 65536, st.angle,
                     "STATE-EXACT" if s_ok else "!! STATE DIFFERS in %s" % diff,
                     "BYTE-EXACT" if pix else "!! PIXELS DIFFER"), flush=True)
    print("   => state-exact %d/%d frames, pixels byte-exact %d/%d (menu frames vs m3_gate's menu)"
          % (n_state, len(per_frame), n_pix, len(per_frame)))
    ok &= n_state == len(per_frame) and n_pix == len(per_frame)

    # (b) INJECT a viewpoint at frame k: where gamespeed run 3 stands at its frame 70, keys up
    far = onewalk.DoorSim()
    s3 = far.reset()
    for kd in GS.script(3)[:70]:
        s3 = far.step(s3, kd)
    inj = (s3.x, s3.y, s3.angle)
    ds3 = orc.door_states_tuple(far.ds)
    kf = gate.MENU_FRAMES + 12
    per_frame_b = [{} for _ in range(gate.MENU_FRAMES)] + GS.script(0)[:12] + [{}] * 4
    ev_b = GS.events_for(per_frame_b)
    pb = Probe(cells, table, gb.width)
    pb.on_frame_start(lambda pr, f: pr.write_cells(
        {"viewx": inj[0], "viewy": inj[1], "viewangle": inj[2], **orc.door_pose(ds3)})
        if f == kf else None)
    after = []
    pb.on_present(lambda pr, f: after.append(pr.read_cells(["viewx", "viewy", "viewangle"])))
    rb = gb.run(len(per_frame_b), ev_b, pb)
    want = orc.render(*inj, dstate=ds3)
    d = px_diff(rb.frames[kf], want)
    later = all(rb.frames[f] == want and (after[f]["viewx"], after[f]["viewy"],
                                          after[f]["viewangle"]) == inj
                for f in range(kf, len(per_frame_b)))
    before = rb.frames[kf - 1] == r.frames[kf - 1]
    print("(b) injected run 3's frame-70 pose (%.3f, %.3f, %08x, doors %s) at frame %d, keys "
          "released:" % (inj[0] / 65536, inj[1] / 65536, inj[2], "".join("%x" % v for v in ds3), kf))
    print("   frame %d: %s; frames %d..%d stay on it, state-exact and byte-exact: %s; frame %d "
          "(before the write) equals run (a)'s: %s"
          % (kf, "BYTE-EXACT vs the oracle's render of that pose" if d == 0 else
             "!! %d px differ" % d, kf, len(per_frame_b) - 1, "yes" if later else "!! NO",
             kf - 1, "yes" if before else "!! NO"))
    ok &= d == 0 and later and before
    print("DEMO %s" % ("PASS" if ok else "FAIL"), flush=True)
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fjm", default=str(DEFAULT_FJM))
    ap.add_argument("--labels", default=str(DEFAULT_LABELS))
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--stream", default="S2-probe")
    ap.add_argument("--selftest-offline", action="store_true",
                    help="only the controls that need no binary (the codec, C-1)")
    a = ap.parse_args()
    if a.selftest_offline:
        fails = []

        def check(name, cond, detail=""):
            print("  %-68s %s%s" % (name, "ok" if cond else "FAIL",
                                    ("  " + detail) if detail else ""), flush=True)
            if not cond:
                fails.append(name)
        codec_selftest(check)
        print("OFFLINE SELFTEST %s" % ("PASS" if not fails else "FAIL: " + ", ".join(fails)))
        return 1 if fails else 0
    if not (a.selftest or a.demo):
        ap.print_help()
        return 2
    # plan gamespeed's ten routes BEFORE taking the lock: ~75 s of oracle BFS that needs no binary
    import gamespeed as GS
    t = time.time()
    GS.script(0)
    print("  (gamespeed's routes planned in %.1f s, outside the binary lock)" % (time.time() - t),
          flush=True)
    with binary_lock(a.stream):
        rc = 0
        if a.selftest:
            rc |= selftest(Path(a.fjm), Path(a.labels))
        if a.demo:
            rc |= demo(Path(a.fjm), Path(a.labels))
        return rc


if __name__ == "__main__":
    sys.exit(main())
