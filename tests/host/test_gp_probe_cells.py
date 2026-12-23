"""M7 P1.5 review -- the probe tools still read binaries built BEFORE the rung (scratchpad/gp/probe.py).

P1.5 gave the game tier two persisted cells, `menu_scr` and `menu_sel`, and `probe.game_cells` and
`Oracle.known_pristine` list them -- so every probe-based tool (b0, b0_scenarios, gamespeed_trail,
the probe's own selftest and demo) raised KeyError on the label table of a binary built before it,
the shipped blocked27's included (probe.DEFAULT_FJM). They are OPTIONAL now: a table may lack both
(never just one), a Probe drops the cells it has no label for, and the known-value check skips their
values. Every other label is still required -- the R9 half.

No binary: a synthetic label table (the build's gz TSV, `name<TAB>bit address`) and the probe's own
fake device memory.
"""
import gzip
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
ND = 3                                             # doors in the synthetic table
CELL_BITS = 64                                     # dw at w = 32


def _load_probe():
    spec = importlib.util.spec_from_file_location("gp_probe", ROOT / "scratchpad/gp/probe.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod          # @dataclass resolves the module's annotations through it
    spec.loader.exec_module(mod)
    return mod


P = _load_probe()


def _table(tmp_path, drop=()):
    """every game cell's label, 64 cells apart (wider than any cell spec), less the ones in `drop`"""
    lines, at = [], 1 << 20
    for c in P.game_cells(ND, 2, 2, 3).values():         # M7 P3.1: three monster slots
        if c.label not in drop:
            lines.append("%s\t%d" % (c.label, at))
        at += 64 * CELL_BITS
    lines.append("zz_end\t%d" % at)
    path = tmp_path / ("labels-%s.tsv.gz" % ("-".join(drop) or "all"))
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return P.LabelTable.load(path, {c.label for c in P.game_cells(ND, 2, 2, 3).values()})


def _known():
    """Oracle.known_pristine without the WADs: it reads only the door count and the spawn"""
    stub = SimpleNamespace(ndoors=ND, nwalk=2, nlift=2, spawn=SimpleNamespace(x=-(5 << 16), y=7 << 16, angle=1 << 30))
    return P.Oracle.known_pristine(stub)


def _probe_holding(table, values):
    p = P.Probe(P.game_cells(ND, 2), table)
    p.attach(P._FakeMemory())
    p.write_cells({k: v for k, v in values.items() if k in p.cells})
    return p


def test_a_table_before_the_skill_menu_loads_and_its_menu_cells_are_dropped(tmp_path):
    table = _table(tmp_path, drop=("menu_scr", "menu_sel"))
    assert table.absent == {"menu_scr", "menu_sel"}
    known = _known()
    assert {"menu_scr", "menu_sel"} <= set(known), "known_pristine lost the menu cells"
    p = _probe_holding(table, known)
    assert p.absent == {"menu_scr", "menu_sel"} and not p.absent & set(p.cells)
    assert p.check_known(known) == []                      # every other known value is checked...
    assert "menu_scr" not in p.read_cells()
    wrong = dict(known, viewx=known["viewx"] + 1)
    assert [b[0] for b in p.check_known(wrong)] == ["viewx"]   # ...and still read


def test_a_table_with_the_skill_menu_probes_its_cells(tmp_path):
    table = _table(tmp_path)
    assert table.absent == frozenset()
    known = _known()
    p = _probe_holding(table, known)
    assert {"menu_scr", "menu_sel"} <= set(p.cells) and p.absent == frozenset()
    assert p.check_known(known) == []
    assert [b[0] for b in p.check_known(dict(known, menu_sel=known["menu_sel"] - 1))] == ["menu_sel"]


def test_only_the_skill_menu_is_optional(tmp_path):
    """R9: the optionality is exactly those two labels, and together -- a table without a REQUIRED
    label, or with one menu label and not the other, is still refused"""
    with pytest.raises(KeyError, match="has no"):
        _table(tmp_path, drop=("viewx",))
    with pytest.raises(KeyError, match="come together"):
        _table(tmp_path, drop=("menu_sel",))
    for one in ("dreq", "pcard", "wfired"):
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("lvdone", "pusedn"):
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("lstate", "fswitch"):
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("mon_state", "mon_active"):               # M7 P3.1: the monsters' four
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("mon_movecount", "msec"):                  # M7 P3.2b: the chase's four
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("mon_target", "thseen"):                   # M7 P3.2a: the wake mode's six
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    assert P.OPTIONAL_LABELS == {"kb_w5",                     # P9: the launcher's key (binaries before P9 lack it)
                                 "menu_scr", "menu_sel", "dreq", "pcard", "wfired", "lvdone", "pusedn",
                                 "lstate", "ldir", "lsub", "lwait", "lreq", "fswitch",
                                 "mon_state", "mon_tics", "mon_facing", "mon_active",
                                 "mon_target", "mon_reaction", "mon_threshold", "mon_movedir", "sched_cursor",
                                 "thseen", "mon_movecount", "mon_rng", "mon_floorz", "msec", "mon_justattacked",
                                 # M7 P4.1: the weapon; M7 P4.2a: the aim window
                                 "wp_rdy", "wp_pend", "wp_st", "wp_tics", "wp_sy", "fl_st", "fl_tics", "wp_rf", "wp_ad",
                                 "am_clip", "am_shell", "wp_own", "rng_pl", "wp_frm", "fl_frm", "aim_sid",
                                 "mon_health", "mon_shootable", "mon_solid", "mon_justhit",       # M7 P4.2a: the damage
                                 "mon_ambush", "snd_alert",                                       # M7 P4.2b: the noise
                                 # M7 P5: hurtcode's player cells and the palette, the fireball pool, the blood pool
                                 "p_hp", "p_ar", "p_at", "p_dc", "p_dead", "pal_cur",
                                 "pj_act", "pj_x", "pj_y", "pj_mx", "pj_my", "pj_st", "pj_ti",
                                 "fx_act", "fx_x", "fx_y", "fx_st", "fx_ti", "rng_fx",
                                 # M7 P6 / P7: the loot, the barrels, the drops, the game's cells; P3.2b's bar_solid
                                 "p_bc", "p_str", "p_bp", "am_misl", "am_cell", "bar_st", "bar_ti", "bar_hp", "rng_wd",
                                 "mdrop", "dr_live", "lvtime", "g_rs", "g_skill", "bar_solid",
                                 "p_atk", "pj_src",                       # M7 P7: the killer, the shooters
                                 # M7 P8a: P6+P7's turn flag (#123 F1), the sink, knockback's cells, the blast source
                                 "p_tnh", "p_vd", "p_kmx", "p_kmy", "mkx", "mky", "mfx", "mfy", "kb_live", "pj_z",
                                 "bar_src",
                                 # P10: a game in progress (the menu's RESUME), and LEVEL COMPLETE's counters
                                 "g_live", "st_kill", "st_item", "st_secn", "st_secm",
                                 "p_rct",                                 # M8 L4: the teleport's reactiontime
                                 "ltst", "ltct", "rng_lt",                # M8: the sector light thinkers
                                 "swpr", "swtm",                          # M8: the switch textures
                                 "p_inv", "p_rad",                        # M8 C6: the timed powers (their maps)
                                 "tp_w1",                                 # M8 C5: the W1 monster teleports' latch
                                 "sk_fly", "sk_inf", "sk_z", "sk_momz", "sk_ceil",   # M8 C8: the lost souls
                                 "amap"}                                  # M8: the map page's state (its maps only)
    for one in ("p_bc", "rng_wd", "dr_live", "g_skill", "p_atk", "st_kill"):   # M7 P6 / P7 (P10: the stats): each group
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("p_kmx", "mfy", "kb_live", "pj_z"):         # M7 P8a: knockback's eight come together
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("wp_rdy", "fl_frm"):                       # M7 P4.1: the weapon's fifteen come together
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))
    for one in ("p_hp", "pal_cur", "pj_act", "pj_my", "fx_act", "rng_fx"):   # M7 P5: each group comes whole
        with pytest.raises(KeyError, match="come together"):
            _table(tmp_path, drop=(one,))


