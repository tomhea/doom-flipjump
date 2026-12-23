"""THE SUCCESS-METRIC INSTRUMENT for the combined-full-game campaign (owner spec, 2026-09-06).

Two measured metrics, and nothing else is the success criterion:

  SPEED  -- play 10 different games of 100 frames each on the FULL game binary (collisions, sim,
            self-reset all included). Each RUN's stat is its total ops / 100 = that run's average
            ops/frame. Report the MEAN run-average and the 80th-PERCENTILE RUN (the run at the
            80%-high mark by average), showing that run's average-per-frame.
  SIZE   -- the game binary's decompressed word count as a PERCENTAGE of the address ceiling.

    python scratchpad/12m/gamespeed.py --fjm build/doom_e1m1_menu.fjm
    python scratchpad/12m/gamespeed.py --validate      # G5: do the 10 games go anywhere? (cheap)
    python scratchpad/12m/gamespeed.py --selftest      # R9 controls (cheap)
    python scratchpad/12m/gamespeed.py --selftest --fjm <path>    # + determinism on a real binary
    ... --map E1M2 (or DOOMFJ_MAP=E1M2)    # M8: another map -- its tours (generated), its fixture, its records
                                           # (BINARY_ENDS / DOORS / the recorded keys: scenarios/<map>/gamespeed.json,
                                           # written by gamespeed_trail.py --map E1M2 --record)

THE DEVICE IS NOT INVENTED HERE. An earlier draft guessed
`flipjump.interpreter.io_devices.pc_io.PcIO` with `key_script=`/`frame_limit=` kwargs; that module
does not exist and the import was a `ModuleNotFoundError`. The real composition -- the one
`fj --io pc` builds, and therefore the one a human runs -- is `Recording`/`Stopper`/`PcIO` on the
engine's memory in `scratchpad/m2_std_gate.py:run_fj`, and this file IMPORTS it rather than
re-deriving it. If the device changes, both move together.

WHY THE MENU IS SUBTRACTED. The binary boots into the menu, so a run is `MENU_FRAMES` near-free
menu frames (~2,344 ops each) plus one-time startup, then the game. Leaving those in the numerator
DEFLATES the average -- it makes the metric look better for a reason that has nothing to do with
the renderer. So a single calibration run measures `startup + menu` once and every run subtracts
it, and BOTH numbers are printed (raw and menu-subtracted) so the choice is visible rather than
silent. Gap G8, first bullet.

WHY 100 FRAMES IS ASSERTED, NOT ASSUMED. A run that dies early returns a small op total and reads
as a WIN. `run_fj` returns the frames the screen actually presented, and this harness requires that
count to equal what it asked for. Gap G6.
"""
import argparse
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for q in (ROOT / "tests", ROOT / "src", ROOT / "scratchpad", ROOT):
    sys.path.insert(0, str(q))
if __name__ == "__main__":                       # M8: `--map E1Mn` before DEFAULT_WAD / DEFAULT_MAP are read below
    from doomfj.mapprofile import take_map_arg
    take_map_arg()

from fjmsize import ceiling_words, read_fjm_size                          # noqa: E402
import m2_std_gate as gate                                                # noqa: E402
from m2_std_gate import MENU_FRAMES, menu_exit_events, to_events           # noqa: E402

SPEED_TARGET = 22_000_000          # (mean + p80) / 2 of the runs' ops/frame: 22M since the combat game shipped (D1,
#                                    docs/handoff-gameplay.md; M7 P8 on blocked53), 20M before
SIZE_TARGET_PCT = 43.0             # of the address ceiling: 43% from M7 P10 (the owner 2026-10-13, "Raise the cap to 43%",
#                                    P10's one-pass binary onepass56 at 42.06%); 42% "if things get messy or big" (the owner
#                                    2026-10-04, after P5 at 35.16%); 40% from M7 P4.0 (gp-combat C2), 35% before


# ----------------------------------------------------------------------------------------------
# The 10 games. They must GO SOMEWHERE DIFFERENT (gap G5).
# ----------------------------------------------------------------------------------------------
# The render alone spans 2.96M to 33.4M ops/frame across viewpoints -- 11x -- so the answer is
# dominated by where the ten games go. The first draft blended `(i+seed)%3` forward/turn bits,
# which fans out barely at all: every run leaves the spawn on roughly the same heading. These
# instead spend their opening frames turning by a per-run amount, so the ten runs leave the spawn
# on TEN DIFFERENT HEADINGS and then walk, with a periodic `use` so doors are exercised.
# `--validate` steps the oracle through all ten and prints where each ends up; that is the check
# that this docstring is telling the truth. It steps the oracle WITH ITS DOORS (onewalk.DoorSim, the
# M2 gate's frame order): the binary boots with every door shut and opens one when a run presses
# `use` in its box, and the replay must walk where the binary walks (BINARY_ENDS below).

# M8 (docs/level-pipeline.md 3): the map from doomfj.mapprofile (DOOMFJ_MAP; E1M1 when unset)
from doomfj.mapprofile import profile as _map_profile                       # noqa: E402
from doomfj.mapprofile import check_checkout as _check_checkout            # noqa: E402
_check_checkout(__file__)       # M8: this checkout's doomfj (the installed one is the main repo's)
DEFAULT_WAD = _map_profile().wad
DEFAULT_MAP = _map_profile().map
UNIT = 1 << 16                      # the sim's fixed-point unit
_ORACLE = {}
_SCRIPTS = {}
_ALL = {}


def _oracle(wad, mapname):
    """(model, scene, spawn), built once -- doors shut, which is what a walk really sees"""
    key = (wad, mapname)
    if key not in _ORACLE:
        from doomfj.config import Config
        from doomfj.reference_model import ReferenceModel, build_scene, spawn_state
        from doomfj.wad import WadFile
        mw = WadFile.from_path(str(ROOT / wad))
        _ORACLE[key] = (ReferenceModel(Config()), build_scene(mw, mw, mapname),
                        spawn_state(mw, mapname))
    return _ORACLE[key]


TOUR_TARGETS = 10                   # one destination per seed, spread over the whole level