def test_a_table_before_p2a1_loads_and_its_door_cells_are_dropped(tmp_path):
    """M7 P2a.1: a binary before the rung (blocked33 and every baseline) has no dreq / pcard /
    wfired; the probe drops them, a pose that names them writes the rest"""
    table = _table(tmp_path, drop=("dreq", "pcard", "wfired"))
    assert table.absent == {"dreq", "pcard", "wfired"}
    known = _known()
    assert {"dreq", "pcard", "wfired"} <= set(known)
    p = _probe_holding(table, known)
    assert p.absent == {"dreq", "pcard", "wfired"} and p.check_known(known) == []
    p.write_cells(known)                                     # absent cells: nothing written
    assert [b[0] for b in p.check_known(dict(known, viewy=known["viewy"] + 1))] == ["viewy"]


def test_a_table_with_the_door_cells_probes_them(tmp_path):
    p = _probe_holding(_table(tmp_path), _known())
    assert p.check_known(_known()) == []
    assert [b[0] for b in p.check_known(dict(_known(), pcard=1))] == ["pcard"]
    assert [b[0] for b in p.check_known(dict(_known(), dreq=(0, 1, 0)))] == ["dreq"]


def test_a_table_before_p2a2_loads_and_its_exit_cells_are_dropped(tmp_path):
    """M7 P2a.2: a binary before the rung has no lvdone / pusedn; the probe drops them"""
    table = _table(tmp_path, drop=("lvdone", "pusedn"))
    assert table.absent == {"lvdone", "pusedn"}
    known = _known()
    assert (known["lvdone"], known["pusedn"]) == (0, 1)
    p = _probe_holding(table, known)
    assert p.absent == {"lvdone", "pusedn"} and p.check_known(known) == []


def test_a_table_with_the_exit_cells_probes_them(tmp_path):
    p = _probe_holding(_table(tmp_path), _known())
    assert [b[0] for b in p.check_known(dict(_known(), pusedn=0))] == ["pusedn"]
    assert [b[0] for b in p.check_known(dict(_known(), lvdone=1))] == ["lvdone"]


MOVER_CELLS = ("lstate", "ldir", "lsub", "lwait", "lreq", "fswitch")


def test_a_table_before_p2b_loads_and_its_mover_cells_are_dropped(tmp_path):
    """M7 P2b: a binary before the movers has none of their cells; the probe drops them"""
    table = _table(tmp_path, drop=MOVER_CELLS)
    assert table.absent == set(MOVER_CELLS)
    p = _probe_holding(table, _known())
    assert p.absent == set(MOVER_CELLS) and p.check_known(_known()) == []


def test_a_table_with_the_mover_cells_probes_them(tmp_path):
    p = _probe_holding(_table(tmp_path), _known())
    assert p.check_known(_known()) == []
    assert [b[0] for b in p.check_known(dict(_known(), lstate=(0, 3)))] == ["lstate"]
    assert [b[0] for b in p.check_known(dict(_known(), fswitch=1))] == ["fswitch"]


# -- GameBinary.run's keyboard: scripts/play.py decides each frame's keys while the binary runs ------------------------

class _ReadingCore:
    """the engine's part of GameBinary.run with no program: `before` runs, then 12 input bits are read"""

    def __init__(self, before=lambda: None):
        self.before, self.bits, self.attached = before, [], []

    def reset(self):
        pass

    def attach_device(self, io_device):
        self.attached.append(io_device)
        io_device.attach_memory(self)                   # the engine's memory attaches its device memory

    def run(self, read_bit, write_bit, eof, last_ops_length=0):
        self.before()
        self.bits = [read_bit() for _ in range(12)]
        return 0, len(self.bits), None, [], 0.0


def _binary(core):
    binary = P.GameBinary.__new__(P.GameBinary)         # no .fjm: run only needs the core and its width
    binary.core, binary.width = core, 32
    return binary


KEY_A_DOWN = [True, False, False, True] + [bool(0x41 >> i & 1) for i in range(8)]     # the status hex 9, then the key


def test_run_reads_its_events_through_the_scripted_keyboard():
    from flipjump import KeyEvent
    core = _ReadingCore()
    _binary(core).run(1, [KeyEvent(0, True, 0x41)])
    assert core.bits == KEY_A_DOWN


def test_run_reads_a_given_key_source_and_the_events_it_gets_during_the_run():
    from flipjump import KeyEvent, ScriptedKeyEventSource
    source = ScriptedKeyEventSource([])
    core = _ReadingCore(before=lambda: source.events.append(KeyEvent(0, True, 0x41)))
    _binary(core).run(1, key_source=source)
    assert core.bits == KEY_A_DOWN


# -- the engine's memory, through flipjump's public names: the devices are attached to it, and the harness's own view
#    of it is the one a device is attached -------------------------------------------------------------------------

def test_run_attaches_its_devices_to_the_engine_memory():
    core = _ReadingCore()
    _binary(core).run(1)
    assert [type(device).__name__ for device in core.attached] == ["PcIO"]


def test_the_harness_reads_and_writes_the_engine_memory_through_its_view():
    native = pytest.importorskip("flipjump.native")
    core = native.Memory(32)
    core.add_segment(0, 8)
    core.set_words(0, [5, 6, 7])
    view = _binary(core).memory()
    assert (view.memory_width, view.read_word(2)) == (32, 7)
    view.write_word(1, 9)
    assert core.get_word(1) == 9


def test_the_lean_loader_reads_the_words_flipjump_reads(tmp_path):
    """GameBinary's default loader hands the .fjm's bytes to the engine itself (the game's words as a dict are
    several GB), so the engine's memory is held to flipjump's own reader here, on a small program with a detached,
    zero-padded segment, at every .fjm version -- the relative-jump ones too"""
    pytest.importorskip("flipjump.native")
    import flipjump as fj
    source = tmp_path / "p.fj"
    source.write_text("stl.startup\nstl.output 'A'\nhex.xor 4, a, b\nstl.loop\n"
                      "a: hex.vec 4, 0x1234\nb: hex.vec 4, 0xf0\n"
                      "segment 0x40000\nc: hex.vec 2, 0xab\n;c\nreserve 64*dw\n")
    for version in fj.FJMVersion:
        fjm = tmp_path / ("%s.fjm" % version.name)
        fj.assemble([source], fjm, memory_width=32, fjm_version=version, show_progress=False)
        core = P._lean_core(fjm, 1 << 16)
        want = fj.read_fjm_memory(fjm)
        segments = fj.read_fjm_header(fjm).segments
        assert len(segments) >= 2 and any(word for word in want.values()), version
        for seg_start, seg_len, _data_start, _data_len in segments:
            got = [core.get_word(address) for address in range(seg_start, seg_start + seg_len)]
            assert got == [want.get(address, 0) for address in range(seg_start, seg_start + seg_len)], version