# Where the ten 100-frame runs END on the game binary, in map units, and how many doors each
# opens -- READ from the running binary at every frame's present through the probe, never
# written, by `scratchpad/12m/gamespeed_trail.py --fjm build/doom_e1m1_blocked27.fjm`, which also
# requires `--validate`'s own per-frame record (pose and every door) to equal the binary's
# (docs/ship-evidence/blocked27_gamespeed_trail.log). `--selftest` N6e requires `--validate` to
# reproduce both, and N6f that the old doors-shut replay does NOT.
# M7 P6+P7 (O3, docs/gp-p67-interface.md section 10): the routes CHANGED -- the turn's tap rule and x1.5 (package F)
# re-planned every script, and the player is now blocked by monsters, picks things up and is chased at the monsters'
# tempo x2 -- so these are, until the P6+P7 binary is built, the MODEL's ends: `validate_scripts` on GameSim (the
# whole game at the game tier's modes), PREDICTED at the integration (m7-p67) and owed their confirmation by
# `gamespeed_trail.py --fjm <the P6+P7 build>` (TRAIL must PASS; it prints the binary's own). blocked27..48's were
# ((831, 653), (-357, 430), (780, 427), (688, 208), (-176, 348), (-173, 163), (-173, 413), (-490, 106), (239, 353),
# (189, 245)) with run 0 opening one door: not like-for-like (O3).
# M7 P10: the turn's held rate 960 -> 1280 a frame, and gen 3b's turns on the spot (`_steer`), re-planned every route;
# these are GameSim's PREDICTED ends at P10 (blocked54's were ((529, 208), (-296, 120), (707, 492), (147, 214),
# (-128, 271), (-276, 425), (-371, 80), (-452, 373), (-493, 223), (-495, 194)), owed their confirmation by
# `gamespeed_trail.py --fjm <the P10 build>`.
# M7 P11: the seen rule (d) -- a monster fully behind a ledge from the player's view is not seen -- changes how the
# monsters meet runs 3, 4 and 7; these are blocked57's ends, printed by `gamespeed_trail.py --fjm
# build/doom_e1m1_blocked57.fjm` with TRAIL PASS (docs/ship-evidence/blocked57_gamespeed_trail.log: GameSim's record
# equal to the binary on every frame of every run, once sight.SeenHook draws the game view). P10's (onepass56) were
# ((578, 303), (-108, 260), (710, 489), (450, 300), (689, 494), (399, 258), (515, 360), (419, 280), (-210, 367),
# (97, 254)).
BINARY_ENDS = ((578, 303), (-108, 260), (710, 489), (449, 300), (693, 489), (399, 258), (515, 360), (434, 280),
               (-210, 367), (97, 254))
BINARY_DOORS = (0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
# runs 0 and 1's keys, recorded so the host test replays them without the ~75 s planner: run 0 is
# the one that opens a door, and run 1 starts after it, which is where a stepper that is not reset
# between runs shows. `--selftest` N6g checks them against script(0) and script(1).
RECORDED_KEYS = ROOT / "tests" / "fixtures" / "gamespeed_recorded_keys.json"
RECORD_FILE = "gamespeed.json"          # M8: another map's record, in scenarios/<map>/


def binary_record(mapname=None):
    """M8: (ends, doors, recorded keys {"0": .., "1": ..}, source) the binary's walk is held to on `mapname` -- E1M1's
    BINARY_ENDS / BINARY_DOORS / RECORDED_KEYS above; another map's scenarios/<map>/gamespeed.json, which
    gamespeed_trail.py --map <map> --record writes from the binary (TRAIL PASS only). None when the map has none."""
    import json
    from doomfj.mapprofile import scenario_dir
    m = (mapname or DEFAULT_MAP).upper()
    if m == "E1M1":
        return (BINARY_ENDS, BINARY_DOORS, json.loads(RECORDED_KEYS.read_text(encoding="ascii")),
                "gamespeed.BINARY_ENDS / BINARY_DOORS, %s" % RECORDED_KEYS.relative_to(ROOT).as_posix())
    p = scenario_dir(m) / RECORD_FILE
    if not p.exists():
        return None
    d = json.loads(p.read_text(encoding="ascii"))
    assert d["map"].upper() == m, (p, d["map"])
    return (tuple(tuple(e) for e in d["binary_ends"]), tuple(d["binary_doors"]), d["recorded_keys"],
            "%s (%s, sha256 %s)" % (p.relative_to(ROOT).as_posix(), d["fjm"], d["sha16"]))


def _reachable(rm, scene, sx, sy):
    """(points, cells) the player can actually stand on, as world coordinates."""
    _path, cells = gate.walkable_cells(rm, scene, sx, sy)
    pts = [(cx * gate.NAV_CELL + gate.NAV_CELL // 2, cy * gate.NAV_CELL + gate.NAV_CELL // 2)
           for cx, cy in cells]
    return pts, cells


def _spread_targets(pts, sx, sy, n):
    """`n` reachable points spread as widely as possible -- farthest-point sampling, seeded at the
    point farthest from spawn. Deterministic: no RNG, and ties break on the list order the BFS
    produced, which is itself deterministic."""
    best = max(pts, key=lambda q: (q[0] - sx) ** 2 + (q[1] - sy) ** 2)
    chosen = [best]
    d2 = [(q[0] - best[0]) ** 2 + (q[1] - best[1]) ** 2 for q in pts]
    while len(chosen) < n:
        k = max(range(len(pts)), key=lambda idx: d2[idx])
        chosen.append(pts[k])
        for idx, q in enumerate(pts):
            nd = (q[0] - pts[k][0]) ** 2 + (q[1] - pts[k][1]) ** 2
            if nd < d2[idx]:
                d2[idx] = nd
    return chosen


_TOUR = {}


def _tour_plan(wad, mapname):
    """(open_scene, targets, door boxes, in-box test) for this map -- built ONCE.

    The reachable set and the destination list do not depend on the seed, and the BFS that finds
    them walks 12,576 cells with a `try_move` at every edge. Computing it inside `script()` ran it
    ten times and made `--validate` look hung."""
    key = (wad, mapname)
    if key in _TOUR:
        return _TOUR[key]
    from doomfj.doors import door_states, heights_for_states, in_use_box_fixed, use_boxes_xy
    from doomfj.mapcompiler import bake_bsp
    from doomfj.reference_model import _signed, build_scene
    from doomfj.wad import WadFile

    rm, _scene, sp = _oracle(wad, mapname)
    mw = WadFile.from_path(str(ROOT / wad))
    secs, lds, sds = mw.sectors(mapname), mw.linedefs(mapname), mw.sidedefs(mapname)
    tbl = door_states(secs, lds, sds)
    boxes = use_boxes_xy(secs, lds, sds, bake_bsp(mw, mapname).vertexes)
    # M7 P2a.1: the tour opens the doors a player opens by USE -- the ones with a use box. The
    # walk-over doors (77, 145) open only when their line is crossed, and before P2a.1 they were
    # walls: planning through them would change the ten games and part the metric from its history
    tbl = {si: v for si, v in tbl.items() if si in boxes}
    # M8 (docs/level-pipeline.md 1): off E1M1, plan only through the doors a player opens WITHOUT a key -- a tour
    # planned through a key door spends its frames pressing use at a shut door (the oracle and the binary agree, so this
    # is the tours' quality, not their correctness). Key doors by their LINE special (combat.KEY_DOOR_CARDS): until M8
    # L2 doors.door_kinds calls E1M2's yellow and red doors plain. E1M1's tours stay as recorded (BINARY_ENDS, the
    # standing metric's history).
    if mapname.upper() != "E1M1":
        from doomfj.combat import KEY_DOOR_CARDS
        # M8: DOOM's every key-door special (gp/gate_roles.KEY_LINE_COLOURS: the blazing 99, 133..137 too, which
        # the model's KEY_DOOR_CARDS lacks until C3) -- never a key door the walk would press use at, shut
        KEY_LINES = set(KEY_DOOR_CARDS) | {99, 133, 134, 135, 136, 137}
        keyed = {sds[ld.back].sector for ld in lds
                 if ld.special in KEY_LINES and ld.back not in (-1, 0xFFFF) and ld.back < len(sds)}
        tbl = {si: v for si, v in tbl.items() if si not in keyed}
    # PLAN WITH THE DOORS OPEN. The routes must be allowed to cross them; the run then presses
    # `use` on the way, exactly as a player does. Planning against shut doors is what confined the
    # previous generation of scripts to the spawn side of the map -- 2,686 reachable cells instead
    # of 12,576.
    open_scene = build_scene(mw, mw, mapname,
                             heights_for_states(secs, lds, sds,
                                                {si: len(v) - 1 for si, v in tbl.items()}))
    sx, sy = _signed(sp.x, 32) >> 16, _signed(sp.y, 32) >> 16
    pts, _cells = _reachable(rm, open_scene, sx, sy)
    targets = _spread_targets(pts, sx, sy, TOUR_TARGETS)
    _TOUR[key] = (open_scene, targets, [boxes[si] for si in sorted(tbl)], in_use_box_fixed)
    return _TOUR[key]


def _waypoints(rm, scene, st, goal, spacing=4):
    """A walkable path from where the player stands to `goal`, thinned to ~1 point per 64 units.

    Thinning matters: the BFS returns one point per 16-unit cell, and steering at every cell makes
    the player weave. Every 4th cell is far enough ahead to aim at."""
    from doomfj.reference_model import _signed
    gx, gy = goal
    tol = max(48.0, gate.NAV_CELL * 1.5)
    path, _seen = gate.walkable_cells(
        rm, scene, _signed(st.x, 32) >> 16, _signed(st.y, 32) >> 16,
        lambda wx, wy: (wx - gx) ** 2 + (wy - gy) ** 2 <= tol * tol)
    if not path:
        return []
    return path[::spacing] + [path[-1]]


def _steer(rm, scene, st, waypoints, budget, boxes, in_box, step=None):
    """Drive toward each waypoint HOLDING FORWARD, turning while moving.

    ⚠ THIS IS THE WHOLE POINT, and the first route-based attempt got it wrong. `ANGLE_TURN` is
    41,943,040 BAM, so a 180-degree turn takes **51 frames** -- more than half a 100-frame run. A
    policy that turns to face a waypoint and only then walks spends its budget standing still: that
    version managed 27 moving frames out of 100 and travelled 269 units, WORSE than the random walk
    it replaced. A player does not do that; a player holds forward and steers. So `forward` is
    pressed on every frame and a turn is added only while the heading is off, which keeps ~100 of
    the 100 frames moving."""
    import math

    from doomfj.reference_model import ANGLE_TURN, FORWARD_MOVE, _signed
    # M7 P10 (gen 3b): the TURNING CIRCLE. Holding forward (FORWARD_MOVE a frame) while turning at the full rate
    # (ANGLE_TURN a frame) draws a circle of radius v / w; a waypoint inside the circle on the turn's side -- every
    # point at distance d < 2 (v / w) |sin err| -- is never reached holding forward: the run ORBITS it for the rest
    # of its budget, moving every frame, so `stuck` never fires. MEASURED at the P10 rate (1280 a frame, radius 130
    # units): nine of the ten runs circled within 200 units of spawn with a turn key on all 100 frames. Such a
    # waypoint is turned to on the spot, as a player does; every other frame still holds forward.
    radius = (FORWARD_MOVE >> 16) / (ANGLE_TURN * 2 * math.pi / (1 << 32))
    keys, wi, stuck = [], 0, 0
    while len(keys) < budget and wi < len(waypoints):
        tx, ty = waypoints[wi]
        x, y = _signed(st.x, 32) >> 16, _signed(st.y, 32) >> 16
        if (x - tx) ** 2 + (y - ty) ** 2 <= (gate.NAV_CELL * 2) ** 2:
            wi += 1
            continue
        want = int(math.atan2(ty - y, tx - x) / (2 * math.pi) * (1 << 32)) & 0xFFFFFFFF
        err = (want - st.angle) & 0xFFFFFFFF
        if err > (1 << 31):
            err -= 1 << 32                      # signed: which way is shorter
        kd = {"forward": True}
        if err > ANGLE_TURN // 2:
            kd["turn_left"] = True              # turn_left ADDS to the angle (measured)
        elif err < -(ANGLE_TURN // 2):
            kd["turn_right"] = True
        if len(kd) > 1 and math.hypot(tx - x, ty - y) < 2 * radius * abs(math.sin(err * 2 * math.pi / (1 << 32))):
            del kd["forward"]                   # gen 3b: inside the turning circle -- turn on the spot
        if any(in_box(b, st.x, st.y) for b in boxes):
            kd["use"] = True                    # a player opens the door in front of them
        nxt = rm.step_sim(st, kd, scene=scene) if step is None else step(st, kd)
        if "forward" not in kd or abs(nxt.x - st.x) + abs(nxt.y - st.y) >= UNIT:
            stuck = 0                           # (gen 3b: a turn on the spot is not a refused step)
        else:
            stuck += 1
            if stuck >= 4:                      # this waypoint is not working out; aim past it
                wi += 1
                stuck = 0
        st = nxt
        keys.append(kd)
    return st, keys


OPENING_TURN = 3            # frames of turn per seed index, before the route starts

# M8 (gates-ready, gen_dryrun on E1M5): GEN 4 steers CLOSED-LOOP on the whole game (GameSim: monsters block, chase and
# shoot, things are taken) instead of the static doors-open scene -- what the binary plays. Gen 3b planned and steered
# blind to the monsters: on E1M5 five of the ten runs pressed forward into one live monster for ~80 frames (63-76%
# blocked, ending on the same spot); closed-loop, the stuck rule moves on to the next waypoint. E1M1 and E1M2 keep gen
# 3b: their tours are RECORDED (BINARY_ENDS, scenarios/e1m2/gamespeed.json) and the standing metric's history is theirs.
TOUR_GEN = {"E1M1": 3, "E1M2": 3}


def tour_gen(mapname) -> int:
    return TOUR_GEN.get(mapname.upper(), 4)


def _route(seed, n_game, wad, mapname, flip=False):
    """One run: turn to this seed's own opening heading, then tour the destinations.

    ⚠ THE OPENING TURN IS WHAT MAKES THE TEN RUNS TEN SAMPLES. Every run starts at the same baked
    player start and the level funnels, so two seeds aiming at different destinations spent all 100
    frames on the same corridor and emitted byte-identical keys: MEASURED, ten seeds produced only
    SIX distinct scripts and four were identical to the op (2,265,304,670 each). Duplicates are not
    free -- they landed on the dear end of the distribution and dragged the 80th percentile up.

    `seed * OPENING_TURN` turn-frames make the scripts distinct BY CONSTRUCTION (different leading
    keys) and, more usefully, send each run into the level on a different heading so the steering
    diverges immediately rather than after the shared corridor. The cost is seed*3 of the 100
    frames spent turning -- 0 for seed 0, 27 for seed 9 -- which `--validate` reports rather than
    hides. The alternative (retry a seed against the next destination until its script is new) cost
    up to 100 breadth-first searches and did not finish."""
    rm, _scene, sp = _oracle(wad, mapname)
    open_scene, targets, boxes, in_box = _tour_plan(wad, mapname)
    turn = "turn_left" if (seed % 2) != flip else "turn_right"     # `flip`: the other way (a duplicate's retry)
    keys, st = [], sp
    step = None                                 # gen 3b: the static doors-open scene
    if tour_gen(mapname) >= 4:                  # gen 4: closed-loop on the whole game, from its level start
        gsim = GameSim(wad, mapname)
        st, step = gsim.reset(), gsim.step

    def one(st, kd):
        return rm.step_sim(st, kd, scene=open_scene) if step is None else step(st, kd)
    for _ in range(min(seed * OPENING_TURN, n_game // 2)):
        kd = {turn: True}
        st = one(st, kd)
        keys.append(kd)
    for k in range(len(targets)):
        if len(keys) >= n_game:
            break
        goal = targets[(seed + k) % len(targets)]
        wps = _waypoints(rm, open_scene, st, goal)
        if not wps:
            continue
        st, more = _steer(rm, open_scene, st, wps, n_game - len(keys), boxes, in_box, step)
        if not more:
            continue
        keys += more
    stalled = False
    while len(keys) < n_game:
        kd = {"forward": True}
        if step is None:
            nxt = rm.step_sim(st, kd, scene=open_scene)
            if abs(nxt.x - st.x) + abs(nxt.y - st.y) >= UNIT:
                st = nxt
            else:
                kd = {turn: True}
                st = rm.step_sim(st, kd, scene=open_scene)
        else:                                   # gen 4: a stateful game is stepped once a frame -- forward while it
            if keys and keys[-1] == {"forward": True} and stalled:     # moves, else turn
                kd = {turn: True}
            nxt = step(st, kd)
            stalled = "forward" in kd and abs(nxt.x - st.x) + abs(nxt.y - st.y) < UNIT
            st = nxt
        keys.append(kd)
    return keys[:n_game]


def _all_scripts(n_game, wad, mapname):
    """The ten runs, and an assert that they really are ten."""
    key = (n_game, wad, mapname)
    if key in _ALL:
        return _ALL[key]
    out = []
    for seed in range(TOUR_TARGETS):
        keys = _route(seed, n_game, wad, mapname)
        if keys in out and mapname.upper() not in TOUR_GEN:
            # M8 (gen_dryrun on E1M8): the opening turn does NOT make the scripts distinct by construction -- seed 2's 6
            # turn frames and steering that turns the same way 6 more equal seed 4's 12 -- so a duplicate (off the
            # recorded maps, which never had one) retries ONCE turning the other way, a different leading key
            keys = _route(seed, n_game, wad, mapname, flip=True)
        out.append(keys)
    sigs = {repr(k) for k in out}
    assert len(sigs) == len(out), (
        "only %d of %d speed runs are distinct -- duplicates weight the percentile toward "
        "whichever end they land on" % (len(sigs), len(out)))
    _ALL[key] = out
    return out


def script(seed, n_game=100, wad=DEFAULT_WAD, mapname=DEFAULT_MAP):
    """run `seed`'s key sequence -- a ROUTE ACROSS THE LEVEL, steered against the oracle.

    ⚠ THREE GENERATIONS, AND THE FIRST TWO BOTH LOOKED FINE.

    gen 1 was an open-loop key pattern: all ten runs walked into geometry and stayed there. Caught
    by CR-2026-09-06, which replaced it with a greedy policy -- step forward, turn when the
    geometry refuses -- that is never blocked and therefore satisfied every control the harness had.

    gen 2 was still a RANDOM WALK, and a walk with no destination does not go anywhere. MEASURED
    2026-09-11: eight of the ten runs ended **within 220 units of spawn**, which is 13.7% of the
    area reachable with the doors shut and roughly 3% of what a player can actually reach
    (2,686 cells shut, 12,576 open, on a map 3,952 x 3,400 units). The headline ops/frame was a
    STARTING-ROOM number -- the cheapest geometry on E1M1, measured ten times. Nothing in the
    harness noticed; the owner noticed from how the game FELT, which is not how a metric should be
    caught.

    gen 3 gives each seed its own destination, chosen by farthest-point sampling over everything
    reachable WITH DOORS OPEN, and steers there while holding forward. `use` is pressed inside door
    use boxes, because a run that never opens a door cannot leave the first fifth of the level.
    gen 3b (M7 P10) turns on the spot to a waypoint inside the turning circle (`_steer`): at the P10
    turn rate gen 3 ORBITED such a waypoint, and nine of the ten runs circled the starting room again.

    Deterministic (no RNG anywhere), and `--validate` reports coverage per seed."""
    key = (seed, n_game, wad, mapname)
    if key not in _SCRIPTS:
        _SCRIPTS[key] = _all_scripts(n_game, wad, mapname)[seed % TOUR_TARGETS]
    return _SCRIPTS[key]


def full_script(seed, n_game):
    """the menu frames the binary always boots into, then the game frames we are measuring"""
    return [{} for _ in range(MENU_FRAMES)] + script(seed, n_game)


def events_for(per_frame):
    """key events + the keys that leave the menu, exactly as m2_std_gate composes them (P10: the boot pick -- enter,
    down, enter: NEW GAME at the boot skill; the boot menu's esc is no rule now)"""
    return to_events(per_frame) + menu_exit_events()


# ----------------------------------------------------------------------------------------------
# SIZE
# ----------------------------------------------------------------------------------------------

def word_pct(fjm_path):
    """Decompressed words as a percent of the address ceiling.

    Delegates to `fjmsize`, which derives the header offset from `segment_num` and the word size
    from `memory_width`. The version this replaced hardcoded both, and they fail in opposite
    directions: `// 4` at w=64 reports TWICE the words (a false FAIL -- loud), while `data[64:]`
    at segment_num > 1 slices into the segment table and measures ZERO words (a false PASS --
    silent). See `fjmsize` controls C2 and C3.
    """
    size = read_fjm_size(fjm_path)
    return size.data_words, size.data_pct, size


# ----------------------------------------------------------------------------------------------
# SPEED
# ----------------------------------------------------------------------------------------------

def one_run(fjm, per_frame):
    """play one game; return (total ops, frames presented)."""
    got, ops = gate.run_fj(Path(fjm), events_for(per_frame), len(per_frame))
    return ops, len(got)


def _demand_full_length(per_frame, ops, presented):
    """G6, and it lives HERE rather than in `one_run` on purpose.

    The first version asserted inside `one_run`, so the guarantee held only for the one runner
    that happened to contain it -- the selftest's injected runner sailed straight past and the
    harness happily reported 250 ops/frame for a run that lost a frame. The check belongs on the
    BOUNDARY where a runner's result enters the metric, so no runner can be exempt from it."""
    if presented != len(per_frame):
        raise AssertionError("the program presented %d frames, not %d (%s ops) -- a short run "
                             "reads as a WIN, so it is an error, not a datum"
                             % (presented, len(per_frame), format(ops, ",")))


def measure_speed(fjm_path, n_runs=10, n_frames=100, calibrate=True, runner=one_run):
    """Play n_runs games; return (run_avgs, raw_avgs, menu_ops).

    `runner` is injectable so the selftest can drive the reporting math without a heavy build.
    """
    menu_ops = 0
    if calibrate:
        # startup + the menu frames alone: the constant every run carries and none of it is game
        menu_frames = [{} for _ in range(MENU_FRAMES)]
        menu_ops, presented = runner(fjm_path, menu_frames)
        _demand_full_length(menu_frames, menu_ops, presented)
        print("calibration: startup + %d menu frames = %s ops (subtracted from every run)"
              % (MENU_FRAMES, format(menu_ops, ",")), flush=True)
    run_avgs, raw_avgs = [], []
    for r in range(n_runs):
        per_frame = full_script(r, n_frames)
        ops, presented = runner(fjm_path, per_frame)
        _demand_full_length(per_frame, ops, presented)
        raw = ops / presented
        avg = (ops - menu_ops) / n_frames
        run_avgs.append(avg)
        raw_avgs.append(raw)
        print("  run %2d: %s ops / %d presented -> raw %s, game-only %s ops/frame"
              % (r, format(ops, ","), presented, format(int(raw), ","), format(int(avg), ",")),
              flush=True)
    return run_avgs, raw_avgs, menu_ops


def percentile_run(run_avgs, pct=0.8):
    """the RUN at the pct-high mark, by its average -- not an interpolated value"""
    s = sorted(run_avgs)
    return s[min(len(s) - 1, math.ceil(pct * len(s)) - 1)]


def binding_speed(run_avgs):
    """THE BINDING SPEED METRIC (owner, 2026-09-06): the average of the mean run-average and the
    80th-percentile run.

    The mean alone flatters a binary -- it is dragged down by the cheap viewpoints, and the run
    spread here is ~1.9x. The p80 alone is one specific trajectory, so a change that helps typical
    frames can look like a regression because it did not help THAT run -- the two halves can move
    in opposite directions on one change. Averaging the two keeps the percentile's protection
    against a flattering mean while not letting a single run decide the verdict.
    """
    return (sum(run_avgs) / len(run_avgs) + percentile_run(run_avgs)) / 2.0


def report(run_avgs, raw_avgs, size):
    mean = sum(run_avgs) / len(run_avgs)
    p80 = percentile_run(run_avgs)
    binding = binding_speed(run_avgs)
    speed_ok, size_ok = binding <= SPEED_TARGET, size.data_pct <= SIZE_TARGET_PCT
    print("")
    print("=" * 78)
    print("SPEED  BINDING (mean+p80)/2: %s ops/frame   (target <= %s)  %s"
          % (format(int(binding), ","), format(SPEED_TARGET, ","),
             "PASS" if speed_ok else "OVER"))
    print("SPEED  mean run-average   : %s ops/frame" % format(int(mean), ","))
    print("SPEED  80th-pct run avg   : %s ops/frame" % format(int(p80), ","))
    print("SPEED  spread lo..hi      : %s .. %s ops/frame"
          % (format(int(min(run_avgs)), ","), format(int(max(run_avgs)), ",")))
    print("SPEED  raw (menu included): mean %s, 80th-pct %s ops/frame"
          % (format(int(sum(raw_avgs) / len(raw_avgs)), ","),
             format(int(percentile_run(raw_avgs)), ",")))
    print("SIZE   words              : %s = %.2f%% of 2^%d   (target <= %.0f%%)  %s"
          % (format(size.data_words, ","), size.data_pct, size.ceiling.bit_length() - 1,
             SIZE_TARGET_PCT, "PASS" if size_ok else "OVER"))
    print("SIZE   span / file        : %s words (%.2f%%) / %s bytes"
          % (format(size.span_words, ","), size.span_pct, format(size.file_bytes, ",")))
    print("=" * 78)
    return speed_ok and size_ok


# ----------------------------------------------------------------------------------------------
# G5: are the ten games actually different games? (cheap -- the oracle, no fj)
# ----------------------------------------------------------------------------------------------

class GameSim:
    """M7 P6+P7 (O3, docs/gp-p67-interface.md section 10) -- THE GAME the binary plays, stepped as the model: the
    World at the game tier's modes (wall_renderer.MONSTER_MODE / PLAYER_MODE, "full" / "full"), the game picture's
    "seen" sight rule (doomfj.sight.SeenHook: each tic's picture marks the next tic's seen monsters) and the monsters'
    tempo (world.MONSTER_TICS_PER_FRAME), from the boot image's level start (BOOT_SKILL; P10: gamespeed leaves the
    menu by NEW GAME at BOOT_SKILL -- m2_std_gate's boot pick -- whose restart is that level start). Since P6+P7 the player is BLOCKED by monsters, picks things up, and can
    be hurt and die, and the monsters chase him twice a frame -- a door-only replay (DoorSim's step_sim) no longer
    walks where the binary walks. `step` / `ds` / `order` / `doors_ever` / `reset` are DoorSim's interface, so
    validate_scripts and gamespeed_trail.py's records read either."""

    def __init__(self, wad=DEFAULT_WAD, mapname=DEFAULT_MAP):
        from doomfj.wad import WadFile
        self.mw = WadFile.from_path(str(ROOT / wad))
        self.mapname = mapname
        self.reset()
        self.order = list(self.w.door_order)
        self.passes = dict(self.w.door_pass)
        self.ever = {si: 0 for si in self.order}

    def reset(self):
        from doomfj.reference_model import SimState
        from doomfj.sight import SeenHook
        from doomfj.wall_renderer import BOOT_SKILL, MONSTER_MODE, PLAYER_MODE
        from doomfj.world import World
        from doomfj.world import player_resolves
        # #134: the player AIMS as the binary does -- with the window its picture recorded (combat.window_aim, written
        # by the seen hook's render), not the model default `aim_geometric`, which parted from the binary at the
        # aim window's edge (a pistol shot at game frame 69 of scratchpad/gp/p12_diverge_keys.json)
        aim = World.window_aim if player_resolves(PLAYER_MODE) else None
        self.w = World(self.mw, self.mapname, skill=BOOT_SKILL, monsters=MONSTER_MODE, player=PLAYER_MODE, aim=aim)
        self.w.set_sight_rule("seen", SeenHook(self.w, aim=aim is not None))
        self.ever = {si: 0 for si in getattr(self, "order", ())}
        ws = self.w.ws
        return SimState(ws.px, ws.py, ws.pangle, self.mapname)

    @property
    def ds(self):
        return {si: (self.w.ws.d_state[k],) for k, si in enumerate(self.w.door_order)}

    def step(self, st, kd):
        from doomfj.reference_model import SimState
        from doomfj.world import KEYS
        self.w.tic({k: bool(kd.get(k)) for k in KEYS})
        ws = self.w.ws
        for k, si in enumerate(self.w.door_order):
            self.ever[si] = max(self.ever[si], ws.d_state[k])
        return SimState(ws.px, ws.py, ws.pangle, self.mapname)

    def doors_ever(self):
        return sum(1 for si in self.order if self.ever[si] >= self.passes[si])


def validate_scripts(n_runs=10, n_frames=100, wad=DEFAULT_WAD, mapname=DEFAULT_MAP, quiet=False,
                     doors=True, trails=None):
    """Step the ORACLE through every script and report whether each run actually PLAYS.

    ⚠ WITH THE DOORS (fix/gamespeed-validate-doors). The binary boots with every door shut and opens
    one when a run holds `use` inside its box; this replay used to step a scene whose doors never
    open, so a run that walked through a door here was reported stopped in front of it -- run 0
    ended (831, 485) in the ship evidence while the binary ends at (831, 653). `doors=True` steps
    `onewalk.DoorSim` (the M2 gate's frame order: doors tic, then the player); `doors=False` is the
    old replay, kept only as the selftest's negative control (N6f).

    ⚠ The measure here is BLOCKED FRAMES, not distance travelled. The previous version reported
    only end-position spread and total distance, and passed a set of scripts in which nine of ten
    runs were pinned against geometry for the majority of their movement frames -- because a player
    scraping a wall still accumulates distance. A run that presses forward and does not move is
    measuring a stuck viewpoint, and the whole metric is a weighted average of viewpoints.

    Returns [(end_xy, travelled, move_frames, moved_frames, doors_opened)] per run. `trails`, when a
    list, receives each run's frames as (x, y, angle, door states) -- None for the doors-shut
    replay -- which is what gamespeed_trail.py compares with the binary, frame by frame.
    """
    rm, scene, sp = _oracle(wad, mapname)
    dsim = None
    if doors:
        # M7 P6+P7 (O3): the whole game the binary plays -- monsters, blocking, pickups, damage (GameSim); before
        # P6 the binary's player met only its doors and lifts (onewalk.DoorSim, kept for the trail's controls)
        dsim = GameSim(wad, mapname)
    out = []
    for r in range(n_runs):
        st, travelled, move_frames, moved_frames = (dsim.reset() if dsim else sp), 0, 0, 0
        frames = []
        for kd in script(r, n_frames, wad, mapname):
            prev = (st.x, st.y)
            st = dsim.step(st, kd) if dsim else rm.step_sim(st, kd, scene=scene)
            frames.append((st.x, st.y, st.angle,
                           tuple(dsim.ds[si][0] for si in dsim.order) if dsim else None))
            d = abs(st.x - prev[0]) + abs(st.y - prev[1])
            travelled += d
            if kd.get("forward") or kd.get("back"):
                move_frames += 1
                if d >= UNIT:
                    moved_frames += 1
        ex, ey = st.x >> 16, st.y >> 16
        opened = dsim.doors_ever() if dsim else 0
        out.append(((ex, ey), travelled >> 16, move_frames, moved_frames, opened))
        if trails is not None:
            trails.append(frames)
        if not quiet:
            blocked = 100.0 * (move_frames - moved_frames) / max(1, move_frames)
            print("  run %2d: ends (%6d,%6d)  %5d from spawn  %6d travelled  "
                  "moved on %3d/%3d move-frames (%.0f%% blocked)  %s"
                  % (r, ex, ey,
                     int(((((st.x - sp.x) >> 16) ** 2) + (((st.y - sp.y) >> 16) ** 2)) ** 0.5),
                     travelled >> 16, moved_frames, move_frames, blocked,
                     "opened %d door(s)" % opened if dsim else "doors never open"),
                  flush=True)
    ends = [row[0] for row in out]
    spread = max(max(e[i] for e in ends) - min(e[i] for e in ends) for i in (0, 1))
    if not quiet:
        worst = max(100.0 * (m - mv) / max(1, m) for _e, _t, m, mv, _o in out)
        print("  distinct end cells: %d/%d ; widest spread %d units ; worst run %.0f%% blocked"
              % (len({(x // 64, y // 64) for x, y in ends}), n_runs, spread, worst), flush=True)
    return out, spread


def write_tours(path, out, spread, n_frames=100):
    """M8 (gen_dryrun.py): the map's ten tours as a DRAFT -- their keys and where the MODEL ends them (GameSim). Not a
    record: gamespeed_trail.py --record writes the binary's, which --validate and --selftest hold the tours to."""
    import hashlib
    import json
    keys = [script(r, n_frames) for r in range(len(out))]
    doc = {"map": DEFAULT_MAP, "status": "DRAFT -- generated tours, not a record (gamespeed_trail.py --record)",
           "frames": n_frames, "tour_targets": [list(t) for t in _tour_plan(DEFAULT_WAD, DEFAULT_MAP)[1]],
           "model_ends": [list(r[0]) for r in out], "model_doors": [r[4] for r in out],
           "moved_frames": [[r[3], r[2]] for r in out], "spread": spread,
           "keys": [[sorted(k for k, v in kd.items() if v) for kd in ks] for ks in keys],
           "generator_sha16": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]}
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(doc, indent=1) + "\n", encoding="ascii", newline="\n")
    print("wrote %s (%d tours)" % (path, len(keys)), flush=True)


# ----------------------------------------------------------------------------------------------
# R9: the negative controls
# ----------------------------------------------------------------------------------------------

def selftest(fjm=None):
    fails = []

    def check(name, cond, detail=""):
        print("  %-58s %s%s" % (name, "ok" if cond else "FAIL", ("  " + detail) if detail else ""),
              flush=True)
        if not cond:
            fails.append(name)

    print("gamespeed selftest -- a metric that cannot fail is not a metric", flush=True)

    # N1  THE VACUITY CONTROL. A short run returns a small op total and reads as a WIN. Drive the
    #     harness with a runner that presents fewer frames than asked and require it to RAISE.
    #     At the metric's own 100 frames: at 4 frames the planner's "ten distinct runs" assert
    #     (d990f8f, 2026-09-12) fired before the runner was ever called, and N1 FAILED on main
    #     from that day (fix/gamespeed-validate-doors). The routes are planned once and cached,
    #     so N6 reuses them.
    def short(_f, per_frame):
        return 1_000, len(per_frame) - 1                  # one frame missing, tiny op count

    try:
        measure_speed("x", n_runs=1, n_frames=100, calibrate=False, runner=short)
        check("N1 a short run is REJECTED, not reported as a win", False, "it returned a number!")
    except AssertionError as e:
        check("N1 a short run is REJECTED, not reported as a win", "presented" in str(e))

    def exact(_f, per_frame):
        return 1_000, len(per_frame)

    try:
        measure_speed("x", n_runs=1, n_frames=100, calibrate=False, runner=exact)
        check("N1 a full-length run is ACCEPTED (the control is not just always-raise)", True)
    except AssertionError:
        check("N1 a full-length run is ACCEPTED (the control is not just always-raise)", False)

    # N2  THE MENU-SUBTRACTION CONTROL. The menu ops must actually leave the numerator.
    per_op = 7_000

    def linear(_f, per_frame):
        return 500_000 + per_op * len(per_frame), len(per_frame)      # 500k startup + per frame

    avgs, raws, menu = measure_speed("x", n_runs=1, n_frames=100, calibrate=True, runner=linear)
    want = per_op                                          # startup+menu removed -> exactly per_op
    check("N2 menu+startup is measured", menu == 500_000 + per_op * MENU_FRAMES,
          "menu_ops=%s" % format(menu, ","))
    check("N2 game-only average removes it exactly", abs(avgs[0] - want) < 1e-9,
          "got %.1f, want %d" % (avgs[0], want))
    check("N2 the RAW average still contains it (so the two differ)", raws[0] > avgs[0],
          "raw %.1f > game-only %.1f" % (raws[0], avgs[0]))

    # N3  THE SENSITIVITY CONTROL. The per-frame figure must be independent of how many frames we
    #     ran -- if it drifts with the frame count it is measuring the harness, not the game.
    a100, _, _ = measure_speed("x", n_runs=1, n_frames=100, calibrate=True, runner=linear)
    a200, _, _ = measure_speed("x", n_runs=1, n_frames=200, calibrate=True, runner=linear)
    check("N3 the metric is per-frame (2x frames -> same per-frame cost)",
          abs(a100[0] - a200[0]) < 1e-6, "%.1f vs %.1f" % (a100[0], a200[0]))

    # N4  THE PERCENTILE CONTROL. It must pick a RUN, and the right one.
    check("N4 80th-pct of 1..10 is the 8th run", percentile_run(list(range(1, 11))) == 8,
          "got %s" % percentile_run(list(range(1, 11))))
    check("N4 it returns a member of the set, never an interpolation",
          percentile_run([1.0, 5.0, 9.0]) in (1.0, 5.0, 9.0))
    check("N4 it is order-independent",
          percentile_run([10, 3, 7, 1]) == percentile_run([1, 3, 7, 10]))
    # N4b THE BINDING METRIC: strictly between the mean and the p80, and it MOVES with both.
    xs = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
    m, p = sum(xs) / len(xs), percentile_run(xs)
    check("N4b binding is the average of the mean and the p80",
          abs(binding_speed(xs) - (m + p) / 2) < 1e-9, "mean %.1f p80 %.1f -> %.1f"
          % (m, p, binding_speed(xs)))
    check("N4b it lies between them (never outside)", m <= binding_speed(xs) <= p)
    lowered = xs[:-1] + [10.0]                     # make the SLOWEST run fast: mean falls, p80 same
    check("N4b it responds to a change the p80 alone cannot see",
          binding_speed(lowered) < binding_speed(xs),
          "%.1f -> %.1f while p80 stays %.1f"
          % (binding_speed(xs), binding_speed(lowered), percentile_run(lowered)))

    # N5  THE SIZE CONTROL is fjmsize's, and it is a different file -- assert the wiring, and that
    #     the ceiling this file compares against is derived rather than typed.
    check("N5 the ceiling is derived from the width, not a literal",
          ceiling_words(32) == 134_217_728 and ceiling_words(64) != ceiling_words(32))

    # N6  THE SCRIPT CONTROL (gap G5), and the one that failed to do its job the first time.
    #     The old version checked `travelled >= 64` per run, which a player scraping a wall for
    #     95% of a run still satisfies -- so it passed a script set whose 80th-percentile run
    #     moved on 5 of 92 movement frames. The check is now PER FRAME: of the frames that press
    #     forward or back, how many actually displaced the player?
    print("  -- stepping the oracle through the 10 scripts ...", flush=True)
    try:
        rows, spread = validate_scripts(quiet=True)
        ends = [row[0] for row in rows]
        cells = len({(x // 64, y // 64) for x, y in ends})
        blocked = [100.0 * (m - mv) / max(1, m) for _e, _t, m, mv, _o in rows]
        check("N6 the 10 scripts end in >= 6 distinct 64-unit cells", cells >= 6,
              "%d distinct of 10" % cells)
        check("N6 they spread over >= 256 units", spread >= 256, "%d units" % spread)
        check("N6 EVERY run moves on >= 60%% of its movement frames",
              max(blocked) <= 40.0, "worst run %.0f%% blocked" % max(blocked))
        check("N6 no run is mostly stuck (the old check passed at 95%% blocked)",
              max(blocked) < 95.0, "worst %.0f%%" % max(blocked))
        check("N6 every run travels >= 256 units from where it began",
              min(t for _e, t, _m, _mv, _o in rows) >= 256,
              "min %d units" % min(t for _e, t, _m, _mv, _o in rows))
        # N6e THE BINARY'S WALK (fix/gamespeed-validate-doors): every run must end where the
        #     binary's ends and open the doors the binary's opens -- BINARY_ENDS / BINARY_DOORS,
        #     read from blocked27 through the probe.
        got = [(row[0], row[4]) for row in rows]
        rec = binary_record()                        # M8: the map's record (E1M1: the constants above)
        if rec is None:
            raise AssertionError("no binary record for %s: run gamespeed_trail.py --map %s --fjm <its game "
                                 "binary> --labels <its table> --record" % (DEFAULT_MAP, DEFAULT_MAP))
        ends, bdoors, rec_keys, source = rec
        want = list(zip(ends, bdoors))
        check("N6e --validate ends where the binary ends, doors opened included (10 runs)",
              got == want, "parts on runs %s" % [r for r, (a, b) in enumerate(zip(got, want)) if a != b]
              if got != want else "10/10 (%s)" % source)
        # N6f ITS NEGATIVE CONTROL: the old replay, every door shut, must FAIL N6e -- run 0 holds
        #     `use` in a door's box, and the binary walks through that door.
        shut, _ = validate_scripts(n_runs=1, quiet=True, doors=False)
        check("N6f the doors-shut replay FAILS it (run 0 stops at the shut door)",
              (shut[0][0], shut[0][4]) != want[0],
              "doors shut: run 0 ends %s, %d door(s); the binary: %s, %d"
              % (shut[0][0], shut[0][4], ends[0], bdoors[0]))
        # N6g the host test replays RECORDED keys of runs 0 and 1 (the planner costs ~75 s): they
        #     must still be script(0)'s and script(1)'s, or that test checks walks nobody plays. CI
        #     does not run this -- the ship gate's step 3 does.
        check("N6g the host test's recorded keys are script(0)'s and script(1)'s",
              rec_keys == {"0": script(0), "1": script(1)}, "runs %s" % sorted(rec_keys))
    except Exception as e:                                             # noqa: BLE001
        check("N6 the oracle can step the 10 scripts", False, "%s: %s" % (type(e).__name__, e))

    # N7  DETERMINISM, on a real binary if one was given. Heavy, so it is opt-in.
    if fjm:
        print("  -- N7 needs two real runs of %s ..." % fjm, flush=True)
        o1, _ = one_run(fjm, full_script(0, 10))
        o2, _ = one_run(fjm, full_script(0, 10))
        check("N7 the same script twice gives the SAME op count", o1 == o2,
              "%s vs %s" % (format(o1, ","), format(o2, ",")))
        o3, _ = one_run(fjm, full_script(1, 10))
        check("N7 a DIFFERENT script gives a different op count", o1 != o3,
              "%s vs %s" % (format(o1, ","), format(o3, ",")))
    else:
        print("  (N7 determinism skipped -- pass --fjm <path> to run it)", flush=True)

    print("")
    print("SELFTEST %s%s" % ("PASS" if not fails else "FAIL",
                             "" if not fails else ": " + ", ".join(fails)), flush=True)
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fjm", default="build/doom_e1m1_menu.fjm")
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--frames", type=int, default=100)
    ap.add_argument("--no-calibrate", action="store_true",
                    help="do not measure/subtract the menu+startup constant")
    ap.add_argument("--validate", action="store_true",
                    help="G5: step the oracle, doors included, through the 10 scripts and show "
                         "where they go")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--tours-out", help="--validate: also write the ten tours (keys, the model's ends) here as a DRAFT "
                                        "(gen_dryrun.py) -- the record a binary's trail is held to is "
                                        "gamespeed_trail.py --record's, never this")
    a = ap.parse_args()

    if a.selftest:
        return selftest(a.fjm if ("--fjm" in sys.argv and Path(a.fjm).exists()) else None)
    if a.validate:
        out, spread = validate_scripts(a.runs, a.frames)
        if a.tours_out:
            write_tours(a.tours_out, out, spread, a.frames)
        return 0

    from doomfj.mapprofile import check_binary
    check_binary(a.fjm, DEFAULT_MAP)            # M8: E1M1's default binary is not another map's
    size = read_fjm_size(a.fjm)
    print("SIZE: %s" % size, flush=True)
    run_avgs, raw_avgs, _ = measure_speed(a.fjm, a.runs, a.frames, calibrate=not a.no_calibrate)
    ok = report(run_avgs, raw_avgs, size)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
