"""M12rr — the SHARED runtime wall-renderer emitter. Extracted from the M12nn capstone test so the SHIPPED
`build_doom` binary and the byte-exact golden test emit the *same* renderer (R6 single-source) — every
space optimization (M12oo pass-2 trampoline, M12pp/qq xor_by + xor-involution walk) is baked into this one
emitter, so build_doom inherits them for free.

`emit_wall_renderer(wad, mapname, cfg)` returns the renderer `main` fj text; assemble it with the fixed
include set [fj_consts, present, projection, frame_render, <main>]. The viewpoint is read from
stdin at runtime (`vx vy va`, signed decimal) so ONE assembled binary renders any E1M1 viewpoint — exactly
the two-pass runtime renderer (B'): a runtime BSP-walk pass 1 fills the per-column param arrays, then the
unrolled pass 2 rasters them through the shared-compare trampoline.
"""
from __future__ import annotations

import math
import struct

from pathlib import Path

from doomfj.lut_generator import (
    generate_dispatch_table_fj,
    generate_xtoviewangle_lut_fj, generate_finetangent_lut_fj, generate_trig_idioms_fj,
    generate_tantoangle_lut_fj, generate_viewangletox_lut_fj, generate_slopediv_recip_lut_fj,
    generate_slopediv_recip8_lut_fj,
    generate_yslope_lut_fj, generate_zlight_lut_fj, generate_distscale_lut_fj,
    generate_emit_dispatch_table_fj, generate_yslope_packed_lut_fj, generate_zlight_packed_lut_fj,
)
from doomfj.reference_model import STRAFE_MOVE                                   # M7 P4.1
from doomfj.reference_model import (ANG90, ANGLE_TURN, ANGLE_TURN_TAP, FORWARD_MOVE, MAX_STEP,
                                    ML_BLOCKING, PLAYER_HEIGHT, PLAYER_RADIUS,
                                    apply_sector_heights, spawn_state)
from doomfj.config import DOOR_TOP_STEP_LEGACY, Config, map_cfg              # M8: a map's SWITCH_TEX
from doomfj import screenwire as SW                                         # the screen API (flipjump io_devices/README.md)
from doomfj import switches as _switches, switchcode as _switchcode        # M8: the switch textures
from doomfj.wireformat import (MAGIC as WIRE_MAGIC, STATE_TAG as WIRE_STATE_TAG,
                               STATE_BYTES as WIRE_STATE_BYTES, THING_TAG as WIRE_THING_TAG,
                               BINDING_OUT_BYTES as WIRE_BINDING_OUT_BYTES,
                               KEY_FORWARD_MASK, KEY_BACK_MASK,
                               KEY_TURN_LEFT_MASK, KEY_TURN_RIGHT_MASK, KEY_USE_MASK,
                               KEY_STRAFE_LEFT_MASK, KEY_STRAFE_RIGHT_MASK)     # M7 P4.1
from doomfj.mapcompiler import (bake_bsp, _bsp_as_code, _bsp_descend_code, _bytes_stream,
                                NF_SUBSECTOR, seg_affine_coeffs, bbox_gate_boxes,
                                thing_live_subsectors,
                                assert_thing_live_survives_prune)
from doomfj.reference_model import (ReferenceModel, WALL_BG, WPX_RUN_CAP, STEP_FACE_BASE,
                                    SPRITE_HD_H, SPRITE_TIERS, sprite_tier_list,
                                    DEG_SOFT_SCENERY, DEG_MINH2_SCENERY, DEG_SOFT_MON,
                                    DEG_MINH2_MON, DEG_SPRB_MINH, DEG_SLIVER_W,
                                    DEG_STACK_SCALE, DEG_PNEAR, DEG_DDA_FACES,
                                    DEG_LIP_SCALE, DEG_SPR_LOWRES_H,
                                    DEG_SPR_NEAR_TZ,
                                    STEP_SEG_BUDGET, SPRITE_HEIGHT_BUCKETS, THING_BUDGET,
                                    MONSTER_BUDGET, MONSTER_TYPES, DRAW_ACTOR_TYPES, MIN_SPRITE_H,
                                    MIN_SPRITE_H_MONSTER, VANISHABLE_TYPES,
                                    SPRITE_MINZ, sprite_bucket, sprite_bucket_height,
                                    COLORMAP_LIGHTS, LIGHT_SHIFT, SLOPERANGE, build_scene)
from doomfj.texturecompiler import (compile_colormap, composite_texture,
                                    texture_texels, _texel_table, downscale_canvas,
                                    colormap_values, _index_nibbles, generate_colormap_packed_table_fj)
from doomfj.doorcode import WAIT_NIBBLES, door_decls, door_line_ids, door_tic_lines
from doomfj.doorcode import card_pickup_lines, walkover_lines   # M7 P2a.1
from doomfj.doors import door_kinds, walkover_triggers                    # M7 P2a.1
from doomfj.doors import switch_boxes as door_switch_boxes                 # M8 L2
from doomfj.doors import exit_boxes                                        # M7 P2a.2
from doomfj.doors import door_contact_geo                                  # M7 P2b
from doomfj.movers import (LIFT_USE_SPECIALS,                              # M7 P2b
                           lift_states, lift_walk_triggers, use_line_boxes)
from doomfj import movers as _movers                                       # M8 F1.3: floor groups, the table
from doomfj.movercode import lift_tic_lines, lift_walk_lines, mover_decls, use_line_lines
from doomfj.movercode import floor_tic_lines, floor_walk_lines            # M8 F1.3
from doomfj.doorcode import _box_test                                     # M7 P2a.2: the exit's box
from doomfj.menu import LEVEL_DONE_SCR                                    # M7 P2a.2
from doomfj.menu import HELP_GAME_SCR, HELP_MENU_SCR, MAIN_HELP_SCR      # M7 P3.4
from doomfj.menu import MAIN_EXIT_SCR                                     # P9: the EXIT item
from doomfj.menu import MAIN_RESUME_SCR                                   # P10: the RESUME item
from doomfj.menu import LEVEL_DONE_ENTER, LEVEL_DONE_HOLD_LAST, LEVEL_DONE_SCREENS   # P10: LEVEL COMPLETE's hold
from doomfj import statcode as _statcode                                  # P10: LEVEL COMPLETE's stats
from doomfj import teleportcode as _teleportcode                          # M8 L4: the WR teleports
from doomfj import exitcode as _exitcode                                  # M8 C9: the secret and W1 exits
from doomfj import doors as _doors_mod                                    # M8 C9: exit_walk_triggers
from doomfj import lightcode as _lightcode                                # M8: the sector light thinkers
from doomfj import lights as _lights                                      # M8: ... and their rules
from doomfj import scrollcode as _scrollcode                              # M8: the scrolling wall (special 48)
from doomfj import keyboard as _keyboard                                   # P9: the press latch
from doomfj import automap as _automap                                     # M8: the map page
from doomfj import doors as _doors, doorcode as _doorcode                  # M8 C3: the door kinds of E1M3..E1M9
from doomfj import shotcode as _shotcode                                   # M8 C3: the GR 46 shot doors
from doomfj.menu import AMAP_CODES, MAIN_MAP_SCR, MAP_GAME_SCR, MAP_MENU_SCR   # M8: the map page's states
from doomfj.spritebank import rowmap_table          # M7 P1.6: the native-list bank's rowmap
from doomfj.wad import decode_picture
from doomfj.doors import (DEFAULT_QUANT as DOOR_QUANT, door_states, heights_for_states,
                          pass_state, use_boxes_xy)
from doomfj.lut_generator import (generate_bands_walk_fj, generate_state_switch_fj, generate_pair_state_switch_fj,
                                  generate_w1r_walls_fj)
from doomfj.tables import (sine_table, tantoangle_table, slopediv_recip8_table,
                           slopediv_recip_table, viewangletox_table, xtoviewangle_table)


NLJ = chr(10)   # newline constant for generated .fj text

# ── THE SHIPPED TIER, pinned ──────────────────────────────────────────────────────────────────────
# These were `emit_wall_renderer` parameters until the flag retirement, and each now has exactly one
# value. They live HERE, at module scope, rather than being re-stated by each reader, because a
# description of the build that is a SECOND EXPRESSION drifts: `metrics["persisted_labels"]` said 9
# while the reset persisted 13, for exactly that reason, and `build.py` was re-stating these three
# as string literals in the same file that fixed it.
TIER = "lines/W1R/FT1+plane_near"      # what every gate log and metrics.json prints
WALL_MODE, FLOOR_MODE = "W1R", "FT1"   # M13-W1R walls, M13-FT1 floors
WALL_NOISE = True                      # V1's per-column grain -- what the W1R wall is MADE of
STATE_WIRE = "bin"                     # doomfj.wireformat; "dec" retired with the flag

# ── THE TIERS ─────────────────────────────────────────────────────────────────────────────────────
# ONE NAME instead of eight booleans. The owner's ask was "as few arguments as possible", and the
# reason a pile of flags kept growing is that every new combination needed a new one -- while the
# combinations themselves are few, named things: the game, the hosted renderer, a picture gate, a
# fixture that must stay cheap.
#
# ⚠ A NEW COMBINATION IS A NEW ROW HERE, NOT A NEW PARAMETER. That is the whole point. It also
# makes the set of buildable programs enumerable, which eight independent booleans never were:
# 256 nominal combinations, of which the repo ever used seven.
#
# `render` is not a lesser tier, it is the CHEAP one: no sprite bank, which is what keeps
# `tests/fj` at half an hour instead of overnight (the bank scales with the ASSET wad, ~104M
# characters and ~7 minutes to emit).
TIERS = {
    # the shipped playable binary: `fj build/doom_e1m1_menu.fjm --io pc`
    "game": dict(things=True, player_sim=True, collide=True, moving_things=True,
                 standalone=True, menu=True, doors=True, self_reset=True),
    # the hosted renderer a Python host drives over the wire -- what deg_gate and m14_gate certify
    "hosted": dict(things=True, player_sim=True, collide=True, moving_things=True),
    # ... and the same with runtime doors, which is what the M2 gates build
    "hosted-doors": dict(things=True, player_sim=True, collide=True, moving_things=True,
                         doors=True),
    # a picture gate: sprites, no simulation. The V-gates and deg_gate's own build.
    "visual": dict(things=True),
    # the cheap fixture tier: no sprite bank at all
    "render": dict(),
    # ── measurement tiers. They render a DIFFERENT program on purpose and exist so that pricing a
    # feature does not need a parameter; `ablate` prices work inside one program, these price the
    # program's shape.
    "hosted-nocollide": dict(things=True, player_sim=True, moving_things=True),
    "hosted-static": dict(things=True, player_sim=True, collide=True),
    # the fourth corner of m14_gate's two switches: no collision AND no runtime thing table
    "hosted-nosim-nocollide": dict(things=True, player_sim=True),
    # ... and the hosted renderer WITH the loop, which is what the label and fixed-point probes
    # actually drive. Added after review: `build_wall_renderer` defaulted things/player_sim/
    # collide/moving_things to TRUE while the emitter defaulted them FALSE, so a build call that
    # omitted them meant `hosted`, and the migration read it as `loop`.
    "hosted-loop": dict(things=True, player_sim=True, collide=True, moving_things=True,
                        self_reset=True),
}
TIER_FLAGS = ("things", "player_sim", "collide", "moving_things",
              "standalone", "menu", "doors", "self_reset")

# M7 P1.5: the game tier's SKILLS, DOOM's gameskill numbers -- the model's (docs/gp-skill-menu.md).
# The image boots at HARD: the skill the frozen combat set v2 runs at and the budget is sized on (D7).
from doomfj import gamedata as _gd                               # noqa: E402 (after the oracle)
SKILLS = (_gd.SK_EASY, _gd.SK_MEDIUM, _gd.SK_HARD)
BOOT_SKILL = _gd.SK_HARD
# M7 P3 (docs/gp-monsters.md): the game tier's MONSTER MODE -- the model mode its binary is exact against
# ("idle" P3.1, "wake" P3.2a, "chase" P3.2b, "decide" P3.2c, "full" P5: the attacks land -- the bullets, the claw and
# the bite through hurtcode's dp_go, the imp's fireball through projcode's pool)
# M7 P8a: "final" -- knockback (K) and infighting (I): docs/gp-final-plan.md
MONSTER_MODE = "final"
# M7 P4 (docs/gp-combat.md section 1): the game tier's PLAYER MODE -- the model mode its weapon is exact against
# ("walk" through P4.0, "fire" P4.1: the trigger without its effects, "hit" P4.2); a mode whose shots hurt
# (damagecode.DAMAGE_PLAYER_MODES) adds the monsters' damage to p31_parts -- MONSTER_MODE must then decide ("decide" or
# "full"); M7 P5: "fx" ("hit" + the blood a hit spawns) is the one a "full" MONSTER_MODE pairs with (hurtcode.hurt_on:
# the player can be hurt exactly when the monsters' attacks land -- monstercode.p31_parts asserts the pair)
# M7 P6+P7: "full" -- the player loots (pickups, blocking, nukage, berserk, barrels, drops) and is mortal (the dead
# latch, the death think and its turn to the killer, the restart on use)
# M7 P8a: "final" -- the dying view sinks (A), knockback (K), the compositor rules D3 a / b (C): docs/gp-final-plan.md
PLAYER_MODE = "final"                    # M7 P4.2a: the shot resolves and hurts; P4.2b: and it is HEARD; P5: it BLEEDS


def tier_flags(tier: str) -> dict:
    """The eight booleans a tier name stands for. Unknown names fail LOUDLY and list the choices --
    a typo that silently built a different program is the failure this replaces."""
    if tier not in TIERS:
        raise ValueError("unknown tier %r -- choose one of: %s. A new combination is a new row in "
                         "wall_renderer.TIERS, not a new parameter." % (tier, ", ".join(sorted(TIERS))))
    return {flag: TIERS[tier].get(flag, False) for flag in TIER_FLAGS}


def tier_cfg(cfg, tier: str):
    """M7 P4.0 (docs/gp-combat.md section 2, D6): the Config a tier is emitted AND assembled with. The game tier (the
    one with a menu) has the status bar, so its view is `hud.VIEW_ROWS` rows -- whatever config the caller passed, so a
    100-row game binary cannot be built. Every other tier keeps the whole screen. `build_wall_renderer` (which writes
    the fj constants: VIEW_H, CENTERY) and `emit_wall_renderer` both go through here, so the two cannot disagree."""
    from dataclasses import replace
    from doomfj import hud
    cfg = cfg or Config()
    return replace(cfg, VIEW_ROWS=hud.VIEW_ROWS) if tier_flags(tier)["menu"] else cfg
# The V-tier picture features, retired into the default when their gates certified:
# V2 sky, V3 step faces, V5 stacked step faces, the thing bbox cull, and the 25M-CAP
# degradation package. Reported by `metrics['features']` FROM HERE, because every
# gate log in the repo reads those keys and a description of the build that is a
# second expression drifts (see persisted_labels).
STEPS = STACK_STEPS = BBOX_CULL = DEG = True


def map_has_sky(secs) -> bool:
    """Does this map use the sky flat at all? THE one source for that question.

    `SKY` used to sit in the line above as a constant True, which was a second expression: the
    emitter asked the map (`_has_sky`) while `metrics["features"]["sky"]` asserted True even for a
    wad with no F_SKY1 ceiling. Same shape as the persisted_labels bug, so the same fix."""
    return any(sec.ceil_tex.upper() == "F_SKY1" for sec in secs)


BSn = chr(10)          # a newline, spelled without an escape


def _pfx(mapname: str) -> str:
    """The BSP-as-code label prefix for a map (lowercased, flipjump-legal)."""
    return mapname.lower().replace("-", "_")


# E1M6 v2's cut: the maps whose mm_things tests the slots against per-call windows (monstermove._window_lines). A map
# joins when it re-ships: its binary changes, so its recorded sha256 would no longer be reproduced.
MM_WINDOW_MAPS = frozenset({"E1M6"})


def _mm_window(mapname: str, verts) -> bool:
    """whether mm_things is windowed on this map; the windows are exact only while every coordinate difference (and
    nx +- bd) stays inside int16, so the map's extent is asserted with room for the step and the widest box"""
    if mapname.upper() not in MM_WINDOW_MAPS:
        return False
    extent = max(max(abs(x), abs(y)) for x, y in verts)        # cmap.vertexes: (x, y)
    assert extent < 16000, "mm_things window: %s reaches %d (the int16 windows need < 16000)" % (mapname, extent)
    return True


# ⚠ CR-2026-08 (TS-3/ST-7) — the sprite registers a BAKED thing's `hex.xor_by` block writes, in
# emission order with their declared widths. `sim.thing_pass` must clear every one of them at least
# this wide, because `hex.xor_by` is self-restoring ONLY from a zero register and the runtime
# `thing_load` leaves them holding the last thing. That correspondence spans two languages with no
# compiler between them; it shipped wrong once (25 px at (1869,479), 29 px at spawn). Both the
# emitter (which asserts it built from this) and `test_the_runtime_pass_clears_every_register_the_
# baked_block_xors` (which reads it) key off this tuple, so the lists cannot drift apart again.
# `sp_tzmax2` is present only when `deg`, `sp_base2` only when `DEG_SPR_NEAR_TZ`.
THING_XORBY_FIELDS = (("sp_x", 8), ("sp_y", 8), ("sp_z", 8), ("sp_left", 8), ("sp_w", 8),
                      ("sp_hh", 8), ("sp_tzmax", 8), ("sp_tzmax2", 8), ("sp_mon", 2),
                      ("sp_base", 4), ("sp_base2", 4), ("sp_dw", 2), ("sp_lt", 2))
# M7 P8a package C (D3 b, docs/gp-final-plan.md 1.3): bit 8 of frame.thing_record_body's `dsofts` -- the game tier at the
# P8a player mode (world.compositor_d3, the emitter's `_D3`) passes DEG_SOFT_SCENERY | this, which switches on the
# record's two `sp_ex` lines (a barrel: no soft raise, not counted); `hex.set 2` reads only the count's low byte. A
# BAKED barrel's xor_by blocks carry ("sp_ex", 1, 1) on top of THING_XORBY_FIELDS (`_baked_barrel_site`) -- the
# involution leaves it 0, and the runtime walk zeroes it after each record (sim.thing_pass_depth's `ex`)
D3B_SOFT_FLAG = 0x100


def _seg_xorby_block(label, fields, ret="xb_ret"):
    """The shared per-seg constant block `label` (emitted ONCE, fcall'd twice per visible seg — SET then CLEAR). M12pp:
    replaces the per-seg baked `hex.set` (each pays an @-dispatch to zero a reg it overwrites) with `hex.xor_by`
    (no @), kept correct by xor-INVOLUTION self-zeroing. `fields` = list of (regname, width, value) PURE
    compile-time constants. Correct ONLY on a zero register, so the zero-init seg regs self-restore each call.
    ⚠ Each value must FIT its width: `hex.xor_by n` xors only the low n nibbles of its constant, so a wider value is
    silently truncated (M7 P6+P7, 2026-10-06: the baked barrels' explosion light classes 279..426 in the 2-nibble
    `sp_lt` drew BEXPB..E with another class's shade rows -- b0 v6 R2-barrel-hall, 30 frames)."""
    lines = [f"  {label}:"]
    for reg, wdt, val in fields:
        assert not isinstance(val, int) or 0 <= val < 16 ** wdt, (
            f"{label}: hex.xor_by {wdt}, {reg}, {val} -- the constant does not fit {wdt} nibbles (xor_by truncates)")
        lines.append(f"    hex.xor_by {wdt}, {reg}, {val}")
    # M2-R3: a per-state block is reached through its door's switch and must return to the SWITCH's
    # register, not the call site's -- the switch is what the call site fcall'd.
    lines.append(f"    stl.fret {ret}")
    return lines


def switch_seg_blocks(label, fields_own, fields_used, cell):
    """M8 (doomfj.switches): (block lines, call lines) -- a switch seg's constant block twice, the fields of its own
    texture (state 0) and of its other one (state 1, the switch used), behind `generate_state_switch_fj` on the switch's
    0 / 1 cell (`lvdone` for the exit, `switchcode.cell(k)` for a latched one): `_door_blocks`' per-state idiom, whose
    blocks return to the switch (`dsw_<label>_x`). tests/fj/test_switch_tex_fj.py runs it"""
    blk = (_seg_xorby_block(f"{label}_st0", fields_own, ret=f"dsw_{label}_x")
           + _seg_xorby_block(f"{label}_st1", fields_used, ret=f"dsw_{label}_x"))
    blk += generate_state_switch_fj(f"dsw_{label}", [f"{label}_st0", f"{label}_st1"]).splitlines()
    return blk, [f"    dsw_{label}_go {cell}"]


def barrel_state_fields(tfields, row, floor_h: int, cls: int):
    """M7 P6 (docs/gp-p67-interface.md 5): a BAKED barrel's xor_by fields for one non-S_BAR1 state -- the map barrel's
    `tfields` (THING_XORBY_FIELDS' layout) with the art, depth bounds, bank regions and light class of the state's
    lump row `row` (monstercode.barrel_view_rows: (left, w, h, top, tzmax, tzmax2, base, base2, sp_mon, dw)) standing
    on a floor at `floor_h`. The light class `cls` is `ltw` = 2 BYTES in the animated game tier (frame.thing_record_body
    reads `2*ltw` nibbles from `sp_lt`, whose second byte `sp_lt_hi` is declared right behind it): its low byte goes in
    `sp_lt` and a non-zero high byte in `sp_lt_hi` -- zero between things (sim.thing_pass clears it; no baked thing
    writes it), so the xor involution restores it. The explosion lumps' heights (31, 40, 50, 53) are classes past 255."""
    assert 0 <= cls < 0x10000, cls
    new = {"sp_z": ((floor_h + row[3]) << 16) & 0xFFFFFFFF, "sp_left": (row[0] << 16) & 0xFFFFFFFF,
           "sp_w": (row[1] << 16) & 0xFFFFFFFF, "sp_hh": (row[2] << 16) & 0xFFFFFFFF, "sp_tzmax": row[4],
           "sp_tzmax2": row[5], "sp_mon": 0, "sp_base": row[6], "sp_base2": row[7], "sp_dw": row[9],
           "sp_lt": cls & 0xFF}
    out = [(n, w_, new.get(n, v)) for n, w_, v in tfields]
    return out + ([("sp_lt_hi", 2, cls >> 8)] if cls >> 8 else [])


def light_class_fields(tfields, cls: int):
    """M8 (doomfj.lights): a BAKED thing's xor_by fields (THING_XORBY_FIELDS' layout) at light class `cls` -- the
    block of one light state of a thing standing in an animated light sector. The class is `ltw` = 2 bytes in the
    animated game tier, so `barrel_state_fields`' rule: its low byte in `sp_lt`, a non-zero high byte in `sp_lt_hi`
    (zero between things; the involution restores it). A light state's class comes from the moving-things cross
    product, past the spawn pairs, so it can pass 255 where the stored light's did not."""
    assert 0 <= cls < 0x10000, cls
    out = [(n, w_, (cls & 0xFF) if n == "sp_lt" else v) for n, w_, v in tfields]
    return out + ([("sp_lt_hi", 2, cls >> 8)] if cls >> 8 else [])


def state_dispatch_lines(tag: str, cell: str, blocks) -> list:
    """`hex.switch` on the state nibble `cell` into `blocks[k]` (a list of lines) for state k, each ending at
    `<tag>_end`; states past the last reuse the last block. The landings' idiom: plain code, so `hex.set` is legal.
    A mover's leaf (its floor: emit_wall_renderer's `_mover_dispatch`) and, M8, an animated light's leaf (its sprite
    light base) -- the text is the closure's it replaced, line for line."""
    labs = [f"{tag}_{k}" for k in range(len(blocks))]
    assert 0 < len(labs) <= 16, (tag, len(labs))
    out = [f"    hex.switch {cell}, " + ", ".join(labs + [labs[-1]] * (16 - len(labs)))]
    for k, b in enumerate(blocks):
        out += [f"  {labs[k]}:", *b, f"    ;{tag}_end"]
    return out + [f"  {tag}_end:"]


def light_thing_blocks(label: str, cell: str, field_lists) -> tuple:
    """M8 (doomfj.lights): a BAKED thing in an animated light sector -- its xor_by block once per light state
    (`field_lists[k]`: `light_class_fields` at state k's class), each returning to the state switch, and the switch on
    the thinker's state nibble `cell` -> (block lines, the call line). The call site runs the call twice (SET, CLEAR),
    as it runs a static thing's `stl.fcall`: the state cannot change between the two (the walk reads, the world tic
    writes)."""
    blk = []
    for k, fields in enumerate(field_lists):
        blk += _seg_xorby_block(f"{label}_st{k}", fields, ret=f"dsw_{label}_x")
    blk += generate_state_switch_fj(f"dsw_{label}", [f"{label}_st{k}" for k in range(len(field_lists))]).splitlines()
    return blk, f"    dsw_{label}_go {cell}"


def solid_seg_call_lines(si: int, cid: int, rcall: list, pass2: list, shot_k=None) -> list:
    """a solid seg's calls in the BSP code: its geom block SET, pass 1 (the cull: `proceed`), on to `..._unseen` when
    culled, else the render block SET, pass 2 (`pass2`: the claim loop -- the ONLY writer of `drawn`), the render block
    CLEAR, and the geom block CLEAR. `shot_k` (M8 C3, doomfj.shotcode): a GR 46 line's index -- the window's drawn flags
    snapshotted before pass 1 and the record AFTER PASS 2. M8 w2fix: the record sat after pass 1, which reads `drawn`
    and never writes it, so it found no column claimed and recorded nothing (E1M9's fight F1: aim_sid all 0 where the
    model has 252 in columns 12-16, the pixels exact); None: the text without a record (E1M1 / E1M2, every non-GR seg)"""
    shot = shot_k is not None
    return [f"    stl.fcall seg{si}_geom_consts, xb_ret",
            *(_shotcode.pre_lines() if shot else []),
            "    stl.fcall seg_pass1_leaf, seg_ret",
            f"    hex.if0 1, proceed, ss{cid}_seg{si}_unseen",
            *rcall,
            *pass2,
            *(_shotcode.post_lines(shot_k) if shot else []),
            *rcall,
            f"  ss{cid}_seg{si}_unseen:",
            f"    stl.fcall seg{si}_geom_consts, xb_ret"]


def _seg_xorby_use(label, clear=True):
    """The SET / USE / CLEAR fcall sequence at the call site. `clear=False` drops the involution CLEAR (a TDD
    FAIL stub: seg regs accumulate across segs -> wrong values for every seg after the first)."""
    seq = [f"    stl.fcall {label}, xb_ret",      # SET  (0 -> vals)
           "    stl.fcall seg_pass1_leaf, seg_ret"]      # USE  (the leaf READS the seg regs)
    if clear:
        seq.append(f"    stl.fcall {label}, xb_ret")   # CLEAR (vals -> 0, the xor involution)
    return seq


# ⚠ RETIRED 2026-09-11: "tsprobe" and "tsmark". Their emit arm had been unreachable since
# rung 3a and no caller ever passed them; see the note in subsector_action's seg loop.
# ⚠ RETIRED 2026-09-11: "planes", "pass2", "colstub", "noflush". All four were ACCEPTED by the
# `assert ablate <= _ABLATE_MODES` below and then read by nothing, so `ablate={"planes"}` emitted
# the full program and measured a delta of zero -- which reads as "visplanes are free". The first
# two were worse than dead: they were DOCUMENTED in emit_wall_renderer's docstring as working
# knobs. Same failure shape as the tsprobe/tsmark arm retired the same day.
# tests/host/test_wall_renderer_helpers.py now requires every declared mode to have a consumer,
# so a mode cannot be declared and forgotten again.
_ABLATE_MODES = frozenset({"pass1", "segstub", "xrstub", "wedgestub",
                           "pnearprune", "pnearcol", "pnearwalk", "tsfull",
                           "emitnopair", "emitnowalk", "atantwice",
                           "slopetwice", "tabletwice",
                           "noprescan", "noproj", "projtwice", "scaletwice", "skyall",
                           "sprnoemit", "thingtwice"})

DW_BITS = 64                   # `dw` in address units at w=32 (2w), for baked dw-offsets
# ⚠ RETIRED 2026-09-11, the whole of M13-2S rung 3b: TS_ECAP (the per-column region cap), its
# overflow assert, the `entoff` offset table, and stream_render.fj's `flush_frame` /
# `entry_ptr_add`. `entoff` had been `if False else ""` since it was written, so the chain could
# not have assembled if anything called it -- which is the proof that nothing did. The design and
# its measurements stay in docs/handoff-m13-2s.md; the SHIPPED per-column entry point is
# stream_render.fj's `emit_col_lines`.
MAX_BANDS = 64                    # M13pS2c: band-list slots/column/region. Bound: a monotone half-window's
                                  # zidx walk gives <=32 distinct zrow runs (zlight[lvl][zidx] is monotone in
                                  # zidx with values in [0,31]); a horizon-STRADDLING window (negative-viewz
                                  # areas) is built as TWO half-window walks appended -> <=64 entries.
BAND_STRIDE = MAX_BANDS * 3        # packed bytes per column per region (run-length, base, zrow each entry)


def _int_part_lines(dst, src, neg, pos):
    """M14-b: the walk's INTEGER map coord out of a 16.16 position -- `dst[0:4] = src[4:8]`, then
    sign-extend nibbles 4..9 so the 10-nibble two's complement the BSP side test reads is exactly
    what `hex.input_dec_int 10` used to produce for the same coordinate. It is an arithmetic shift,
    so it floors; the decimal wire's integer coordinate meant the same thing."""
    return [f"hex.zero 10, {dst}", f"hex.mov 4, {dst}, {src} + 4*dw",
            f"hex.sign 4, {dst}, {neg}, {pos}",
            f"{neg}:", f"hex.set 6, {dst} + 4*dw, 0xFFFFFF", f";{pos}", f"{pos}:"]


def _player_sim_lines(collide: bool = False, strafe: bool = False, tap=None) -> list:
    """M14-c — ONE TIC OF THE PLAYER SIM, in fj. The exact mirror of
    `ReferenceModel.step_sim`: turn first, then a collision-free move along the NEW angle.

        angle += ANGLE_TURN on turn_left, -= ANGLE_TURN on turn_right   (mod 2**32)
        move   = +FORWARD_MOVE on forward, -FORWARD_MOVE on back        (both -> 0, so no move)
        x += FixedMul(move, cos(angle));  y += FixedMul(move, sin(angle))

    Two things are worth stating because they are where a mirror would drift:
      * the angle is modular, so `-= ANGLE_TURN` is emitted as `+= (2**32 - ANGLE_TURN)` -- one
        primitive, and bit-identical to the oracle's `& 0xFFFFFFFF` subtract;
      * `fixed_mul_unrolled` is the cheap form of `fixed_mul`, documented bit-identical, and the operands
        are in the oracle's order (move first, trig second).

    The key byte's bits are tested with `hex.if_flags`, whose mask is a set of NIBBLE VALUES: bit 0
    set is the 8 odd nibbles (0xAAAA), bit 1 is 0xCCCC, bit 2 is 0xF0F0, bit 3 is 0xFF00. Only the
    LOW nibble is read, so only key bits 0..3 exist.

    M7 P6+P7 (`tap`, the game tier): the turn is `reference_model.turn_step` -- ANGLE_TURN_TAP on the first frame of a
    held turn (the persisted flag `p_tnh` 0), ANGLE_TURN_HELD (= ANGLE_TURN) after it, and `p_tnh` becomes "a turn key
    is held now". Default: `strafe` -- the game tier's player, as `step_sim(tap=None)`. Off, every frame turns
    ANGLE_TURN and the text is the earlier one to the byte.
    """
    tap = strafe if tap is None else tap
    def _turn(sfx: str, rate: int) -> list:
        return [f"hex.if_flags pkeys, {KEY_TURN_LEFT_MASK:#06x}, simtl{sfx}_no, simtl{sfx}_yes",
                f"simtl{sfx}_yes:", f"hex.add_constant 8, viewangle, {rate & 0xFFFFFFFF:#x}",
                f"simtl{sfx}_no:",
                f"hex.if_flags pkeys, {KEY_TURN_RIGHT_MASK:#06x}, simtr{sfx}_no, simtr{sfx}_yes",
                f"simtr{sfx}_yes:", f"hex.add_constant 8, viewangle, {-rate & 0xFFFFFFFF:#x}",
                f"simtr{sfx}_no:"]
    # either turn key: the nibble values with bit 2 or bit 3 set
    either = KEY_TURN_LEFT_MASK | KEY_TURN_RIGHT_MASK
    turning = (_turn("", ANGLE_TURN) if not tap else
               [f"hex.if_flags pkeys, {either:#06x}, simth_no, simth_yes",
                "simth_yes:", "hex.if1 1, p_tnh, simth_held", "hex.set 1, p_tnh, 1",
                *_turn("p", ANGLE_TURN_TAP), ";simth_done",
                "simth_held:", *_turn("h", ANGLE_TURN), ";simth_done",
                "simth_no:", "hex.zero 1, p_tnh",
                "simth_done:"])
    fwd = FORWARD_MOVE & 0xFFFFFFFF
    # M7 P4.1 (the game tier, `strafe`): the side step -- `step_sim(strafe=True)` and the model's _player_move: the side
    # magnitude from the high nibble's strafe bits, then dx += FixedMul(side, sin), dy -= FixedMul(side, cos) after the
    # forward step, all along the NEW angle. A frame that neither moves nor strafes skips the trig as before.
    side = ([f"hex.zero 8, psid",
             f"hex.if_flags pkeys + dw, {KEY_STRAFE_RIGHT_MASK:#06x}, simsr_no, simsr_yes",
             "simsr_yes:", f"hex.add_constant 8, psid, {STRAFE_MOVE & 0xFFFFFFFF:#x}",
             "simsr_no:",
             f"hex.if_flags pkeys + dw, {KEY_STRAFE_LEFT_MASK:#06x}, simsl_no, simsl_yes",
             "simsl_yes:", f"hex.add_constant 8, psid, {-STRAFE_MOVE & 0xFFFFFFFF:#x}",
             "simsl_no:"] if strafe else [])
    return [
        *turning,
        "hex.zero 8, pmove",
        f"hex.if_flags pkeys, {KEY_FORWARD_MASK:#06x}, simfw_no, simfw_yes",
        "simfw_yes:", f"hex.add_constant 8, pmove, {fwd:#x}",
        "simfw_no:",
        f"hex.if_flags pkeys, {KEY_BACK_MASK:#06x}, simbk_no, simbk_yes",
        "simbk_yes:", f"hex.add_constant 8, pmove, {-FORWARD_MOVE & 0xFFFFFFFF:#x}",
        "simbk_no:",
        *side,
        # neither key, or both: the oracle does not move (M7 P4.1: unless it strafes)
        *(["hex.if0 8, pmove, simmv_nf", ";simmv_go", "simmv_nf:", "hex.if0 8, psid, simmv_done", "simmv_go:"]
          if strafe else ["hex.if0 8, pmove, simmv_done"]),
        # the finesine index is the BAM's top 12 bits (angle_shift = 32 - log2(TRIG_N) = 20 = 5
        # nibbles), exactly `read_sin`'s `(angle >> angle_shift) & (TRIG_N - 1)`
        "hex.mov 8, pangt, viewangle", "hex.shr_hex 8, 5, pangt", "hex.mov 3, pangi, pangt",
        "finesine.read_cos pmvc, pangi",
        "finesine.read_sin pmvs, pangi",
        "hex.fixed_mul_unrolled 8, 4, pmvdx, pmove, pmvc",
        "hex.fixed_mul_unrolled 8, 4, pmvdy, pmove, pmvs",
        *(["hex.fixed_mul_unrolled 8, 4, psdx, psid, pmvs", "hex.add 8, pmvdx, psdx",
           "hex.fixed_mul_unrolled 8, 4, psdy, psid, pmvc", "hex.sub 8, pmvdy, psdy"] if strafe else []),
        # M14-d: with collision on the move is a REQUEST -- `move_with_collision_lines` decides
        # where it actually lands. Without it the delta is applied straight, as M14-c shipped.
        *(["hex.mov 8, cm_dx, pmvdx", "hex.mov 8, cm_dy, pmvdy", ";simcollide"] if collide else
          ["hex.add 8, viewx, pmvdx", "hex.add 8, viewy, pmvdy"]),
        "simmv_done:",
    ]


def _state_wire_lines(*, sim: bool = False, collide: bool = False, door_lines=()) -> list:
    """The fj that reads one frame's world state (and, on the bin wire, echoes it back).

    Lives at module level so `tests/fj/test_state_wire.py` can assemble THE SAME TEXT in a
    seconds-long program instead of debugging it inside a 20-minute renderer build.

    "dec" is the historical wire: three decimals, position in whole map units.
    "bin" is M14's (doomfj.wireformat): a MAGIC byte, 16.16 x/y, a BAM angle and a key byte, with
    vx/vy derived from the position rather than the other way round. At an integer viewpoint both
    leave viewx/viewy/vx/vy holding identical bits -- which is what makes a bin frame byte-identical
    to a dec frame, and is what `scratchpad/m14_gate.py` gates."""
    # MAGIC first: a junk feed must still reach `bad:` and halt, or the R0 build gate (which feeds
    # one junk byte) would block reading the other 13 bytes and die on EOF instead of gating.
    return [
        "hex.input 1, wmagic",
        f"hex.if_flags wmagic + dw, 1<<0x{WIRE_MAGIC >> 4:X}, bad, wmagic_lo",
        "wmagic_lo:", f"hex.if_flags wmagic, 1<<0x{WIRE_MAGIC & 0xF:X}, bad, wmagic_ok",
        "wmagic_ok:",
        "hex.input 4, viewx", "hex.input 4, viewy", "hex.input 4, viewangle",
        "hex.input 1, pkeys",
        # M14-c: the tic runs BEFORE anything is derived from the state and before the echo, so the
        # frame is rendered from the state the host will be handed back -- DOOM's P_Ticker then
        # R_RenderPlayerView, and the reason one run really is one tic.
        # M2-R4: the use key -> `duse`, then one tic of every door. THE DOORS TIC FIRST, before
        # the player moves: it is what lets a door opened this frame be walked through on the same
        # frame, and both mirrors have to agree on the order or they disagree about that frame.
        *(["hex.zero 1, duse",
           f"hex.if_flags pkeys + dw, {KEY_USE_MASK:#06x}, duse_now, duse_yesw",
           f"duse_yesw:", "hex.xor_by 1, duse, 1",
           f"duse_now:", *door_lines] if door_lines else []),
        *(_player_sim_lines(collide) if sim else []),
        *_int_part_lines("vx", "viewx", "vxsx", "vxdone"),
        *_int_part_lines("vy", "viewy", "vysx", "vydone"),
        # ... and the state goes straight back out, so the host can relay it into the next frame
        # without recomputing anything: one screen message (doomfj.wireformat's host channel) of the
        # tag byte + three 4-byte words, ahead of the frame's own records.
        SW.fj_message_header(1 + WIRE_STATE_BYTES),
        f"stl.output_char {WIRE_STATE_TAG}",
        "stream.emit_bytes4 viewx", "stream.emit_bytes4 viewy", "stream.emit_bytes4 viewangle",
    ]


def _bindings_echo_lines(n_things: int) -> list:
    """The fj that hands the `n_things` runtime things' bindings (`thss_rt`) back to the host: one screen message
    (doomfj.wireformat's host channel) of the tag byte + 4 bytes a thing.

    At module level for `_state_wire_lines`' reason: `tests/fj/test_state_wire.py` runs THIS TEXT."""
    return [SW.fj_message_header(1 + WIRE_BINDING_OUT_BYTES * n_things),
            f"stl.output_char {WIRE_THING_TAG}",
            f"rep({n_things}, i) stream.emit_bytes4 thss_rt + i*16*dw"]


# M5 — how many `kb.poll` expansions one standalone frame runs. Each is its own expansion (a
# backward jump would re-enter dirtied cells; see src/fj/input.fj), a poll with no event costs a
# single input hex, and the device never EOFs on an idle poll — so this is a cheap upper bound on
# "key transitions in one frame", not a budget that can bind. A human cannot produce 8 transitions
# in a 200 ms frame; if one ever did, the extras are read on the NEXT frame, in order.
STANDALONE_POLLS = 8

# M3 -- the menu the standalone tier boots into. Entries only; the picture is derived
# (doomfj.menu), and the colours come from the wad's own PLAYPAL.
# M7 P3.4 (docs/gp-help.md): two items, NEW GAME and HELP -- up / down move between them. QUIT went:
# it never did anything (no item was selectable but NEW GAME, and the program has no quit).
# P9 (the owner's play-test, 2026-10-10): a third item, EXIT, under HELP -- enter on it halts the program (`mn_exit`).
DEFAULT_MENU = ["DOOM ON FLIPJUMP", "", "NEW GAME", "HELP", "EXIT"]
# which entry is highlighted. 2 = "NEW GAME" in DEFAULT_MENU -- an index that means nothing for a
# caller-supplied list, so `menu_entries` brings its own `menu_selected`.
DEFAULT_MENU_SELECTED = 2
# M7 P3.4: the main menu's HELP item -- the row `menu_scr` MAIN_HELP_SCR highlights. A caller-supplied
# menu must have one too (`_menu_lines` finds it by name).
MENU_HELP_ITEM = "HELP"
# P9: the main menu's EXIT item -- the row `menu_scr` MAIN_EXIT_SCR highlights; a caller-supplied menu must have one too
MENU_EXIT_ITEM = "EXIT"
# P10 (the owner's play-test, 2026-10-12: "Add menu resume when possible"): the RESUME item, right above NEW GAME --
# ONLY while a game is in progress (`g_live`; `main_menu_entries` adds it); `menu_scr` MAIN_RESUME_SCR highlights it
MENU_RESUME_ITEM = "RESUME"
# M8 (doomfj.automap; the owner, 2026-10-18): the main menu's MAP item, under HELP -- ONLY on a map with the map page
# (config.Config.AUTOMAP; `menu_entries_for` adds it); the oracle's menu.MAIN_MAP_SCR highlights it
MENU_MAP_ITEM = "MAP"
# M8: the map page's two cells, declared only on a map with the page. `amap` is the program's half of the oracle's
# map states (menu.AMAP_CODES: 1 the page opened from the world, 2 from the main menu, 3 the main menu on MAP; 0
# otherwise) -- `menu_scr` has no value left -- PERSISTED like `menu_scr` (build.automap_persist). `ev_map` is M's
# down edge, zeroed before every frame's polls like the other events (`standalone_key_lines`), so it is not restored.
AUTOMAP_STATE_DECLS = ["amap: hex.vec 1, 0", "ev_map: hex.vec 1"]

# M7 P1.5 -- the SKILL SCREEN NEW GAME opens (docs/gp-skill-menu.md): entry SKILL_MENU_FIRST + k is
# skill SKILLS[k], and `menu_sel` holds k. P10 (the owner's play-test, 2026-10-12: "skill screen default to medium"):
# baked to MEDIUM's (BOOT_MENU_SKILL) -- DOOM's default; the boot WORLD stays BOOT_SKILL's (hard: the frozen sets and
# gamespeed measure it, and a driver now picks it on this screen).
SKILL_MENU = ["CHOOSE SKILL", "", "EASY", "MEDIUM", "HARD"]
SKILL_MENU_FIRST = 2
BOOT_MENU_SKILL = _gd.SK_MEDIUM

# M7 P2a.2 -- the LEVEL COMPLETE screen the exit switch opens (docs/gp-exit.md; menu_scr = menu.LEVEL_DONE_SCR).
# P10: its picture is menu.level_done_* -- the title, the level's stats (doomfj.statcode), "PRESS ANY KEY"

from doomfj import restartcode as _restartcode                    # noqa: E402 (M7 P7)
from doomfj import hurtcode as _hurtcode                          # noqa: E402 (M7 P7: the death think's turn)
from doomfj import lootcode as _lootcode                          # noqa: E402 (M7 P6+P7 package B: the player's side)
from doomfj import powercode as _powercode                        # noqa: E402 (M8 C6: the timed powers)
from doomfj import knockcode as _knockcode                        # noqa: E402 (M7 P8a: knockback's hooks)
from doomfj import soulcode as _soulcode                          # noqa: E402 (M8 C8: the lost soul)


def _soul_var(w) -> list:
    """M8 C8: the skill-dependent solid decorations' indices (monstermove.static_blockers' `var`: their mc_don flags)"""
    from doomfj.monstermove import static_blockers
    return static_blockers(w)[1]

# M7 P1.5 -- the menu's own cells, declared with the standalone tier's globals below (so
# scratchpad/m5_setfile.py re-attaches them to the restore set at exactly these widths, as it does
# `mode`). `menu_scr` (0 = the main menu, 1 = the skill screen; M7 P2a.2 / P3.4: 2 LEVEL COMPLETE,
# 3 / 4 the help opened from the menu / the world, 5 the main menu on HELP) and `menu_sel` (the highlighted
# skill) are PERSISTED -- build.STANDALONE_PERSIST, the one intended hole in that set -- for the
# reason `mode` is: a screen that reset every frame could never be left. The EVENT cells are
# zeroed before every frame's polls (`_standalone_input_lines`), so a frame starts with none, and
# `rs_ret` is the restart block's fcall return register, which `stl.fret` leaves zero: ordinary
# residue, restored like any other.
MENU_STATE_DECLS = [
    "menu_scr: hex.vec 1, 0", f"menu_sel: hex.vec 1, {SKILLS.index(BOOT_MENU_SKILL)}",     # P10: MEDIUM
    "g_live: hex.vec 1, 0",            # P10: a game is in progress (menu.menu_step's `live`): 0 at boot
    # M7 P2a.2 (docs/gp-exit.md): the model's g_leveldone (the world frozen) and p_usedown (use held
    # last tic; 1 at the level start, G_PlayerReborn), persisted like `mode`
    "lvdone: hex.vec 1, 0", "pusedn: hex.vec 1, 1",
    "ev_enter: hex.vec 1", "ev_esc: hex.vec 1", "ev_up: hex.vec 1", "ev_dn: hex.vec 1",
    # M7 P3.4: the help key's event, zeroed before the polls like the four above
    "ev_help: hex.vec 1",
    "ev_any: hex.vec 1",               # P10: any key's down edge (LEVEL COMPLETE's), zeroed likewise
    "rs_ret: hex.vec w/4",
    # M7 P7 (doomfj.restartcode): the skill the restart restores to (NEW GAME sets it), the restart request (the
    # death think sets it on use), the level time -- all three PERSISTED (build.GAME_PERSIST)
    *_restartcode.game_decls(SKILLS.index(BOOT_SKILL)),
]

# M5 — the standalone tier's own globals, in ONE place (R6): the emitter declares them and
# scratchpad/m5_setfile.py re-attaches them to the restore set at exactly these widths, so a vec
# widened here without re-running that fails the build instead of leaving half a register
# unrestored. `kbstat`/`kbcode` are ordinary write-before-read scratch; the four flags are the
# PERSISTED held-key state (build.STANDALONE_PERSIST).
STANDALONE_SCRATCH_DECLS = [
    # M2-R4: the USE key's held flag. It is PERSISTENT like the four movement flags (the key is
    # held across frames and only the device's up/down events change it), so it goes in the same
    # list and the same persist set.
    "kb_u: hex.vec 1, 0",
    "kbstat: hex.vec 1", "kbcode: hex.vec 2",
    "kb_f: hex.vec 1", "kb_b: hex.vec 1", "kb_l: hex.vec 1", "kb_r: hex.vec 1",
    # M7 P4.1: the new held flags -- strafe left / right, fire, the number keys 1..4 (persisted with the others)
    "kb_sl: hex.vec 1", "kb_sr: hex.vec 1", "kb_fi: hex.vec 1",
    "kb_w1: hex.vec 1", "kb_w2: hex.vec 1", "kb_w3: hex.vec 1", "kb_w4: hex.vec 1",
    "kb_w5: hex.vec 1",                                                 # P9: '5', the rocket launcher
    # P9 (doomfj.keyboard): the press latch -- per-frame scratch, zeroed before every frame's polls, so NOT persisted
    # (the restore set carries it as ordinary residue, like the menu's ev_* events)
    _keyboard.NOW_DECL,
    # M7 P6+P7: a turn key was held last frame (reference_model.turn_step's `turnheld`: the turn's slow first frame).
    # Persisted like the held flags it follows (build.STANDALONE_PERSIST); the restart zeroes it.
    "p_tnh: hex.vec 1, 0",
    # M3: which frame producer runs. 1 = MENU, 0 = world, and it BAKES to 1 so the game boots
    # into the menu. Persisted like the key flags -- a mode that reset every frame would flicker
    # between the two pictures. It is declared even when the menu is off (two words) so both
    # standalone tiers share one restore set.
    "mode: hex.vec 1, 1",
    # M7 P1.5: the skill menu's cells (MENU_STATE_DECLS, above)
    *MENU_STATE_DECLS,
]


def list_restart_lines(nss: int, nthings: int, per_skill, list_bits: int = 8) -> tuple:
    """M7 P1.5 -- the restart block's LIST fragment, as (the shared routine's lines, [each skill's lines]): the shared
    half zeroes every list cell (`nss` heads, `nthings` links -- the runtime things and the mobiles) with the M1
    reset's constant-address clear, each skill's half flips in its non-zero cells (bit k of a cell is
    `cell + dbit + k`, the address the clear itself flips). `per_skill[k]` is (sshead, thnext, ...) for skill k.
    M8 F1.5 (docs/f1-runtime-ids.md): `list_bits` 12 -- the clear is m1.zerocell12 (the wide table) and a cell has
    12 bits to flip; 8 is the text every 8-bit map has. tests/fj/test_wide_ids_fj.py runs the 12-bit fragment."""
    assert list_bits in (8, 12), list_bits
    clear = "m1.zerobyte" if list_bits == 8 else "m1.zerocell12"
    common = [f"    rep({nss}, i) {clear} sshead + i*dw",
              f"    rep({nthings}, i) {clear} thnext + i*dw"]
    skills = []
    for head, nxt, *_rest in per_skill:
        out = []
        for label, arr in (("sshead", head), ("thnext", nxt)):
            for i, v in enumerate(arr):
                assert 0 <= v < 1 << list_bits, (label, i, v, list_bits)
                out += [f"    {label} + {i}*dw + dbit + {b};" for b in range(list_bits) if v >> b & 1]
        skills.append(out)
    return common, skills


def seg_shut_gate(st, dims):
    """M8 C4 -- THE DYNAMIC SEG'S GATE, the one rule `emit_wall_renderer._seg_dual_cell` and the survey take: a seg's
    shut pattern `st` (one bool per state; for two machines the first one's state major) over machines of `dims` states
    -> "never" (a marking seg), "every" (the solid path, `_seg_closed_moving`), `(machine index, shut mask)` when the
    pattern is a function of ONE machine's state (bit k: shut at its state k -- E1M1's doors: exactly state 0, mask 1;
    M8 C4: a lift shut while near its top, E1M3's 515, a prefix), or None: it needs both machines' states (refused)"""
    st = list(st)
    if not any(st):
        return "never"
    if all(st):
        return "every"
    if len(dims) == 1:
        return 0, sum(1 << k for k, x in enumerate(st) if x)
    na, nb = dims
    assert len(st) == na * nb
    for m, n in ((0, na), (1, nb)):
        per = [st[i * nb + j] for i in range(na) for j in range(nb)]
        key = (lambda i, j: i) if m == 0 else (lambda i, j: j)
        val = {}
        if all(val.setdefault(key(i, j), per[i * nb + j]) == per[i * nb + j] for i in range(na) for j in range(nb)):
            return m, sum(1 << k for k in range(n) if val[k])
    return None


def dual_gate_lines(dc, open_lbl: str, solid_lbl: str) -> list:
    """M8 C4: a dynamic seg's gate (`emit_wall_renderer._seg_dual_cell`'s value `dc`) -- on to `solid_lbl` while the
    line is shut, falling through (`open_lbl`) while it is open: `hex.if0` on a cell shut exactly at state 0 (E1M1 /
    E1M2's text), `hex.if_flags` on (cell, shut mask) otherwise"""
    if isinstance(dc, tuple):
        cell, mask = dc
        return [f"    hex.if_flags {cell}, {mask:#06x}, {open_lbl}, {solid_lbl}", f"  {open_lbl}:"]
    return [f"    hex.if0 1, {dc}, {solid_lbl}"]


def standalone_scratch_decls(plasma: bool = False) -> list:
    """STANDALONE_SCRATCH_DECLS for a map (M8 C6: with the plasma rifle, key 6's held flag `kb_w6` -- persisted through
    build._map_persist -- and `kb_now` one nibble wider); E1M1's list itself when off"""
    if not plasma:
        return STANDALONE_SCRATCH_DECLS
    out = [_keyboard.now_decl(True) if d == _keyboard.NOW_DECL else d for d in STANDALONE_SCRATCH_DECLS]
    return out + ["kb_w6: hex.vec 1, 0"]


def plasma_game_on(map_wad, mapname: str) -> bool:
    """M8 C6: the game tier of this map has the PLASMA RIFLE -- the map holds one (combat.plasma_on) and the tier's modes
    fire the player's missiles (the loot player, knockback and infighting: monstercode.p31_parts' `rockets`). ONE rule:
    the emitter's `_PLASMA` (with the menu) and build._map_persist's kb_w6"""
    from doomfj.combat import plasma_on
    from doomfj import world as W
    return bool(plasma_on(map_wad.things(mapname)) and _lootcode.loot_on(PLAYER_MODE)
                and W.knockback_on(PLAYER_MODE, MONSTER_MODE) and W.infighting_on(MONSTER_MODE))


def restart_lines(spawn, ndoors, rt_binds, rt_pos, nss, per_skill, nwalk=1, nlift=0, hud=(),
                  monsters=None, nmobile=0, skill_extra=None, nfs=1, list_bits=8, nfloor=0) -> tuple:
    """M7 P1.5 -- the RESTART BLOCK, as (the shared routine's lines, [each skill's inline lines]).

    Choosing a skill must put the world back at that skill's level start: every cell the program
    PERSISTS is set to its level-start value (build.STANDALONE_PERSIST's view, DOOR_PERSIST's doors,
    THING_PERSIST's lists, bindings and positions, and the lists' links and flags that persist by
    not being restored). The shared half, `restart_common` (fcall'd), writes what no skill changes --
    the player start, the doors shut and idle, each runtime thing's spawn leaf and position -- and
    ZEROES every list byte (`m1.zerobyte`, the M1 reset's own byte writer); each skill's half then
    flips in its non-zero list bytes (bit k of a byte cell is `cell + dbit + k`, the address
    `m1.zerobyte` itself flips) and sets its `thvis` flags. `per_skill[k]` is
    `things.skill_level_start(...)` for skill k. The block runs on the one frame a skill is picked,
    so its ops are that frame's, not every frame's.

    M7 P5: `nmobile` -- the mobiles' runtime things after the WAD's (monstercode.p31_parts' `nmob`): their links
    are zeroed with the others' (a level start links no pool thing; projcode's restart lines, passed in `hud`, zero
    their rows and empty the pools).

    M7 P7 (doomfj.restartcode): the routine also zeroes `lvtime` and `g_rs` (`g_skill` is kept: it is WHICH level
    start); `skill_extra[k]` -- more lines for skill k's block (the P6 cells whose level start depends on the skill).
    The blocks are placed and called through `restartcode.routine_lines` / `call_lines`: ONE sequence, run by NEW
    GAME and by the restart on use after death.

    M8 F1.5: `list_bits` -- the lists' id width (Config.LIST_ID_BITS): `list_restart_lines`' fragment."""
    _lcommon, _lskills = list_restart_lines(nss, len(rt_binds) + nmobile, per_skill, list_bits)
    common = ["restart_common:",
              f"    hex.set 8, viewx, {spawn.x & 0xFFFFFFFF}",
              f"    hex.set 8, viewy, {spawn.y & 0xFFFFFFFF}",
              f"    hex.set 8, viewangle, {spawn.angle & 0xFFFFFFFF}",
              *([f"    hex.zero {ndoors}, dstate", f"    hex.zero {ndoors}, ddir",
                 f"    hex.zero {ndoors}, dsub", f"    hex.zero {WAIT_NIBBLES * ndoors}, dwait",
                 # M7 P2a.1: no press pending, no card, no walk-over trigger fired
                 f"    hex.zero {ndoors}, dreq", "    hex.zero 1, pcard",
                 f"    hex.zero {max(nwalk, 1)}, wfired"]
                if ndoors else []),
              "    hex.zero 1, lvdone", "    hex.set 1, pusedn, 1",     # M7 P2a.2
              "    hex.zero 1, p_tnh",                                 # M7 P6+P7: no turn held at the level start
              # M7 P2b: every lift at its top, idle, nothing pending; the switch not fired
              *([f"    hex.zero {nlift}, lstate", f"    hex.zero {nlift}, ldir",
                 f"    hex.zero {nlift}, lsub", f"    hex.zero {WAIT_NIBBLES * nlift}, lwait",
                 # M8 F1.3: every floor group's state and timer (`nfs`: movers.fswitch_nibbles)
                 f"    hex.zero {nlift}, lreq", f"    hex.zero {nfs}, fswitch"] if nlift else
                # M8 C4 (#147, lesson L36): a map with floor groups and NO lift (E1M8) -- its groups back too
                [f"    hex.zero {nfs}, fswitch"] if nfloor else []),
              *[f"    hex.set 16, thss_rt + {t}*16*dw, {ss}" for t, ss in enumerate(rt_binds)],
              *[f"    hex.set 16, thpos_rt + {t}*16*dw, {pos}" for t, pos in enumerate(rt_pos)],
              *_lcommon,
              *[f"    {line}" for line in hud],                  # M7 P4.0: the bar's level-start values
              *_restartcode.restart_lines(),                   # M7 P7: lvtime, g_rs
              "    stl.fret rs_ret"]
    skills = []
    for (head, nxt, vis), lines in zip(per_skill, _lskills):
        out = list(lines)
        out += [f"    hex.set 2, thvis + {j}*2*dw, {v}" for j, v in enumerate(vis)]
        # M7 P3.1: the monsters' cells at this skill's level start (monstercode.p31_parts)
        out += list(monsters[len(skills)]) if monsters else []
        out += list(skill_extra[len(skills)]) if skill_extra else []     # M7 P7: the P6 cells by skill
        skills.append(out)
    return common, skills


def check_slot_bits(cfg, mapname: str, layout) -> int:
    """M8 C2 (docs/c2-slot-ids.md): a monster / barrel SLOT ID's width in nibbles -- derived from the map's counts
    (world.slot_nibbles: 3 past 254 slots, E1M6 / E1M7) -- after refusing a map whose Config.SLOT_ID_BITS (MAP_CONFIG)
    does not name it: a big map without its entry fails at emission, never in a gate"""
    from doomfj.world import slot_nibbles
    sn = slot_nibbles(layout)
    bits = map_cfg(cfg, mapname).SLOT_ID_BITS
    assert bits == 4 * sn, (
        "M8 C2: %s has %d monster + barrel slots -- slot ids %d bits (world.slot_nibbles); its Config.SLOT_ID_BITS is "
        "%d: set MAP_CONFIG[%r]['SLOT_ID_BITS'] (docs/c2-slot-ids.md)"
        % (mapname, layout.nmon + layout.nbarrel, 4 * sn, bits, mapname.upper()))
    return sn


def compose_restart(spawn, ndoors, rt_binds, rt_pos, nss, per_skill, *, nwalk, nlift, monsters, hud_restart,
                    wpn_restart, aim, hrt_restart, proj_restart, nmobile, p6_common=(), p6_skills=None,
                    p8a_common=(), p10_common=(), nfs=1, list_bits=8, nfloor=0, sn=2) -> tuple:
    """M7 P7 -- THE GAME TIER'S RESTART BLOCK, composed: `restart_lines` over the parts each rung owns (the bar's
    values, the weapon's, the aim window, the player's hurt cells, the pools; P6's cells, common and per skill).
    emit_wall_renderer calls exactly this, and tests/fj/test_restart_fj.py runs exactly this against the model's level
    start, so the two cannot be composed differently. `hud_restart` None: a tier without the game screen (then none of
    the screen's parts either). M8 C2: `sn` (world.slot_nibbles) -- aim_sid's per column."""
    from doomfj.world import AIM_COLUMNS          # issue #119 item 6: the window's width, ONE definition
    extra = (() if hud_restart is None else
             (list(hud_restart) + list(wpn_restart)
              + ([f"hex.zero {sn * AIM_COLUMNS}, aim_sid"] if aim else [])                # M7 P4.2a: no aim
              # M7 P5: the player's health, armor, damage count and death at the level start (never pal_cur: a
              # device shadow, restartcode.DEVICE_SHADOWS); the pools empty, their rows zero, rng_fx at its seed
              + list(hrt_restart) + list(proj_restart) + list(p6_common)
              + list(p8a_common)                        # M7 P8a: the final rung's cells (p8a_restart_parts)
              + list(p10_common)))                      # P10: the level's stats (statcode.restart_lines)
    return restart_lines(spawn, ndoors, rt_binds, rt_pos, nss, per_skill, nwalk=nwalk, nlift=nlift,
                         monsters=monsters, hud=extra, nmobile=nmobile, skill_extra=p6_skills, nfs=nfs,
                         list_bits=list_bits, nfloor=nfloor)


def p6_restart_parts(world, bar=None, loot_slots=None) -> tuple:
    """M7 P6 -- P6's level-start lines for `compose_restart(p6_common=, p6_skills=)`, ONE composition (the emitter and
    tests/fj/test_restart_fj.py both call it): package C's barrels and drops (`bar`: barrelcode.barrel_parts' dict;
    per skill when they differ: M8 F1.2), package B's loot cells (restartcode.level_start_lines over
    lootcode.PERSIST -- the same on every skill: the player's start), and each skill's RUNTIME pickups' `thvis` slots
    after the baked vanishable ones (`loot_slots`: lootcode.pickup_slots; lootcode.extra_vis per skill)."""
    # M8 F1.2 (the CR of #144): the barrels' level start may differ by skill (E1M2, E1M9: barrelcode.check_model_rules
    # no longer refuses it), so their lines are COMMON only when every skill's are the same (E1M1: its text unchanged)
    # and otherwise each skill's block carries its own -- SKILLS[0]'s in the common block restarted HARD's barrels and
    # world stream at EASY's
    per_bar = [list(r) for r in bar["restart"]] if bar else []
    assert not per_bar or len(per_bar) == len(SKILLS), (len(per_bar), len(SKILLS))
    same = all(r == per_bar[0] for r in per_bar)
    common = list(per_bar[0]) if per_bar and same else []
    skills = [list(per_bar[k]) if per_bar and not same else [] for k in range(len(SKILLS))]
    # M7 P8a A: the dying view's p_vd -- 0 on every skill -- while the World's player sinks (its mode is the game
    # tier's PLAYER_MODE: p31_parts builds it so), so this composition and the emitted p_vd cannot disagree
    from doomfj.world import player_sinks as _sinks
    if world is not None and _sinks(world.player):
        common += _restartcode.view_restart_lines()
    if loot_slots is not None:
        c, per = _restartcode.level_start_lines(world, SKILLS, _lootcode.PERSIST)
        common += c + _lootcode.card_restart_lines(world)      # M8 F4: no yellow / red card (E1M1: no line)
        for k, sk in enumerate(SKILLS):
            skills[k] += list(per[k]) + [f"    hex.set 2, thvis + {loot_slots['nvis'] + j}*2*dw, {v}"
                                         for j, v in enumerate(_lootcode.extra_vis(world, loot_slots, sk))]
    return common, skills


def p8a_restart_parts(world) -> list:
    """M7 P8a -- the final rung's level-start lines for `compose_restart(p8a_common=)`, ONE composition (the emitter and
    tests/fj/test_restart_fj.py call it), each package's behind its ONE rule at the game tier's modes: package K's
    knock cells (doomfj.knockcode.restart_lines: all 0). Empty in the "full" game tier"""
    from doomfj import world as _w
    out = []
    if world is not None and _w.knockback_on(PLAYER_MODE, MONSTER_MODE):
        out += _knockcode.restart_lines(world.layout.nmon, sn=_w.slot_nibbles(world.layout))   # M8 C2: kb_live
    return out


def p5_tic_lines(hrt, barrels: bool = False, bar_always: bool = False, lights: bool = False) -> list:
    """M7 P5 -- the frame's tic after the monsters' (`tic_after_eye`): the fireballs, then the blood (projcode's
    `pj_phase` / `fx_phase`, each skipping itself while `lvdone`: world.tic's order monsters -> projectiles ->
    barrels -> effects), then the bar's health and armor (`hrt` is hurtcode.hurt_parts' dict: its `bar`, hp_bar)
    from what the frame's damage left, inside the frozen-level guard -- a finished level changes neither.
    M7 P6 (`barrels`, doomfj.barrelcode): the barrels' phase between the two (it skips itself while `lvdone` too).
    M7 P7: `leveltime` +1 at the end of the non-frozen tic (World.tic; restartcode.lvtime_tic_lines), in the same
    guard.
    M8 F7 (issue #123 item 4, `bar_always`): the bar AFTER the guard, every frame -- on the frame the exit is pressed
    the player phase still runs after the press (nukage, the walk's pickups: World.tic's exit frame), so a health or
    armor change there must reach the bar; a frozen frame changes neither, so hp_bar writes the values it found. Taken
    on a map where such a change can happen (`exit_frame_bar_hazards`); elsewhere (E1M1) the text is blocked48's.
    M8 (`lights`, doomfj.lightcode): the sector light thinkers' phase after the effects (world.World._monster_world's
    order; it skips itself while `lvdone`) -- a map whose lights animate (E1M2); elsewhere no text."""
    bar = list(hrt["bar"])
    return (["stl.fcall pj_phase, pj_pret"] + (["stl.fcall bar_phase, bar_pret"] if barrels else [])
            + ["stl.fcall fx_phase, fx_pret"] + ([_lightcode.TIC_CALL] if lights else [])
            + ["hex.if1 1, lvdone, p5_bar_skip", *_restartcode.lvtime_tic_lines(),
               *([] if bar_always else bar), "p5_bar_skip:", *(bar if bar_always else [])])


# issue #123 item 4: the thing types whose pickup moves health or armor (combat._touch_specials / lootcode's P_Give*:
# ARM1, ARM2, BON1, BON2, STIM, MEDI, SOUL, PSTR -- berserk gives health 100)
HEALTH_ARMOR_TYPES = frozenset({2018, 2019, 2014, 2015, 2011, 2012, 2013, 2023})


def exit_frame_bar_hazards(map_wad, mapname: str, boxes) -> dict:
    """issue #123 item 4 (emit time): `hp_bar` sits inside the `lvdone` guard (p5_tic_lines), but on the frame the exit
    is pressed the player phase still runs AFTER the press -- nukage at the tic-start position, then the walk with its
    pickups -- so a health or armor change on that frame would leave the bar stale for good. Unreachable on a map
    where, for every exit box (`boxes`, doors.exit_boxes: where the press can happen):
      * no damaging sector (combat.SECTOR_HURT) has its bounding box meeting the exit box (nukage reads the tic-start
        position, which the press puts inside the box);
      * no health / armor pickup (HEALTH_ARMOR_TYPES, any skill) lies within the exit box grown by one frame's
        furthest reach: the walk's step (FORWARD_MOVE + STRAFE_MOVE), a knock move (MAXMOVE, M7 P8a), and the touch
        distance (the player's radius + the item's).
    M8 F7: HANDLED, no longer refused -- returns {"hazards": [why, ...] (empty: unreachable), "hurt": smallest axis gap
    to a hurt sector's box, "pickup": smallest axis gap to a health / armor item beyond the reach}; a map with a hazard
    (E1M2: a health bonus by its exit) runs the bar after the guard (`p5_tic_lines(bar_always=True)`), and a map with
    none keeps the guarded text (E1M1: no hurt sector near the exit; the nearest item, a stimpack, 49 units clear)."""
    from doomfj import gamedata as gd
    from doomfj.combat import ITEM_RADIUS, PLAYER_R, SECTOR_HURT
    from doomfj.reference_model import FORWARD_MOVE, STRAFE_MOVE
    lds, sds, secs, verts = (map_wad.linedefs(mapname), map_wad.sidedefs(mapname), map_wad.sectors(mapname),
                             map_wad.vertexes(mapname))
    hurt = {i for i, s in enumerate(secs) if s.special in SECTOR_HURT}
    sbox = {}
    for ld in lds:
        ss = {sds[ld.front].sector} | ({sds[ld.back].sector} if 0 <= ld.back < len(sds) else set())
        for si in ss & hurt:
            for v in (verts[ld.v1], verts[ld.v2]):
                x0, y0, x1, y1 = sbox.get(si, (v.x, v.y, v.x, v.y))
                sbox[si] = (min(x0, v.x), min(y0, v.y), max(x1, v.x), max(y1, v.y))
    reach = (FORWARD_MOVE >> 16) + (STRAFE_MOVE >> 16) + (gd.MAXMOVE >> 16) + PLAYER_R + ITEM_RADIUS
    margins = {"hazards": [], "hurt": None, "pickup": None}

    def gap(box, x0, y0, x1, y1):
        """the larger axis gap between two boxes (<= 0: they meet)"""
        return max(x0 - box[2], box[0] - x1, y0 - box[3], box[1] - y1)

    for box in boxes:
        for si, sb in sbox.items():
            g = gap(box, *sb)
            if g <= 0:
                margins["hazards"].append(
                    "the exit box %r meets damaging sector %d (%r): nukage could hurt the player on the exit frame and "
                    "hp_bar, inside the lvdone guard, would stay stale (issue #123 item 4)" % (box, si, sb))
            margins["hurt"] = g if margins["hurt"] is None else min(margins["hurt"], g)
        for t in map_wad.things(mapname):
            if t.type in HEALTH_ARMOR_TYPES:
                g = gap(box, t.x, t.y, t.x, t.y) - reach
                if g <= 0:
                    margins["hazards"].append(
                        "a health / armor pickup (type %d at %d, %d) is within one frame's reach (%d) of the exit box "
                        "%r: hp_bar, inside the lvdone guard, would stay stale on the exit frame (issue #123 item 4)"
                        % (t.type, t.x, t.y, reach, box))
                margins["pickup"] = g if margins["pickup"] is None else min(margins["pickup"], g)
    return margins


def assert_exit_frame_bar(map_wad, mapname: str, boxes) -> dict:
    """`exit_frame_bar_hazards`, refusing a map that has one: the guarded bar is exact there (the emitter no longer
    asks this -- M8 F7 runs the bar after the guard on such a map -- the tests use it to prove E1M1 keeps its text)"""
    margins = exit_frame_bar_hazards(map_wad, mapname, boxes)
    assert not margins["hazards"], margins["hazards"][0]
    return {"hurt": margins["hurt"], "pickup": margins["pickup"]}


# M7 P6+P7 package E (the owner, 2026-10-05: "maybe run 2 ticks each time?"): the frame's MONSTER WORLD runs
# world.MONSTER_TICS_PER_FRAME tics -- the monster tic and the pools, looped (never a second copy of the per-slot code).
# `wt_rep` is the loop's one-nibble counter: set every frame, it ends every frame at 0, its declared value, so the
# M1 reset has nothing of it to restore.
WT_DECLS = ["wt_rep: hex.vec 1"]
_WT_BAR = "hex.if1 1, lvdone, p5_bar_skip"


def world_tic_lines(tic, pools, tics: int) -> list:
    """M7 P6+P7 package E -- the frame's world tic after the eye (`tic`: monstercode's `tic_after_eye`; `pools`:
    p5_tic_lines' text) with the MONSTERS' WORLD run `tics` times (world.World._monster_world's loop):

        [P_ChangeSector]  wt_rep = tics
      wt_loop:
        [the monster tic: mt_tic .. mt_skip]  [the pools' fcalls: pj_phase, (bar_phase), fx_phase]
        wt_rep -= 1; if wt_rep != 0: goto wt_loop
        [thseen = 0]  [the bar]

    P_ChangeSector stays outside (the model runs it in the door/mover phases, once a frame); the seen marks are
    zeroed once, after both tics read them (both tics read the LAST picture's marks, as the model's do); the bar is
    written once, from what both tics left. Each phase keeps its own `lvdone` guard. The boundaries are the
    documented shapes of the two inputs, asserted: `tic` = [... "mt_tic:" ... "  mt_skip:", "hex.zero thseen"],
    `pools` = [the fcalls..., _WT_BAR, the bar ...]. tics == 1 returns `tic + pools` unchanged (blocked48's text)."""
    tic, pools = list(tic), list(pools)
    assert 1 <= tics <= 15, ("wt_rep is one nibble", tics)
    if tics == 1:
        return tic + pools
    i = tic.index("mt_tic:")
    assert tic[-2] == "  mt_skip:" and tic[-1].startswith("    hex.zero ") and tic[-1].endswith(", thseen"), tic[-2:]
    j = pools.index(_WT_BAR) if pools else 0
    assert all(ln.startswith("stl.fcall ") for ln in pools[:j]), pools[:j]
    return (tic[:i] + ["    hex.set 1, wt_rep, %d" % tics, "wt_loop:"] + tic[i:-1] + pools[:j]
            + ["    hex.dec 1, wt_rep", "    hex.if0 1, wt_rep, wt_done", "    ;wt_loop", "wt_done:"]
            + tic[-1:] + pools[j:])


# M7 P5: the labels the P5 text READS that other parts of the program must define (projcode.proj_parts' docstring:
# the decide leaves' octant and context, the point location, the leaf lists, the collision state; hurtcode's bar and
# rng_pl; damagecode's dm_leaf calling fx_spawn) -- `_p5_assert_labels` checks each is defined in the emitted parts
P5_SHARED_LABELS = ("mm_x", "mm_y", "viewx", "viewy", "lvdone", "cpx", "cpy", "cprad", "cp_ok", "ptx", "pty", "ptss",
                    "ptloc_walk", "ptloc_ret", "sshead", "thnext", "ll_enc", "thpos_rt", "thss_rt", "mt_dx", "mt_dy",
                    "mt_ax", "mt_ay", "mm_octant", "mm_ocret", "mm_fa", "rng_pl", "hud_v", "wp_st", "wp_sy",
                    "wp_tics", "wp_frm", "wp_bottom_c", "dm_leaf", "md_attack", "sp_sa", "sp_sid", "sp_ti",
                    "thsel_ret",
                    # P5's own: what its callers jump to
                    "dp_go", "dp_ret", "dp_dmg", "pj_spawn", "pj_sret", "pj_phase", "fx_spawn", "fx_sret", "fx_phase",
                    "p_hp", "p_dead", "pal_cur", "rng_fx", "ts_mob", "thsel_mob")
# ... and the namespaces (generated tables) it calls into
P5_SHARED_NS = ("finesine", "ammobcd", "mobview", "mbul", "trclaw", "sgbite", "dpsav", "palidx", "fxrnd", "pjst")


def _p5_assert_labels(texts) -> None:
    """M7 P5: refuse an emission that lacks a label the P5 text reads -- ONE pass over the parts (a missing one is an
    assembler error ~10 minutes later, or worse a label of the same name meaning something else is not caught here:
    the names are P5_SHARED_LABELS' documented owners)"""
    import re
    want = set(P5_SHARED_LABELS)
    # a pattern string, not re.compile: tests/fj/test_slot_layouts_fj's scope rule refuses the word `compile` in an
    # emitter module (REFLECTION); re caches the compiled pattern either way
    pat = r"(?m)^[ \t]*(%s):" % "|".join(sorted(map(re.escape, want), key=len, reverse=True))
    seen = set()
    for _name, text in texts:
        seen.update(re.findall(pat, text))
        if seen == want:
            break
    missing = sorted(want - seen)
    ns_missing = [n for n in P5_SHARED_NS if not any(("ns %s {" % n) in text for _nm, text in texts)]
    assert not missing and not ns_missing, (
        "M7 P5: the emitted program does not define %s (labels) / %s (namespaces) that the monsters' attacks read"
        % (missing, ns_missing))


def _p5_model_asserts(p31, proj, hrt) -> None:
    """M7 P5 -- the emitter's constants tied to the model's (assert, don't trust): the pool sizes, the mobile row count
    and its rule, the pool states' indices, the mobiles' lumps and rows, MISSILE_Z, the damage bounds"""
    from types import SimpleNamespace
    from doomfj import gamedata as gd
    from doomfj import hurtcode, projcode
    from doomfj.combat import FIREBALL_INFO
    from doomfj.monsters import mobile_lump, mobile_rows
    from doomfj.reference_model import MISSILE_Z
    from doomfj.world import FIREBALL_POOL, FX_POOL
    assert (FIREBALL_POOL, FX_POOL) == (8, 2) == projcode._pool_sizes(), (FIREBALL_POOL, FX_POOL)
    assert p31["nmob"] == FIREBALL_POOL + FX_POOL == mobile_rows(
        SimpleNamespace(monsters=MONSTER_MODE, player=PLAYER_MODE)), p31["nmob"]
    # the pool states (docs/gp-p5-interface.md): S_BLOOD1..3 = 39..41, S_TBALL1/2 = 46/47, S_TBALLX1..3 = 48..50
    names = {"S_BLOOD1": 39, "S_BLOOD2": 40, "S_BLOOD3": 41, "S_TBALL1": 46, "S_TBALL2": 47, "S_TBALLX1": 48,
             "S_TBALLX2": 49, "S_TBALLX3": 50}
    missile = proj.get("missile")                 # M8 C8: the map's one monster missile (projcode.missile_of_world)
    if missile:                                   # E1M8: the Baron's -- its states at their borrowed thing indices
        assert missile == "MT_BRUISERSHOT", missile
        for s in ("S_TBALL1", "S_TBALL2", "S_TBALLX1", "S_TBALLX2", "S_TBALLX3"):
            del names[s]
        names.update({s: gd.EXT_ALIAS_CODES[gd.EXT_STATE_NAMES.index(s)]
                      for s in ("S_BRBALL1", "S_BRBALL2", "S_BRBALLX1", "S_BRBALLX2", "S_BRBALLX3")})
    puffs = bool(p31.get("barrel"))              # M7 P6: the puffs share the blood's pool (projcode `puffs`)
    if puffs:
        names.update({"S_PUFF1": 42, "S_PUFF2": 43, "S_PUFF3": 44, "S_PUFF4": 45})
    rockets = bool(p31.get("rockets"))           # P9: the player's rocket shares the fireballs' pool
    if rockets:
        names.update({"S_ROCKET": 222, "S_EXPLODE1": 223, "S_EXPLODE2": 224, "S_EXPLODE3": 225})
    fog = bool(p31.get("tele"))                  # M8: the teleport fog shares the effects pool
    if fog:
        names.update({s: 234 + i for i, s in enumerate(
            ("S_TFOG", "S_TFOG01", "S_TFOG02") + tuple("S_TFOG%d" % k for k in range(2, 11)))})
    plasma = bool(p31.get("plasma"))             # M8 C6: the player's plasma ball shares the fireballs' pool
    if plasma:                                   # the raise states' GHOST indices (gamedata.STATE_GHOSTS)
        names.update({"S_PLASBALL": 0x8E, "S_PLASBALL2": 0xAB, "S_PLASEXP": 0xAC, "S_PLASEXP2": 0xAD,
                      "S_PLASEXP3": 0xAE, "S_PLASEXP4": 0xAF, "S_PLASEXP5": 0xC5})
    assert {s: gd.THING_STATE_INDEX[s] for s in names} == names, "the pool states' GAMEDATA indices moved"
    assert sorted(gd.THING_STATE_INDEX[s] for s in projcode.pool_states(puffs, rockets, fog, missile, plasma)) == sorted(
        names.values())
    assert (FIREBALL_INFO.spawnstate, FIREBALL_INFO.deathstate) == ("S_TBALL1", "S_TBALLX1")
    mv = p31["mob_view"]
    assert sorted(mv) == sorted(names.values()), sorted(mv)
    rows, nt = p31["view_rows"], len(p31["rt_slot"])
    by_lump = {}
    for s in projcode.pool_states(puffs, rockets, fog, missile, plasma):
        row = mv[gd.THING_STATE_INDEX[s]]
        assert p31["mob_first"] <= row < nt + len(rows), (s, row)
        by_lump.setdefault(mobile_lump(s), set()).add(row)
        r = rows[row - nt]
        # the base bound twice, not mirrored; the class: an ACTOR (sp_mon 1) under the game picture's actors rule
        # (M7 P6+P7 E, reference_model.GAME_RENDER_KW `exempt_actors`), else scenery
        from doomfj.reference_model import GAME_RENDER_KW as _GRK5
        assert r[8] == int(bool(_GRK5.get("exempt_actors"))) and r[4] == r[5] and r[9] < 0x80, (s, r)
    assert all(len(v) == 1 for v in by_lump.values()) and len({min(v) for v in by_lump.values()}) == len(by_lump)
    assert MISSILE_Z == 32, MISSILE_Z
    assert proj["nt"] == nt
    # the damage dp_go takes: every source fits DP_MAX (the fireball's impact: fxrnd's nibbles 0-1)
    assert max(v & 0xFF for v in projcode.fxrnd_values(missile)) <= hurtcode.DP_MAX
    assert hrt["persist"] == hurtcode.PERSIST and proj["persist"] == projcode.PERSIST


def _skill_dispatch(prefix: str) -> list:
    """M7 P1.5 -- jump to `{prefix}k` for the highlighted skill k (`menu_sel`): the ONE dispatch the
    skill screens (`mf_s`) and NEW GAME's restart blocks (`mn_r`) share. It is three-way by its
    shape -- an `if0`, then one `if_flags` on bit 1 -- so it refuses any other number of SKILLS
    rather than send a fourth skill to the third's block (tests/host/test_menu.py holds the tie)."""
    assert len(SKILLS) == 3, "the skill dispatch is written for three skills, not %r" % (SKILLS,)
    return _restartcode.skill_dispatch(prefix, "menu_sel", len(SKILLS))   # M7 P7: one dispatch shape


def _menu_lines(cfg, asset_wad, entries, selected: int, restart=None, hud=(), stats=None, automap=None,
                cold=None, plasma: bool = False) -> list:
    """M3 — the MENU frames, and the branch that chooses them.

    A menu screen is a picture that never changes, and the device already takes pictures as draw_collines
    column run-lists, so this is a constant byte stream: no renderer, no map, no tables, no
    dispatch. MEASURED at ~1,172 bytes -> ~2,344 ops against a world frame's ~28,000,000.

    ⚠ THE STREAM'S END_CMD IS OMITTED ON PURPOSE. Both producers fall into the SAME tail, whose
    last line is `screenwire.FJ_END_FRAME` (END_CMD, then present) -- which `selfreset.emit_reset_part`
    asserts on when it patches the frame into a loop. Ending the command here as well would leave
    the tail's END_CMD as a stray opcode; jumping past the tail would break that assert. So the
    menu ends where the world ends.

    M7 P1.5 -- THE STATE MACHINE (docs/gp-skill-menu.md). The polls only record events
    (`ev_enter`, `ev_esc`, `ev_up`, `ev_dn`; M7 P3.4: `ev_help`; P10: `ev_any`); here, first match wins, in the
    order esc, enter, (help,) up, down:
      * in the world: esc or enter opens the MAIN menu (M3's toggle, kept);
      * on the main menu: esc resumes the world, enter opens the SKILL screen;
      * on the skill screen: esc goes back, up / down move the highlight (clamped), and enter runs
        the highlighted skill's RESTART BLOCK and enters the world -- on this very frame, so the
        world frame drawn is the level start (the model's `new_game`: the restart, then the tic).
    Every screen is a baked frame: the main menu, and the skill screen once per highlighted skill.
    M7 P3.4 (docs/gp-help.md): the main menu once more with its HELP item highlighted, and the help
    screen -- `menu_screen_pixels` is the oracle's side of this branch.
    `restart` is `restart_lines(...)`; the game tier always passes it.

    P10 (the owner's play-test, 2026-10-12): `g_live` -- a game is in progress (menu.menu_step's `live`). The main menu
    is baked twice, without it (the boot menu) and with RESUME over NEW GAME, and each highlight once per variant;
    RESUME highlighted is one more frame. LEVEL COMPLETE shows the level's stats: `stats` is the World (the game
    tier's; doomfj.statcode computes the digit slots and draws them over its baked frame). Without one (a test
    harness's menu) the frame is baked with its slots empty.

    M8 (doomfj.automap): `automap` -- the map's `automap.Pages`, or None (E1M1: every line as before). The main menu
    gains MAP under HELP (`menu_entries_for`), the help lists M, and two more producers come before the `menu_scr`
    branch, behind one `if0` on `amap` that only a menu frame pays: the main menu on MAP (each `g_live` variant) and
    the map page -- its band's baked frame and the dot (`automap.fj_lines`). Those producers are ~90k ops of baked
    frames, so they are COLD: `automap_cold_lines`, reached by a jump. `cold` -- a list the caller places where
    nothing falls in and no hot code follows (the emitter: the end of the last part, so not one op of the renderer
    moves); None places them here, after the fcall'd routines.
    """
    from doomfj.menu import fj as menu_fj, help_fj, level_done_fj, palette_colours
    colours = palette_colours(bytes(b for rgb in asset_wad.playpal(0) for b in rgb))
    assert restart is not None, "the menu opens NEW GAME's skill screen: it needs the restart block"
    assert MENU_HELP_ITEM in entries, "the main menu needs its %r item (M7 P3.4)" % MENU_HELP_ITEM
    assert MENU_EXIT_ITEM in entries, "the main menu needs its %r item (P9)" % MENU_EXIT_ITEM
    entries = menu_entries_for(entries, automap is not None)       # M8: MAP under HELP on a map with the page
    live_entries, live_selected = main_menu_entries(entries, selected, 1)

    def main(label, lines, row):
        return [menu_fj(cfg.W, cfg.H, lines, row, colours, label=label, end_marker=False), ";frame_end"]

    def by_live(p, label, item):
        """the main menu with `item` highlighted: the boot menu's, or (g_live) the one with RESUME"""
        return ([f"hex.if1 1, g_live, {p}_l"] + main(label, entries, entries.index(item) if item else selected)
                + [f"{p}_l:"] + main(label + "_l", live_entries,
                                     live_entries.index(item) if item else live_selected))

    _am_cold = automap_cold_lines(automap, by_live) if automap is not None else []
    if automap is not None and cold is not None:
        cold.extend(_am_cold)                                   # M8: the caller places them
    if stats is not None:
        level_done = _statcode.digit_lines(stats, SKILLS) + _statcode.frame_lines(cfg.W, cfg.H, colours, stats)
    else:
        level_done = [level_done_fj(cfg.W, cfg.H, colours, 0, label="menu_level_done", end_marker=False)]
    return [
        # after the poll (so this frame sees its events) and BEFORE the sim, so a menu frame does
        # not move the player -- which is what makes leaving the menu resume where you were.
        *menu_state_lines(restart, automap is not None),       # M8: the map page's states too
        # -- the frame: the world, or one of the baked screens
        "hex.if0 1, mode, do_world",
        *hud,                              # M7 P4.0: a menu frame covers the bar -- redraw it on the next world frame
        # M8: the map page and the main menu on MAP -- `amap` 0 goes on to the `menu_scr` branch
        *(["hex.if0 1, amap, mf_nam", ";mf_am", "mf_nam:"] if automap is not None else []),
        "hex.if0 1, menu_scr, mf_main",
        # M7 P3.4: the help (either id) and the main menu with HELP highlighted (P9: EXIT; P10: RESUME)
        f"hex.if_flags menu_scr, {_P34_SCREENS}, mf_np34, mf_p34",
        "mf_np34:",
        f"hex.if_flags menu_scr, {_LEVEL_DONE_MASK}, mf_nlv, mf_lv",     # M7 P2a.2; P10: and its hold
        "mf_nlv:",
        *_skill_dispatch("mf_s"),
        "mf_main:",
        *by_live("mf_main", "menu_frame", None),
        "mf_p34:",
        f"hex.if_flags menu_scr, 1<<{MAIN_RESUME_SCR}, mf_p34r, mf_mainr",     # P10: the main menu on RESUME
        "mf_p34r:",
        f"hex.if_flags menu_scr, 1<<{MAIN_EXIT_SCR}, mf_p34h, mf_mainx",       # P9: the main menu on EXIT
        "mf_p34h:",
        f"hex.if_flags menu_scr, 1<<{MAIN_HELP_SCR}, mf_help, mf_mainh",
        "mf_mainh:",
        *by_live("mf_mainh", "menu_frame_help", MENU_HELP_ITEM),
        "mf_help:",
        help_fj(cfg.W, cfg.H, colours, label="menu_help", end_marker=False,
                **({"automap": True} if automap is not None else {}),       # M8: the help lists M
                **({"plasma": True} if plasma else {})),                    # M8 C6: and key 6
        ";frame_end",
        "mf_mainx:",                       # P9
        *by_live("mf_mainx", "menu_frame_exit", MENU_EXIT_ITEM),
        "mf_mainr:",                       # P10: only while g_live -- RESUME exists only then
        *main("menu_frame_resume", live_entries, live_entries.index(MENU_RESUME_ITEM)),
        *[line for k in range(len(SKILLS)) for line in (
            f"mf_s{k}:",
            menu_fj(cfg.W, cfg.H, SKILL_MENU, SKILL_MENU_FIRST + k, colours,
                    label=f"menu_skill{k}", end_marker=False),
            ";frame_end")],
        "mf_lv:",
        *level_done,                       # P10: the stats (doomfj.statcode)
        ";frame_end",
        # fcall'd only: every screen above ends in a jump. M7 P7: restart_common and each skill's rs_skill<k>
        *_restartcode.routine_lines(restart),
        *(_statcode.routine_lines() if stats is not None else []),     # P10: lvd_dec, and the unreachable lvd_div0
        *(_am_cold if (automap is not None and cold is None) else []),   # M8: the page's producers, here
        "do_world:",
    ]


def menu_entries_for(entries, automap: bool) -> list:
    """M8: the main menu's lines on a map with the map page -- MENU_MAP_ITEM right under MENU_HELP_ITEM -- or
    `entries` unchanged"""
    entries = list(entries)
    if not automap:
        return entries
    k = entries.index(MENU_HELP_ITEM) + 1
    return entries[:k] + [MENU_MAP_ITEM] + entries[k:]


def automap_cold_lines(pages, by_live) -> list:
    """M8 -- the map page's producers, jumped to (`;mf_am`) from `_menu_lines`' branch when `amap` is not 0: 3
    (menu.AMAP_CODES[MAIN_MAP_SCR]) is the main menu on MAP, either `g_live` variant (`by_live`); 1 and 2 are the map
    page (`automap.fj_lines`), whichever way it was opened. Every path ends in a jump to the frame's tail, so nothing
    falls out -- placed where nothing falls in"""
    return ["mf_am:",
            f"hex.if_flags amap, 1<<{AMAP_CODES[MAIN_MAP_SCR]}, mf_amap, mf_mainm",
            "mf_mainm:",
            *by_live("mf_mainm", "menu_frame_map", MENU_MAP_ITEM),
            "mf_amap:",
            *_automap.fj_lines(pages),
            ";frame_end"]


def main_menu_entries(entries, selected: int, live: int) -> tuple:
    """P10 -- the main menu's lines and its NEW GAME row (`selected`, the row `menu_scr` 0 highlights): `entries` as
    they are without a game in progress, and with one (`g_live`) RESUME right above NEW GAME"""
    entries = list(entries)
    if not live:
        return entries, selected
    return entries[:selected] + [MENU_RESUME_ITEM] + entries[selected:], selected + 1


def menu_state_lines(restart, automap: bool = False) -> list:
    """M7 P1.5 -- the menu's STATE MACHINE (see `_menu_lines`), alone: the events in, `mode`,
    `menu_scr`, `menu_sel` and -- on a skill's NEW GAME -- the restart block out. No frame: the
    caller draws. `restart` is `restart_lines(...)`; its shared routine (`restart_common`, fcall'd
    with `rs_ret`) must be placed by the caller where nothing falls into it.
    tests/fj/test_skill_menu.py runs exactly these lines.

    M7 P3.4 (docs/gp-help.md; `doomfj.menu.menu_step` is the rules' other mirror): the help screen
    and the main menu's second item. In the WORLD the only addition is one `if0` on `ev_help`,
    reached when neither esc nor enter is down -- the one state branch a world frame pays.

    M7 P7: NEW GAME sets `g_skill` from `menu_sel` and runs `restartcode.call_lines` -- the routines
    (`restartcode.routine_lines(restart)`) must be placed by the caller too, where nothing falls into them.

    P10 (menu.menu_step's `live`): `g_live` -- NEW GAME sets it, LEVEL COMPLETE's ANY key (`ev_any`) clears it on its
    way to the main menu. Esc on a main-menu item resumes the world only while it is set (else the next event in the
    order is read); the world opens the menu on RESUME while it is set; up from NEW GAME reaches RESUME only then.

    M8 (doomfj.automap; menu.menu_step's `automap`): the map page, on a map that has it. `amap` (menu.AMAP_CODES) is
    read FIRST on a menu frame -- one `if0` -- and is 0 but on the page and the main menu on MAP. In the world the
    only addition is one more `if0`, on `ev_map`, reached when neither esc, enter nor h is down. Every main-menu item
    reads m after h (it opens the page from the menu); HELP's down and EXIT's up reach MAP; without `automap` every
    line is as before."""
    _common, skills = restart
    A = automap

    def m_check(lbl):
        """M8: on a main-menu item, m (after h) opens the map page from the menu"""
        return ([f"hex.if0 1, ev_map, {lbl}", ";mn_tomap", f"{lbl}:"] if A else [])

    def to_main_map():
        """M8: the main menu on MAP: `menu_scr` 0, `amap` 3"""
        return ["hex.zero 1, menu_scr", f"hex.set 1, amap, {AMAP_CODES[MAIN_MAP_SCR]}"]
    assert len(skills) == len(SKILLS), "one restart block per skill: %d for %d" % (len(skills),
                                                                                  len(SKILLS))
    return [
        "hex.if0 1, mode, mn_world",
        *(automap_state_lines() if A else []),          # M8: the map page and the main menu on MAP
        "hex.if0 1, menu_scr, mn_main",
        # M7 P3.4: the help (HELP_MENU_SCR / HELP_GAME_SCR) and the main menu on HELP (P9: EXIT; P10: RESUME)
        f"hex.if_flags menu_scr, {_P34_SCREENS}, mn_np34, mn_p34",
        "mn_np34:",
        # -- P10: LEVEL COMPLETE's hold (menu_scr LEVEL_DONE_ENTER .. LEVEL_DONE_HOLD_LAST): one down a frame, then the
        # screen proper -- no key read
        f"hex.if_flags menu_scr, {_HOLD_SCREENS}, mn_nhd, mn_hd",
        "mn_hd:",
        f"hex.if_flags menu_scr, 1<<{LEVEL_DONE_HOLD_LAST}, mn_hd1, mn_hd2",
        "mn_hd1:", "hex.dec 1, menu_scr", ";mn_done",
        "mn_hd2:", f"hex.set 1, menu_scr, {LEVEL_DONE_SCR}", ";mn_done",
        "mn_nhd:",
        # -- M7 P2a.2: the level-complete screen -- P10: ANY key, the main menu as at boot (no game in progress)
        f"hex.if_flags menu_scr, 1<<{LEVEL_DONE_SCR}, mn_nlv, mn_lv",
        "mn_lv:",
        "hex.if0 1, ev_any, mn_done", "hex.zero 1, menu_scr", "hex.zero 1, g_live", ";mn_done",
        "mn_nlv:",
        # -- the skill screen
        "hex.if0 1, ev_esc, mn_s1", ";mn_back", "mn_s1:",
        "hex.if0 1, ev_enter, mn_s2", ";mn_start", "mn_s2:",
        "hex.if0 1, ev_up, mn_s3", ";mn_up", "mn_s3:",
        "hex.if0 1, ev_dn, mn_done", ";mn_dn",
        "mn_back:", "hex.zero 1, menu_scr", ";mn_done",
        "mn_up:", "hex.if0 1, menu_sel, mn_done", "hex.dec 1, menu_sel", ";mn_done",
        # (clamped at the LAST skill: `menu_sel` is a nibble, so bit k of the mask is sel == k)
        "mn_dn:", f"hex.if_flags menu_sel, 1<<{len(SKILLS) - 1}, mn_dn_inc, mn_done",
        "mn_dn_inc:", "hex.inc 1, menu_sel", ";mn_done",
        "mn_start:",                       # NEW GAME at the highlighted skill
        # M7 P7: g_skill = menu_sel, then THE restart sequence (restartcode.call_lines) -- the one the restart on
        # use after death runs (restartcode.tic_lines), into the same fcall'd per-skill routines
        *_restartcode.new_game_lines(len(SKILLS)),
        "mn_started:", "hex.zero 1, mode", "hex.zero 1, menu_scr",
        "hex.set 1, g_live, 1", ";mn_done",                         # P10: a game is in progress
        # -- M7 P3.4: the help screen and the main menu with HELP / EXIT (P9) / RESUME (P10) highlighted
        "mn_p34:",
        f"hex.if_flags menu_scr, 1<<{MAIN_RESUME_SCR}, mn_p34r, mn_mainr",     # P10: the main menu on RESUME
        "mn_p34r:",
        f"hex.if_flags menu_scr, 1<<{MAIN_EXIT_SCR}, mn_p34h, mn_mainx",       # P9: the main menu on EXIT
        "mn_p34h:",
        f"hex.if_flags menu_scr, 1<<{MAIN_HELP_SCR}, mn_help, mn_mainh",
        # the help: esc or h close it -- to the main menu (HELP highlighted) when it was opened
        # there, to the world when it was opened from the world
        "mn_help:",
        "hex.if0 1, ev_esc, mn_h1", ";mn_hclose", "mn_h1:",
        "hex.if0 1, ev_help, mn_done",
        "mn_hclose:", f"hex.if_flags menu_scr, 1<<{HELP_GAME_SCR}, mn_hmenu, mn_hgame",
        "mn_hgame:", "hex.zero 1, mode", "hex.zero 1, menu_scr", ";mn_done",
        "mn_hmenu:", f"hex.set 1, menu_scr, {MAIN_HELP_SCR}", ";mn_done",
        # the main menu on HELP: esc resumes a game in progress (P10), enter or h open the help, up goes to NEW
        # GAME, down (P9) to EXIT
        "mn_mainh:",
        "hex.if0 1, ev_esc, mn_q1", "hex.if0 1, g_live, mn_q1", ";mn_cont",
        "mn_q1:",
        "hex.if0 1, ev_enter, mn_q2", ";mn_tohelp", "mn_q2:",
        "hex.if0 1, ev_help, mn_q3", ";mn_tohelp", "mn_q3:",
        *m_check("mn_qm"),
        "hex.if0 1, ev_up, mn_q4", "hex.zero 1, menu_scr", ";mn_done", "mn_q4:",
        *(["hex.if0 1, ev_dn, mn_done", *to_main_map(), ";mn_done"] if A else      # M8: down to MAP
          ["hex.if0 1, ev_dn, mn_done", f"hex.set 1, menu_scr, {MAIN_EXIT_SCR}", ";mn_done"]),
        "mn_tohelp:", f"hex.set 1, menu_scr, {HELP_MENU_SCR}", ";mn_done",
        "mn_cont:", "hex.zero 1, mode", "hex.zero 1, menu_scr", ";mn_done",      # P10: back to the world
        # P9 -- the main menu on EXIT: esc resumes a game in progress (P10), ENTER HALTS THE PROGRAM, h opens the help,
        # up goes to HELP (down is clamped: EXIT is the last item). The halt is a jump-to-self under its own label --
        # neither the bare frame-tail `stl.loop` nor `bad: stl.loop`, the two lines selfreset.emit_reset_part counts
        # -- so the interpreter ends "Looping" (the window closes), on this frame, before anything of it is presented.
        "mn_mainx:",
        "hex.if0 1, ev_esc, mn_x1", "hex.if0 1, g_live, mn_x1", ";mn_cont",
        "mn_x1:",
        "hex.if0 1, ev_enter, mn_x2", ";mn_exit", "mn_x2:",
        "hex.if0 1, ev_help, mn_x3", ";mn_tohelp", "mn_x3:",
        *m_check("mn_xm"),
        *(["hex.if0 1, ev_up, mn_done", *to_main_map(), ";mn_done"] if A else      # M8: up to MAP
          ["hex.if0 1, ev_up, mn_done", f"hex.set 1, menu_scr, {MAIN_HELP_SCR}", ";mn_done"]),
        "mn_exit: stl.loop",
        # P10 -- the main menu on RESUME (only while g_live): esc or enter resume, h opens the help, down goes to NEW
        # GAME (up is clamped: RESUME is the first item)
        "mn_mainr:",
        "hex.if0 1, ev_esc, mn_c1", ";mn_cont", "mn_c1:",
        "hex.if0 1, ev_enter, mn_c2", ";mn_cont", "mn_c2:",
        "hex.if0 1, ev_help, mn_c3", ";mn_tohelp", "mn_c3:",
        *m_check("mn_cm"),
        "hex.if0 1, ev_dn, mn_done", "hex.zero 1, menu_scr", ";mn_done",
        # -- the main menu (NEW GAME highlighted)
        "mn_main:",
        "hex.if0 1, ev_esc, mn_m1", "hex.if0 1, g_live, mn_m1", ";mn_cont", "mn_m1:",
        "hex.if0 1, ev_enter, mn_m2", "hex.set 1, menu_scr, 1", ";mn_done", "mn_m2:",
        # M7 P3.4: h opens the help; P10: up highlights RESUME while a game is in progress; down highlights HELP
        "hex.if0 1, ev_help, mn_m3", ";mn_tohelp", "mn_m3:",
        *m_check("mn_mm"),
        "hex.if0 1, ev_up, mn_m4", "hex.if0 1, g_live, mn_m4",
        f"hex.set 1, menu_scr, {MAIN_RESUME_SCR}", ";mn_done", "mn_m4:",
        "hex.if0 1, ev_dn, mn_done", f"hex.set 1, menu_scr, {MAIN_HELP_SCR}", ";mn_done",
        # -- the world
        "mn_world:",
        "hex.if0 1, ev_esc, mn_w1", ";mn_open", "mn_w1:",
        "hex.if0 1, ev_enter, mn_w2",
        "mn_open:", "hex.set 1, mode, 1", "hex.zero 1, menu_scr",
        "hex.if0 1, g_live, mn_done", f"hex.set 1, menu_scr, {MAIN_RESUME_SCR}", ";mn_done",   # P10: on RESUME
        # M7 P3.4: h opens the help, which closes back to the world
        "mn_w2:", "hex.if0 1, ev_help, mn_w3" if A else "hex.if0 1, ev_help, mn_done",
        "hex.set 1, mode, 1", f"hex.set 1, menu_scr, {HELP_GAME_SCR}",
        # M8: m opens the map page, which closes back to the world
        *([";mn_done", "mn_w3:", "hex.if0 1, ev_map, mn_done",
           "hex.set 1, mode, 1", f"hex.set 1, amap, {AMAP_CODES[MAP_GAME_SCR]}"] if A else []),
        "mn_done:",
    ]


def automap_state_lines() -> list:
    """M8 -- the map page's states, read first on a menu frame (`menu_state_lines`; menu.menu_step's rules): `amap`
    0 goes on to the `menu_scr` machine. On the page (1 from the world, 2 from the menu) esc or m close it -- to the
    world, or to the main menu on MAP (3). On the main menu on MAP: esc resumes a game in progress, enter or m open the
    page, h the help, up HELP, down EXIT -- leaving MAP zeroes `amap`. `mn_tomap` (here; every main-menu item's m
    jumps to it) opens the page from the menu"""
    g, mm, m3 = AMAP_CODES[MAP_GAME_SCR], AMAP_CODES[MAP_MENU_SCR], AMAP_CODES[MAIN_MAP_SCR]
    return [
        "hex.if0 1, amap, mn_nam",
        f"hex.if_flags amap, 1<<{m3}, mn_apg, mn_mainm",
        # the page: esc or m close it, back to where it was opened from
        "mn_apg:",
        "hex.if0 1, ev_esc, mn_a1", ";mn_aclose", "mn_a1:",
        "hex.if0 1, ev_map, mn_done",
        "mn_aclose:", f"hex.if_flags amap, 1<<{g}, mn_amenu, mn_agame",
        "mn_agame:", "hex.zero 1, mode", "hex.zero 1, amap", ";mn_done",
        "mn_amenu:", f"hex.set 1, amap, {m3}", ";mn_done",
        # the main menu on MAP
        "mn_mainm:",
        "hex.if0 1, ev_esc, mn_mp1", "hex.if0 1, g_live, mn_mp1", "hex.zero 1, amap", ";mn_cont",
        "mn_mp1:",
        "hex.if0 1, ev_enter, mn_mp2", ";mn_tomap", "mn_mp2:",
        "hex.if0 1, ev_help, mn_mp3", "hex.zero 1, amap", ";mn_tohelp", "mn_mp3:",
        "hex.if0 1, ev_map, mn_mp4", ";mn_tomap", "mn_mp4:",
        "hex.if0 1, ev_up, mn_mp5", "hex.zero 1, amap", f"hex.set 1, menu_scr, {MAIN_HELP_SCR}", ";mn_done", "mn_mp5:",
        "hex.if0 1, ev_dn, mn_done", "hex.zero 1, amap", f"hex.set 1, menu_scr, {MAIN_EXIT_SCR}", ";mn_done",
        # the page, opened from the menu (from any main-menu item's m, or MAP's enter)
        "mn_tomap:", "hex.zero 1, menu_scr", f"hex.set 1, amap, {mm}", ";mn_done",
        "mn_nam:",
    ]


# M7 P3.4: the `menu_scr` values the help screen and the main menu's HELP highlight own, as an
# `if_flags` mask (`menu_scr` is a nibble: bit k of the mask is scr == k)
# (P9: and the EXIT highlight, MAIN_EXIT_SCR; P10: and the RESUME highlight, MAIN_RESUME_SCR)
_P34_SCREENS = "(1<<%d)|(1<<%d)|(1<<%d)|(1<<%d)|(1<<%d)" % (HELP_MENU_SCR, HELP_GAME_SCR, MAIN_HELP_SCR, MAIN_EXIT_SCR,
                                                         MAIN_RESUME_SCR)
# P10: LEVEL COMPLETE's hold codes, and the codes that draw LEVEL COMPLETE (the screen and its hold)
_HOLD_SCREENS = "%#06x" % sum(1 << v for v in range(LEVEL_DONE_HOLD_LAST, LEVEL_DONE_ENTER + 1))
_LEVEL_DONE_MASK = "%#06x" % sum(1 << v for v in LEVEL_DONE_SCREENS)


def menu_screen_pixels(cfg, colours, scr: int, sel: int, live: int = 0, stats=None, automap=None, view=None,
                       plasma: bool = False) -> list:
    """M7 P3.4 -- THE ORACLE'S PICTURE of a menu frame: what `_menu_lines` bakes for `menu_scr` =
    `scr` (and, on the skill screen, `menu_sel` = `sel`) -- the main menu on either item, the skill
    screen, LEVEL COMPLETE or the help. ONE mapping from the state to the screen, for every gate
    and test that compares a menu frame (each kept its own table until this rung).
    P9: the main menu on EXIT too; menu.MENU_HALTED (the program halted on EXIT) has NO picture -- it is refused.
    P10: `live` (the program's `g_live`) picks the main menu's variant -- RESUME over NEW GAME while a game is in
    progress; MAIN_RESUME_SCR exists only then (refused otherwise). LEVEL COMPLETE's `stats` is (nsecret, the digit
    slots: menu.stats_digits(*statcode.stats_of(world), statcode.count_digits(world))) -- None, the frame a menu
    without a World bakes (its slots
    empty, `_menu_lines(stats=None)`). M8 C9: an optional third field, the world's g_secretexit -- SECRET EXIT under
    the title (menu.level_done_pixels(secret=)).
    M8: `automap` -- the map's `automap.Pages` (automap.pages_for), None on a map without the page: the main menu then
    has MAP, the help lists M, and the map page (menu.MAP_SCREENS) is `automap.pixels` at `view` = (viewx, viewy),
    16.16 -- the dot is the one picture that depends on the world; MAIN_MAP_SCR is the main menu on MAP.
    M8 C6: `plasma` -- the map has the plasma rifle (plasma_game_on): the help lists key 6."""
    from doomfj.menu import MAP_SCREENS, MENU_HALTED, help_pixels, level_done_pixels, pixels
    if scr == MENU_HALTED:
        raise ValueError("menu.MENU_HALTED: the program halted on EXIT and presents no frame")
    if scr in (MAP_SCREENS + (MAIN_MAP_SCR,)) and automap is None:
        raise ValueError("menu.MAP_SCREENS / MAIN_MAP_SCR: the map page exists only on a map that has it (automap=)")
    if scr in MAP_SCREENS:
        assert view is not None, "the map page's dot is the player's: pass view=(viewx, viewy)"
        return _automap.pixels(automap, *view)
    if scr in (HELP_MENU_SCR, HELP_GAME_SCR):
        return help_pixels(cfg.W, cfg.H, colours, **({"automap": True} if automap is not None else {}),
                           **({"plasma": True} if plasma else {}))
    if scr in LEVEL_DONE_SCREENS:                  # P10: the screen and its hold
        nsecret, digits = stats[:2] if stats is not None else (0, None)
        secret = bool(stats[2]) if stats is not None and len(stats) > 2 else False     # M8 C9: the secret exit
        return level_done_pixels(cfg.W, cfg.H, colours, nsecret, digits, **({"secret": True} if secret else {}))
    if scr == 1:
        return pixels(cfg.W, cfg.H, SKILL_MENU, SKILL_MENU_FIRST + sel, colours)
    if scr == MAIN_RESUME_SCR and not live:
        raise ValueError("menu.MAIN_RESUME_SCR: RESUME is on the main menu only while a game is in progress")
    entries, new_game = main_menu_entries(menu_entries_for(DEFAULT_MENU, automap is not None), DEFAULT_MENU_SELECTED,
                                          live)                                         # M8: MAP on its maps
    item = {0: None, MAIN_HELP_SCR: MENU_HELP_ITEM, MAIN_EXIT_SCR: MENU_EXIT_ITEM,     # P9
            MAIN_RESUME_SCR: MENU_RESUME_ITEM, MAIN_MAP_SCR: MENU_MAP_ITEM}[scr]         # P10; M8
    return pixels(cfg.W, cfg.H, entries, new_game if item is None else entries.index(item), colours)


def exit_lines(boxes, press_miss=(), press_first=(), hits=None) -> list:
    """M7 P2a.2 -- the exit switch in fj (docs/gp-exit.md; the model's P_UseLines for special 11):
    a use PRESS -- `duse` this tic, `pusedn` clear -- sets `pusedn`, and inside any exit box
    (`doors.exit_boxes`, the doors' inclusive 16.16 test) ends the level: `lvdone` 1 and the
    LEVEL COMPLETE screen opens (`mode` 1, `menu_scr` LEVEL_DONE_ENTER: P10's hold, then LEVEL_DONE_SCR) -- drawn from
    the NEXT frame,
    whose menu branch comes before the tics. Use released clears `pusedn`. Runs after the door tic
    (which writes `duse`) and before the player's move, the model's order. M7 P2b: `press_miss`
    runs on a press that misses the exit -- the SR lifts and the S1 switch (`movercode.
    use_line_lines`), after the exit as in the model's P_UseLines. M8: `press_first` runs on every press BEFORE the
    exit's boxes -- the switch textures' floor and lift lines (`switchcode.use_press_lines`, World._use_lines' first
    step); without it the text is P10's. M8 C9: `hits` {box k: lines} -- what box k's press runs before the shared
    hit (exitcode.hit_lines: the secret exit's `lvsec`, the pressed line's own switch cell); None / {}: P10's text"""
    hits = hits or {}
    out = ["hex.if0 1, duse, ex_up",
           "hex.if0 1, pusedn, ex_press", ";ex_done",
           "ex_press:", "hex.set 1, pusedn, 1", *press_first]
    for k, box in enumerate(boxes):
        out += _box_test(f"x{k}", box, f"ex_hit{k}" if k in hits else "ex_hit", f"ex_miss{k}") + [f"ex_miss{k}:"]
    out += [*press_miss,
            ";ex_done",
            *[ln for k in sorted(hits) for ln in (f"ex_hit{k}:", *hits[k], ";ex_hit")],
            "ex_hit:", "hex.set 1, lvdone, 1", "hex.set 1, mode, 1",
            f"hex.set 1, menu_scr, {LEVEL_DONE_ENTER}", ";ex_done",          # P10: LEVEL COMPLETE, its hold first
            "ex_up:", "hex.zero 1, pusedn",
            "ex_done:"]
    return out


def landing_drop_lines() -> list:
    """M7 P8a SPLICE POINT (package A, docs/gp-final-plan.md 1.1 / 4.3 step 9): the dying view's sink at the eye's
    landing (after `dsc_done`): `viewz -= p_vd << 16` behind one `hex.if0` while alive. Spliced only when
    world.player_sinks(PLAYER_MODE).

    M7 P8a A (design S0, O-A1 taken): the descend pre-walk's landing has just set `viewz` (the standing eye, floor +
    41, 16.16) AND `vzcbase` (the eye class's band lists); the drop lowers ONLY viewz -- every projection (the wall
    spans, the step faces, the sprites' sp_z) reads it at run time -- while the planes keep the standing eye's band
    lists: the oracle's `render_wall_frame(view_drop=)` split, exactly. viewz -= p_vd << 16 is the 2-nibble p_vd
    subtracted at nibble 4 with the borrow carried through nibble 7 (viewz may go negative: two's complement, as
    view_z's own values below floor -41). A living player (p_vd 0) pays the one `if0`."""
    return ["hex.if0 2, p_vd, lnd_vd_end",
            "hex.sub_shifted 8, 2, viewz, p_vd, 4",
            "lnd_vd_end:"]


def standalone_key_lines(polls: int = STANDALONE_POLLS, automap: bool = False, plasma: bool = False) -> list:
    """M5 / M7 P1.5 / P9 -- the standalone frame's INPUT, alone: the menu's events and the press latch zeroed, the
    `polls` keyboard polls, the latch OR-ed with the held flags, and the key byte `pkeys` built from the latch.
    tests/fj/test_key_latch.py runs exactly these lines.

    P9 (the owner's play-test, 2026-10-10: "a key pressed since the last input check must count"; doomfj.keyboard):
    the frame acts on `kb_now` -- each held key's nibble is 1 when the key is held after the polls OR went down during
    them -- not on the held flags, which a tap inside one frame's polls left unchanged. `pkeys` (the sim's, the doors',
    the exit's, the restart's and the fire's) and the weapon's number keys (weaponcode) read it. The held flags still
    carry "held" across frames (persisted), and a release with no press in the frame still takes effect.

    M8 (doomfj.automap): `automap` -- the map has the map page, so M's DOWN edge is the menu's `ev_map`. kb.poll's
    table and parameters are frozen (rule 4) and E1M1's poll must stay what it is, so the key is read BESIDE the poll:
    each of the `polls` polls is written out (the same expansion `rep` makes) and followed by `map_key_lines`, which
    reads what the poll left -- the status nibble and the keycode byte, which kb.poll consumes into `kbstat` / `kbcode`
    on every event and discards for a key it does not know (M is one). An idle poll pays one `if_flags`.

    M8 C6: `plasma` -- the map has the plasma rifle, so key 6 is a HELD key (keyboard.HELD_KEYS_PLASMA: `kb_w6`, the
    14th nibble of `kb_now`), read beside each poll the same way (`w6_key_lines`). Off, the text is E1M1's."""
    from doomfj import keyboard as KB
    now = KB.now_cell
    poll = ("kb.poll kbstat, kbcode, " + "".join(f"{KB.flag(k)}, " for k in KB.HELD_KEYS) + f"{KB.KEY_NOW}, "
            "ev_enter, ev_esc, ev_up, ev_dn, ev_help, ev_any, bad")
    if automap or plasma:
        polls_ = (["hex.zero 1, ev_map"] if automap else []) + [
            ln for i in range(polls)
            for ln in [poll] + (map_key_lines(f"kbm{i}") if automap else []) + (w6_key_lines(f"kb6{i}") if plasma else [])]
    else:
        polls_ = [f"rep({polls}, i) " + poll]
    return [
        # M7 P1.5: the menu's events start every frame at zero; the polls set them, the menu
        # state machine reads them
        "hex.zero 1, ev_enter", "hex.zero 1, ev_esc", "hex.zero 1, ev_up", "hex.zero 1, ev_dn",
        "hex.zero 1, ev_help",                                          # M7 P3.4
        "hex.zero 1, ev_any",                                           # P10: any key's down edge
        f"hex.zero {len(KB.held_keys(plasma))}, {KB.KEY_NOW}",          # P9: the press latch (M8 C6: + w6)
        # the polls (M7 P4.1: strafe, fire, 1..4; P9: the latch; P10: ev_any) -- M8: each read for M after it
        *polls_,
        *KB.now_lines(plasma=plasma),                                   # P9: kb_now |= the held flags
        # the frame's keys -> the key byte the sim reads, in wireformat.py's bit order. `xor_by` on a
        # cell just zeroed IS a set, and is the cheapest primitive that does it.
        "hex.zero 2, pkeys",
        f"hex.if0 1, {now('f')}, sa_nf", "hex.xor_by pkeys, 0x1", "sa_nf:",
        f"hex.if0 1, {now('b')}, sa_nb", "hex.xor_by pkeys, 0x2", "sa_nb:",
        f"hex.if0 1, {now('l')}, sa_nl", "hex.xor_by pkeys, 0x4", "sa_nl:",
        f"hex.if0 1, {now('r')}, sa_nr", "hex.xor_by pkeys, 0x8", "sa_nr:",
        # M2-R4: the use key is bit 4, i.e. the HIGH nibble's bit 0 -- see wireformat.KEY_USE.
        f"hex.if0 1, {now('u')}, sa_nu", "hex.xor_by pkeys + dw, 0x1", "sa_nu:",
        # M7 P4.1: strafe left / right and fire -- bits 5, 6, 7 (wireformat.KEY_STRAFE_LEFT / _RIGHT / KEY_FIRE)
        f"hex.if0 1, {now('sl')}, sa_nsl", "hex.xor_by pkeys + dw, 0x2", "sa_nsl:",
        f"hex.if0 1, {now('sr')}, sa_nsr", "hex.xor_by pkeys + dw, 0x4", "sa_nsr:",
        f"hex.if0 1, {now('fi')}, sa_nfi", "hex.xor_by pkeys + dw, 0x8", "sa_nfi:",
    ]


def w6_key_lines(p: str) -> list:
    """M8 C6: after ONE kb.poll on a plasma map -- key '6' (keyboard.W6_CODE, 0x36): its DOWN edge (status 0x9) sets the
    held flag `kb_w6` and its `kb_now` nibble (the press latch), its UP edge (0x8) clears the held flag -- kb.poll's own
    rule for every held key, read from what the poll left in `kbstat` / `kbcode`. Labels `<p>_*`. An idle poll (status
    0) pays the first if_flags"""
    from doomfj.keyboard import W6_CODE, now_cell
    return [f"hex.if_flags kbstat, {(1 << 0x8) | (1 << 0x9):#x}, {p}_no, {p}_ev", f"{p}_ev:",
            f"hex.if_flags kbcode + dw, 1<<{W6_CODE >> 4:#x}, {p}_no, {p}_hi",
            f"{p}_hi:", f"hex.if_flags kbcode, 1<<{W6_CODE & 15:#x}, {p}_no, {p}_k",
            f"{p}_k:", f"hex.if_flags kbstat, 1<<0x9, {p}_up, {p}_dn",
            f"{p}_dn:", "hex.set 1, kb_w6, 1", f"hex.set 1, {now_cell('w6')}, 1", f";{p}_no",
            f"{p}_up:", "hex.zero 1, kb_w6",
            f"{p}_no:"]


def map_key_lines(p: str) -> list:
    """M8: after ONE kb.poll -- `ev_map` = 1 when that poll delivered M's DOWN edge (status 0x9, keycode 0x6D,
    menu.MAP_KEY). Labels `<p>_*`. A poll with no event (status 0) or an up edge (0x8) costs the first if_flags"""
    from doomfj.menu import MAP_KEY
    return [f"hex.if_flags kbstat, 1<<0x9, {p}_no, {p}_dn", f"{p}_dn:",
            f"hex.if_flags kbcode + dw, 1<<{MAP_KEY >> 4:#x}, {p}_no, {p}_hi",
            f"{p}_hi:", f"hex.if_flags kbcode, 1<<{MAP_KEY & 15:#x}, {p}_no, {p}_m",
            f"{p}_m:", "hex.set 1, ev_map, 1", f"{p}_no:"]


def _standalone_input_lines(collide: bool = False, polls: int = STANDALONE_POLLS,
                            menu: list | None = None, door_lines=(), exit_boxes_=(),
                            press_miss=(), monster_tic=(), weapon=(), restart_tic=(), latch=(),
                            use_guard=((), ()), weapon_bar=(), knock_move=(), press_first=(), automap: bool = False,
                            exit_hits=None, exit_walk: bool = False, use_edge: bool = False,
                            plasma: bool = False) -> list:
    """M5 — the standalone tier's frame prologue, in place of `_state_wire_lines`.

    The hosted tier is handed the player's whole world state every frame and echoes the new one
    back. A standalone `.fjm` has neither side of that: it KEEPS `viewx`/`viewy`/`viewangle` across
    the M1 reset (they are excluded from the restore set — see `build_wall_renderer`) and learns
    what the player did from the keyboard device.

    ⚠ THE TIC IS THE SAME CODE. `_player_sim_lines` is spliced in unchanged, so the standalone
    binary's simulation is the one `scratchpad/m14_gate.py` certified byte-exact; only where
    `pkeys` comes from differs. The four `kb.*` flags are edge-driven and persistent ("this key is
    held"), and `pkeys` is rebuilt from them every frame — so `pkeys` itself is ordinary
    restore-set scratch, and only the four flags need to survive the reset.

    M7 P6+P7 (doomfj.lootcode, the "full" player): `latch` -- `p_dd0` = `p_dead`, the death at the tic's START, right
    after the restart on use (which may clear it) and before every guard that reads it (the door tic's, the use lines',
    the weapon keys'); `use_guard` -- (before, after) the use lines: a dead player uses nothing.

    M7 P8a (docs/gp-final-plan.md 4.3 step 6; doomfj.knockcode): `knock_move` -- the player's KNOCK move, spliced right
    after `simmv_done` (the walk's landing, which the dead player's skipped move reaches too: the corpse slides) and
    before the bar's weapon slots (the knock's pickups change them).

    M8: `automap` -- the map has the map page: the polls read M too (`standalone_key_lines`).

    M8 C9 (doomfj.exitcode): `exit_hits` -- exit_lines' per-box lines; `exit_walk` -- the map has a W1 exit (E1M8,
    which has no exit switch): the frozen-level guard is emitted for it too (the walk's after_accept sets `lvdone`);
    `use_edge` -- the use PRESS block (`exit_lines`: the `pusedn` edge, the switch textures, the SR lifts and floor
    switches) is emitted even with no exit box (E1M8: no exit switch, its lifts still take a press).
    M8 C6: `plasma` -- key 6.
    """
    _frozen = bool(exit_boxes_) or exit_walk
    _uses = bool(exit_boxes_) or use_edge
    return [
        *standalone_key_lines(polls, automap, plasma),   # the polls, the press latch, the key byte (P9: factored out)
        *(menu or []),                     # M3: the menu frame + the branch past the world
        # M7 P7: the restart on use after death (restartcode.tic_lines) -- the world frame's START, before the
        # frozen-level guard and the door tic: the model's World.tic runs the restart, then the tic
        *restart_tic,
        *latch,                            # M7 P6+P7: p_dd0 = p_dead (the TIC-START death every guard reads)
        # M7 P2a.2: a finished level is FROZEN -- no door tic, no player tic (the model's frozen
        # tic); the frame draws the world where it stopped
        *(["hex.if0 1, lvdone, lv_live", ";lv_frozen", "lv_live:"] if _frozen else []),
        # M2-R4: the use key -> `duse`, then one tic of every door. THE DOORS TIC FIRST, before
        # the player moves: it is what lets a door opened this frame be walked through on the same
        # frame, and both mirrors have to agree on the order or they disagree about that frame.
        *(["hex.zero 1, duse",
           f"hex.if_flags pkeys + dw, {KEY_USE_MASK:#06x}, duse_nos, duse_yess",
           f"duse_yess:", "hex.xor_by 1, duse, 1",
           f"duse_nos:", *door_lines] if door_lines else []),
        *((list(use_guard[0]) + exit_lines(exit_boxes_, press_miss, press_first, exit_hits) + list(use_guard[1]))
          if _uses else []),
        # M7 P4.1: the weapon -- the model's player phase runs the number keys and the psprites before the move
        *weapon,
        *_player_sim_lines(collide, strafe=True, tap=True),   # M7 P4.1: the game tier strafes; P6+P7: the tap turn
        *knock_move,                       # M7 P8a: the player's knock move, after simmv_done (dead or alive)
        # M7 P6+P7: the bar's weapon slots after the move -- its pickups change the ammo and the owned weapons
        # (weaponcode.bar_lines; everything above lands on simmv_done, the dead player's skipped move too)
        *weapon_bar,
        # M7 P3.1: the monsters tic after the player (the model's order: doors, player, monsters);
        # a frozen level skips them with the player
        *monster_tic,
        *(["lv_frozen:"] if _frozen else []),
        *_int_part_lines("vx", "viewx", "vxsx", "vxdone"),
        *_int_part_lines("vy", "viewy", "vysx", "vydone"),
        # ... and NO echo. There is no host to relay the state, which is the whole point.
    ]


def _moving_thing_tables(rm, cmap, lds, sds, secs, map_wad, mapname, sprite_wad,
                         spr_base, spr_ldbase, spr_dw, spr_cls, *, spr_cache: dict,
                         keep=None, view_rows=(), ltw: int = 1, mobiles: int = 0, extra_lights=(),
                         list_bits: int = 8):
    """M14-e — everything the runtime thing table needs, baked ONCE by thing index.

    The static path bakes one xor-involution block per (subsector, thing), which is only possible
    because a static thing's leaf is known at emit time. Here the leaf is a runtime answer, so the
    same constants bake by INDEX (`doomfj.things.thing_rows`) and the two fields that are properties
    of WHERE the thing stands -- `sp_z` and `sp_lt` -- come from two small per-subsector tables plus
    an add. See `doomfj.things` for the split and for the proof that it reproduces the baked
    constants exactly at every thing's spawn position.

    Returns `(tables, ptloc, decls, nthings, nss)` -- the baked point-location walk is CODE and is
    kept out of the data block for the same reason M14-d's seed descent is: it lives beside the BSP
    walk it mirrors, not inside the region `;__hot_end` jumps over.
    """
    from doomfj.collision import generate_point_location_fj, point_location_decls
    from doomfj.lut_generator import generate_packed_lut_fj
    # M8 size: the map's point location with its arithmetic shared (config PTLOC_SHARED, MAP_SIZE_CONFIG; off on E1M1
    # and E1M2, whose walk is the inline one byte for byte)
    _ptloc_shared = bool(map_cfg(rm.cfg, mapname).PTLOC_SHARED)
    from doomfj.things import (THING_ROW_COLD_BYTES, THING_ROW_COLD_LEN, THING_ROW_HOT_BYTES,
                               THING_ROW_HOT_LEN, cold_row, hot_row, reachable_lightnums,
                               sprite_light_table, subsector_tables, thing_dz, thing_pos_value, thing_rows,
                               tight_far_bound_ok)
    allt = map_wad.things(mapname)
    rows, idx = thing_rows(rm, allt, sprite_wad, spr_base, spr_ldbase, spr_dw, DRAW_ACTOR_TYPES,   # P11 (a)
                           MIN_SPRITE_H, MIN_SPRITE_H_MONSTER, DEG_MINH2_SCENERY, DEG_MINH2_MON,
                           deg=True, spr_near=bool(DEG_SPR_NEAR_TZ), cache=spr_cache,
                           keep=keep, dz_of=lambda t: thing_dz(rm, cmap, lds, sds, secs, t))   # M8 C7: hanging
    things = [allt[i] for i in idx]
    ssflr, sslgt_raw = subsector_tables(rm, cmap, lds, sds, secs)
    lns = reachable_lightnums(rm, secs, extra_lights)        # M8: + the animated lights' states
    lnpos = {ln: k for k, ln in enumerate(lns)}
    # a seg-less leaf has no sector and gets 0 -- nothing can bind to it (point location only ever
    # returns a leaf with geometry), so which row it names never matters
    sslgt = [lnpos.get(ln, 0) for ln in sslgt_raw]
    # M7 P3.1: the monsters' VIEW rows follow the things' own (monstercode.p31_parts) -- a runtime
    # thing's row index is its own index until the row select says otherwise, so these are
    # reachable only through a monster's stub
    nt, nss = len(rows), len(cmap.subsectors)
    rows = list(rows) + list(view_rows)
    sprlt = sprite_light_table(spr_cls, rows, lns)
    # P12 (T5): every runtime row inside proj.project_thing's tight far bound -- the runtime body runs it wherever it
    # has no aim hook (the hosted tiers) -- and its degrade bound no deeper than the base one (the bound reads sp_tzmax)
    for r in rows:
        assert tight_far_bound_ok(r[4], r[0], r[1], rm.cfg.SPR_REACH) and r[5] <= r[4], (   # the EMITTING config's reach
            "P12: a runtime sprite row outside project_thing's tight far bound -- raise Config.SPR_REACH", r[:6])

    def _pack(vals, widths):
        out = shift = 0
        for v, nb in zip(vals, widths):
            out |= (v & ((1 << 8 * nb) - 1)) << shift
            shift += 8 * nb
        return out

    # ⚠ the position array is a hex.vec (one NIBBLE per slot), NOT a packed table (one BYTE per
    # slot): the wire writes it with `hex.input 8` and sim reads it with ptr_index + read_hex 16.
    # Emitting it as a packed LUT would put the strides a factor of 2 apart -- see handoff-m14 5.
    # (the value is `things.thing_pos_value`, which NEW GAME's restart block bakes too -- R6)
    # M7 P5: + the MOBILES' rows (monstercode.p31_parts' `nmob`: the fireball and blood pools' runtime things nt ..),
    # zero -- a free slot's row, in no leaf list (projcode writes a live slot's whole-unit position here)
    from doomfj.monstercode import TD_KEY_ROWS, td_key_rows
    # (M8 F1.5: a wide-list map's cache is sized to its runtime rows -- monstercode.td_key_rows -- by p31_parts)
    _rows = TD_KEY_ROWS if list_bits == 8 else td_key_rows(len(things) + mobiles)
    assert len(things) + mobiles <= _rows, ("P13: more runtime rows than sim.thing_pass_depth's key cache holds",
                                            len(things) + mobiles, _rows)
    thpos = (["thpos_rt:"] + [f"    hex.vec 16, {thing_pos_value(t)}" for t in things]
             + ["    hex.vec 16, 0"] * mobiles)
    text = "\n".join([
        # M14-perf: HOT (everything a reject can reach) and COLD (what only a drawn sprite needs).
        # See doomfj.things -- 94.1% of loads are rejected, and read_entry_packed is linear in the
        # row width, so the cold half is now read only by the 5.9% that survive.
        generate_packed_lut_fj("throw", [_pack(hot_row(r), THING_ROW_HOT_BYTES) for r in rows],
                               THING_ROW_HOT_LEN),
        generate_packed_lut_fj("throwc", [_pack(cold_row(r), THING_ROW_COLD_BYTES) for r in rows],
                               THING_ROW_COLD_LEN),
        "\n".join(thpos),
        # ⚠ ssflr / sslgt / ltbase are NOT emitted any more: every one of them was indexed by the
        # SUBSECTOR, so the emitter knows the answer and `subsector_action` bakes it into the leaf.
        generate_packed_lut_fj("sprlt", sprlt, ltw),        # M7 P3.1: `ltw` bytes a class
    ])
    # the per-leaf lists hold a thing's index + 1 in a byte (things.LIST_MAX_THINGS, the one bound) -- M8 F1.5: in
    # Config.LIST_ID_BITS bits (things.list_max: 254 at 8, 4,094 at 12)
    from doomfj.things import list_max
    assert nt + mobiles <= list_max(list_bits), (
        f"{mapname} has {nt} runtime things and {mobiles} mobiles; the {list_bits}-bit lists hold "
        f"{list_max(list_bits)} (Config.LIST_ID_BITS, docs/f1-runtime-ids.md)")
    decls = ["cur_ss: hex.vec w/4", "cur_ssp: hex.vec w/4", "tp_ret: ;0",
             # the leaf's baked floor height and sprlt row base (see subsector_action)
             "ss_flr: hex.vec 4", "ss_ltb: hex.vec 4",
             # ⚠ a bare hex.vec is ZERO-filled, and one run is one frame -- fj self-modifies, so
             # the host reloads the pristine image every frame. That makes 0 a free-to-restore
             # EMPTY sentinel, which is why bind_things has no clear loop and why the lists hold
             # t+1 rather than t. Deleted ~1.65M ops/frame.
             *point_location_decls(shared=_ptloc_shared)]
    # lightnum -> the row base into `sprlt`, for the leaf to bake, and (M5) each runtime thing's
    # SPAWN leaf. The hosted tier is fed that binding every frame; a standalone build has no host,
    # nothing moves things (that is C4), so the same values bake and `bind_things` takes its
    # `clean` path for every thing and never runs point location.
    return (text, generate_point_location_fj(cmap, shared=_ptloc_shared), decls, nt, nss,
            {ln: k * len(rows) for k, ln in enumerate(lns)},
            [rm.point_in_subsector(cmap, t.x, t.y) for t in things])


WINDOW_TITLE = "FlipJump DOOM"
# P10 (the owner, 2026-10-12): the frame-rate cap the program sends at boot (stl.screen.set_max_fps -> the screen API's 0x03).
# 20 (measured on gamespeed's 10 games, blocked54: frames 33..378 ms, median 125): only the cheap views wait -- the
# world's step is per frame, so this bounds the game's real-time speed from above (the monsters' 2 tics a frame run at
# <= 40 tics/s, DOOM's own 35 near it); a heavy frame is already slower and is never delayed.
MAX_FPS = 20
WINDOW_ICON_SIZE = 32
WINDOW_ICON_INDEX = 181            # PLAYPAL's nearest to the wordmark's rgb(190,22,34)

# The window icon: the DOOM wordmark, drawn as 32x32 pixel art rather than lifted from a lump.
#
# ⚠ PROVENANCE. The silhouette is modelled on a reference the owner supplied
# (`icons8-doom-logo-48.png`): 48x25 of ink, ONE flat colour over 666 of its 707 pixels, and a
# bottom taper -- the D/O/O bottoms sheared off by a rising diagonal while the outer edges sweep
# down into points. That wedge, not the letterforms, is what makes the mark recognisable, and
# seven earlier drafts that invented a gradient, an outline and a bevel all failed because they
# guessed at it instead. Icons8's free tier asks for attribution and the wordmark is id Software's
# trademark whoever renders it; that is the owner's call for their own project, recorded here so
# it is not silently forgotten.
#
# ⚠ ONE DELIBERATE DEPARTURE: the M's V is cut deeper than the reference's. The reference builds
# its M from two ~2-column notches, which at 32/48 round away to a 1px nick and leave a solid
# block. At this size the reference's own proportions do not produce a legible M.
#
# It is ASCII on purpose -- a human can see the icon in the source and edit a pixel by typing.
WINDOW_ICON_ART = (
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
    ".######..######.#####..##...###."
    ".#######.######.######.##..####."
    ".#######.######.######.##..####."
    ".###..##.##..##.##..##.##..####."
    ".###..##.##..##.##..##.###.####."
    ".###..##.##..##.##..##.########."
    ".###..##.##..##.##..##.########."
    ".###..##.##..##.##..##.########."
    ".###..##.###.##.##..##.########."
    ".#######.######.######.########."
    ".#######.######.######.##..####."
    ".#######..#####.#####...#...###."
    ".######....####.####........###."
    ".#####......##...##.........###."
    ".###........................###."
    ".##..........................##."
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
    "................................"
)
assert len(WINDOW_ICON_ART) == WINDOW_ICON_SIZE ** 2, (
    "the icon art is %d chars, not %d -- a row lost or gained its newline"
    % (len(WINDOW_ICON_ART), WINDOW_ICON_SIZE ** 2))


def window_chrome_fj():
    """(macro_lines, call_lines) for the title (0x04), the frame-rate cap (0x03) and the icon (0x05) commands.

    ⚠ THESE MUST BE EMITTED INTO THE **ENTRY** PART, NOT THE PRELUDE, and the docstring here used
    to claim the opposite: "Boot-only ... costs ZERO ops on the frame metric". That was false. The
    M1 self-reset jumps to `__hot_end`, and `__hot_end` sits immediately BEFORE the prelude, so
    everything in the prelude runs again on EVERY FRAME. Measured on a real emission: the icon is
    1,024 `stl.output_char` at 8 ops each, so the chrome cost **8,440 ops and 0.57 ms per frame**,
    for a window decoration that can never change. Emitted before the `;__hot_end` jump instead, it
    runs exactly once, which is what it always claimed to do.

    The icon needs NO WAD: it is generated from `WINDOW_ICON_ART`. That is why every tier gets it,
    including `render`, which passes no sprite wad and therefore used to ship title-only.

    The icon's colours are palette indices, drawn through the palette selected when the command runs -- so it is
    sent after init_screen and the boot palettes (slot 0 selected). The API has no transparency: colour 0 is the
    palette's black, the icon's background."""
    calls = [SW.fj_set_window_title(WINDOW_TITLE),
             SW.fj_set_max_fps(MAX_FPS)]          # P10: the frame-rate cap, once at boot

    n = WINDOW_ICON_SIZE
    body = ["    " + SW.fj_set_window_icon_header(n, n)]
    for y in range(n):
        row = WINDOW_ICON_ART[y * n:(y + 1) * n]
        # ⚠ ONE STATEMENT PER LINE. fj has no statement separator, so N `stl.output_char`s joined
        # by spaces is a parse error -- which is exactly how the first version of this failed, at
        # generated line 371,074, after a 34-minute assembly.
        body.append("    // icon row %d" % y)
        body.extend("    stl.output_char %d" % (WINDOW_ICON_INDEX if c == "#" else 0)
                    for c in row)
    macro = ["// the window icon: the DOOM wordmark from WINDOW_ICON_ART, %dx%d palette indices,"
             " colour 0 its black background. Runs ONCE, from the entry part." % (n, n),
             "def doom_window_icon {"] + body + ["}"]
    calls.append("doom_window_icon")
    return macro, calls


def _monster_tables(types=None) -> list:
    """M8 C8: `types` the map's monster types (p31_parts' "types": an extension type's rows join mstate); None, a tier
    without the monster parts: the core MONSTER_TYPES, as before"""
    from doomfj.monstercode import MONSTER_TYPES, p30_tables_fj      # local: monstercode imports world
    return p30_tables_fj(MONSTER_TYPES if types is None else types)


def emit_wall_renderer(map_wad, mapname, cfg, *, tier: str, asset_wad=None, sprite_wad=None,
                       ablate: frozenset = frozenset(), return_parts: bool = False):
    """Emit the full runtime wall+floor/ceiling renderer for `mapname` as the fj `main` text (everything after
    the fixed includes). Uses the optimized SHARED macros (pixel_tramp/compare_y wall trampoline, the
    xor_by-involution walk, and the M13c3 plane_tramp visplane raster), so this is the single source both
    `build_doom` and the golden test render through. The viewpoint `(vx,vy,va)` is read from stdin (signed
    decimal) at runtime. Geometry comes from `map_wad`; textures/colormap/palette/flats from `asset_wad`
    (defaults to `map_wad` — E1M1 is self-contained; the square-room test passes a separate asset wad).
    `over_align` pads dispatch tables to a 2^n boundary (test layout); pass False for the production
    (build_doom) layout.

    `ablate` (M13p0, measurement-only — NEVER set for build_doom/the golden tests) drops components so
    `scripts/measure_frame.py` can isolate their ops/frame cost by delta:
      ⚠ "planes" and "pass2" WERE listed here and did nothing — declared in `_ABLATE_MODES`, read
        by no code, so they emitted the full program and priced their component at zero. Retired
        2026-09-11; the note on `_ABLATE_MODES` has the detail. Do not re-add a mode here without
        a consumer: `tests/host/test_wall_renderer_helpers.py` now fails on a mode nothing reads.
      - "pass1"   — skip the BSP-walk jump entirely (pass-1 never runs; col arrays stay zero-init),
                    isolating init/input-parse/present residue. ⚠ On its own this leaves pass 2
                    rastering garbage zero-filled columns; it used to be documented as "valid ONLY
                    combined with planes+pass2", which is no longer a combination that exists.
      - "segstub" — the per-seg leaf `stl.fret`s immediately (no full-flag check, no wall_x_range) =
                    the bare walk skeleton (node side tests + subsector dispatch + the SET/CLEAR xorby
                    call overhead), isolating the walk from every per-seg cost.
      - "xrstub"  — the per-seg leaf keeps the `full`-flag pre-check but replaces `wall_x_range` with an
                    immediate cull-fail (no atans, no cull math) = walk + per-seg entry overhead only.
    "segstub"/"xrstub" are mutually exclusive and independent of "pass1".

    `floor_mode` (M13p1): "textured" (default, M13b/M13d2 perspective u,v floors) or "flat" (M13a/M13p1
    flat-colored floors — no per-span DDA seed, no per-pixel sample; `seg_ceilbase`/`seg_floorbase` bake
    the flat's 2-nibble BASE palette index instead of a 5-nibble combined-table slice offset, and the
    combined flat texel table is not emitted at all).

    `wall_mode` "WPX" (M13-WPX, the lines-mode SHIPPING tier) is different in kind: the wall texels
    never enter the combined table at all (it stays at the W1 tier — see `tex_mode`). Instead the WPX
    bank bakes a per-(texture,light) × per-exact-height RUN-LIST bank, giving one
    texture texel per screen pixel down each column for one add per colour run at runtime.

    `wall_mode` (M13p4a): "textured" (default, the real per-seg wall texture) or "W1"/"W2" — every wall
    texture is reduced to a tiny synthetic canvas (`ReferenceModel._tiny_wall_canvas`, the SAME helper
    the oracle uses, R6) before it enters the combined table: W1 = 1×1 (the mode texel), W2 = 1×16 (a
    vertical band strip). `column_render_params`/pass-2/`leaf_body_w` are UNCHANGED — they just sample a
    much smaller table (793,344 texels → tens-to-low-hundreds).

    `plane_near` (M13-2S rung 3a, lines mode only): attribute each column's floor/ceiling surface to
    the nearest MARKING seg -- two-sided included -- instead of to the one-sided wall that claims the
    column. That claiming wall is generally in another room, which is the owner's "the close floor in
    the middle is gray, yet the sides are yellow" bug (docs/handoff-m13-2s.md §2). Marking = DOOM's
    R_StoreWallRange markfloor/markceiling test: the two sides differ in the band-bank key
    (height, light, flat). It CHANGES rendered output, so it is opt-in: without it every tier renders
    byte-identically to before (the `pnear` compile-time flag emits none of the added ops and the bank
    keeps the old shared-key layout; the only residue is +4.7k ops/frame of address-layout tax from
    the added per-column arrays, measured on E1M1 spawn: 23,204,595 -> 23,209,289).

    `raster_mode` (M13pS2): "framebuffer" (default, the UNCHANGED pass-1/pass-2/plane-pass pipeline
    above) or "stream" — THE COLUMN-STREAM COMPOSITE. Pass-1 builds each claimed column's ceiling/
    floor packed-byte BAND LISTS (`plane.build_bands`, `src/fj/plane_bands.fj`) and bakes the W1
    wall's fully-constant lit BYTE (`seg_lit`, computed here at Python emit time from the real
    colormap — no runtime lookup needed), storing them in `col_ceil_bands`/`col_ceil_n`/
    `col_floor_bands`/`col_floor_n`/`col_lit`; then, instead of any framebuffer raster, the frame is
    EMITTED as the device run-stream (`stl.screen.draw_collines_header` + an unrolled
    `rep(VIEW_W,x) stream.emit_column ...` — `src/fj/stream_render.fj`, which the assemble include
    list must therefore contain in this mode), decoded by `StreamScreen`. The framebuffer, the pass-2
    wall trampoline, and ALL plane-pass machinery (`render_planes_spans`/`draw_span*`/`clear_planes`)
    are NOT EMITTED in this mode; the `cm`-label table is the EMIT dispatch table (`cm.emit`, run
    colours) -- run lengths go out through the stl's `hex.print` -- replacing `compile_colormap`'s `cm.apply` table
    (same label — they cannot coexist, and nothing calls `cm.apply` here). Requires `wall_mode="W1"`
    and `floor_mode="flat"` (the only combination pS2 targets — W2's per-band wall lighting and
    textured floors are out of scope). ⚠ every column must be CLAIMED by pass-1 (a closed level
    always does) — an unclaimed column would emit 0 of its VIEW_H rows and stall the device's
    pixel count."""
    # ONE NAME, eight booleans. They are locals from here down, so the body below is unchanged --
    # which is what makes this refactor checkable by the emission baseline rather than by reading.
    _t = tier_flags(tier)
    things, player_sim, collide = _t["things"], _t["player_sim"], _t["collide"]
    moving_things, standalone = _t["moving_things"], _t["standalone"]
    menu, doors = _t["menu"], _t["doors"]
    cfg = tier_cfg(cfg, tier)                         # M7 P4.0: the game tier's view is 84 rows (the bar)
    # the menu's text and the door quantisation were parameters that every caller left at the
    # default; they are the constants they always were.
    menu_entries, menu_selected, door_quant = None, DEFAULT_MENU_SELECTED, DOOR_QUANT
    # `things` needs sprite art. Falling back to the asset wad (and then the map wad) is what
    # `build._resolve_sprite_wad` already did one level up, so a caller only names it when the
    # sprites live somewhere else -- which is true of the gates, and of nothing else.
    if things and sprite_wad is None:
        sprite_wad = asset_wad or map_wad
    assert ablate <= _ABLATE_MODES, f"unknown ablate mode(s): {ablate - _ABLATE_MODES}"
    assert not ({"segstub", "xrstub"} <= ablate), "segstub and xrstub are mutually exclusive"
    # M13-W1R walls + M13-FT1 floors: the shipped tier, and since the flag retirement the ONLY
    # tier. The ladder that got here (textured / W1 / W2 / W2S / WPX walls, textured / flat floors)
    # is in the history, not in the emitter.
    wall_mode, floor_mode = WALL_MODE, FLOOR_MODE
    # M13-WPX carries its real texels in its OWN per-height bank, so the shared combined table
    # (and `seg_lit`) stays at the W1 tier -- one mode texel per texture, not the 793k-texel one.
    # M13-W1R keeps its OWN tex_mode: same 1x1 canvas shape, but the BRIGHT-HALF mode texel
    # (`_w1r_texel`) so the colormap has headroom to randomize in dark sectors.
    tex_mode = wall_mode
    # M13-lines: the DUMB-DEVICE mode (owner ruling 2026-07-27: the device may only print
    # explicit lines/pixels). fj does EVERYTHING -- projection, per-column clip, occlusion, band
    # boundaries, colormap -- and emits raw fillCol [x][y1][y2][colour] records inline at
    # column-claim time. The framebuffer/stream/spans/raster/proj pipelines were the ladder to it
    # and are retired; `lines` is the only raster there is.
    lines = True
    # M13-2S rung 3a: per-column plane attribution. The shipped tier has always set it, and with
    # the framebuffer/stream plane passes retired there is no other way to draw a floor -- a
    # `plane_near=False` lines build renders an EMPTY frame, which is how this was found.
    plane_near = True
    # ablate "pnearcol" prices the emit half alone (per-column attribution OFF, the two-sided claim
    # walk still emitted); "pnearwalk" prices the walk alone (claim sites dropped, per-column ON).
    # Both render wrong on purpose -- measurement only.
    pnear_flag = 1 if (plane_near and "pnearcol" not in ablate) else 0
    # M13-EMIT rung 1 (measurement only): 1 = walk the baked band lists but emit no pairs (prices the
    # two hex.print dispatches), 2 = skip the band walks entirely (prices the whole per-pair path:
    # two hex.read_byte_and_inc pointer reads + the loop + the dispatches). Renders wrong on purpose.
    eabl_flag = 2 if "emitnowalk" in ablate else (1 if "emitnopair" in ablate else 0)
    # M13-EMIT rung 3 (measurement only): run each seg's two vertex atans TWICE, the second time
    # into a dead register. Everything downstream stays bit-identical (the frames must still come
    # out byte-exact), so the delta IS the frame's point_to_angle cost.
    atan_dbl = 1 if "atantwice" in ablate else 0
    # ... and the same trick INSIDE point_to_angle_m, to split the atan into its two halves: the
    # slope divide vs the packed tantoangle LUT read (4 pointer byte-reads).
    slope_dbl = 1 if "slopetwice" in ablate else 0
    table_dbl = 1 if "tabletwice" in ablate else 0
    w2s_flag = wpx_flag = 0                     # retired tiers, kept as the leaf's 0 arguments
    w1r_flag = 1                                # M13-W1R (randomized runs): the shipped wall
    deg_flag = 1                                # 25M-CAP: load-adaptive degradation package
    # M14-b: the state wire. "dec" is the historical three-decimals-on-stdin viewpoint; "bin" is the
    # M14 round-trip format (doomfj.wireformat) -- 16.16 position + BAM + key byte in, state back
    # out ahead of the frame. The echo goes out through `stream.emit_bytes4`, i.e. `hex.print`.
    # M14-e: the runtime thing table. Positions arrive on the wire after the player's state, so it
    # needs the binary wire; and there is nothing to re-bind unless sprites are being emitted.
    assert not moving_things or (things and lines), \
        "moving_things=True is the runtime thing table -- it needs things=True on the lines tier"
    # M5 -- the STANDALONE tier: no host, so no wire in either direction. It keeps the view state
    # across the M1 reset and reads the keyboard device instead, which means the player sim is not
    # optional here: without it nothing would ever move and the keys would go nowhere.
    assert not standalone or player_sim, (
        "standalone=True needs player_sim=True -- the keyboard drives the sim, and nothing else "
        "moves the player")
    assert not standalone or lines, (
        "standalone=True presents draw_collines column records, which is the lines tier")
    # the player start, which only the standalone tier bakes (see the view-state declaration)
    _spawn = spawn_state(map_wad, mapname) if standalone else None
    assert not menu or standalone, "menu=True is a standalone-tier frame producer"
    # `sim.thing_load` externs the full sprite register set, and an extern that has no global is an
    # assembler error -- so the two OPTIONAL registers must be present. Both are in the certified
    # tier; this refuses at emit time rather than 25 minutes into an assemble.
    assert not moving_things or DEG_SPR_NEAR_TZ, (
        "moving_things=True needs DEG_SPR_NEAR_TZ: sim.thing_load loads sp_tzmax2 and sp_base2, "
        "and sp_base2 is only declared under it")
    # M13-W1R rides V1's per-column grain group (`gnrow` via the wnoise lookup) and V1's ditto
    # comparison of it -- without the grain the pattern key does not exist at runtime.
    # V1's grain is not optional: the W1R wall IS the randomized-run tier, and it reads `gnrow`.
    # The flag went with wall_mode -- `wall_noise=False` was unreachable the moment W1R became the
    # only wall there is (the assert that said so is what caught it).
    wall_noise = WALL_NOISE
    # CR-2026-08: emit_region has NO rep(w2s) windowed wall emitter (stream_render.fj, the
    # 'KNOWN GAP' note): a sprite-fragmented column in a W2S build would emit no wall piece
    # and let the floor pairs paint the wall rows. Refuse the combination at build time.
    # V5: stacked boundary pieces + per-boundary plane regions ride the V3 slot machinery and
    # the pnear pid bank -- both must be on.
    stack_flag = 1                              # V5: stacked boundary pieces + per-boundary plane regions
    # P10 G2: a column's BASE pid lives in `sfbase` at a constant CELL offset from its sfflag byte
    # (frame.ts_base_store / lines_base_split), which holds only while a pid is one byte
    # M8 L1: a two-byte pid keeps sfbase's LOW bytes where they were and its HIGH bytes in `sfbhi`, byte-planar, right after
    # sprflag (always 3*VIEW_W cells past the low byte: frame.ts_base_store / lines_base_split's rep(PID_BYTES-1))
    assert cfg.PID_BYTES <= 2, ("a pid is at most two bytes (the rep(PID_BYTES-1) idiom, sfbhi)", cfg.PID_NIBBLES)
    # V5 slot layout: 4-byte pieces [y1][y2][cls][bpid] at u1@0, u2@4, l1@8, l2@12 -- all four
    # fit the EXISTING 16-byte stride, so the whole-nibble shift stays.
    asset_wad = asset_wad or map_wad
    rm = ReferenceModel(cfg)                                  # REAL textures (no _wall_texture override)
    # M7 P4.0 (docs/gp-combat.md section 2): the game tier's status bar and weapon overlay (doomfj.hudcode)
    from doomfj.hudcode import game_hud_parts
    # M8 F4: the map's yellow / red key icons (lootcode.hud_cards; E1M1 none) -- the loot's card cells they read
    # M8 C6: THE PLASMA RIFLE -- on a map that holds one (combat.plasma_on: E1M6, E1M9; never E1M1 / E1M2), in the modes
    # whose player fires the rocket (loot, knockback, infighting: p31_parts' `rockets`); asserted equal to p31_parts'
    _PLASMA = bool(menu and plasma_game_on(map_wad, mapname))
    # M8 C6 (doomfj.powers / powercode): the map's timed powers -- the looting player's (E1M1, E1M2: none, no text)
    from doomfj.powers import INVIS_TYPE as _INVIS_T, SUIT_TYPE as _SUIT_T, map_powers as _map_powers
    _POWERS = _map_powers(map_wad.things(mapname)) if (menu and _lootcode.loot_on(PLAYER_MODE)) else ()
    _hud = game_hud_parts(rm, asset_wad, sprite_wad, map_wad.sectors(mapname),
                          cards=_lootcode.hud_cards(map_wad, mapname) if _lootcode.loot_on(PLAYER_MODE) else (),
                          **({"shadow": True} if _INVIS_T in _POWERS else {}),  # M8 C6: the shadow weapon
                          **({"plasma": True} if _PLASMA else {})
                          ) if menu else None
    # M7 P4.1 (doomfj.weaponcode): the player's weapon, the model's "fire" mode
    from doomfj.weaponcode import weapon_parts
    # M7 P4.2a: the shots resolve through the aim window and hurt (the player mode shoots)
    # M7 P4.2b: ... and make NOISE (nz_leaf at each fire point; monstercode.p31_parts emits the leaf at the same mode)
    from doomfj.noisecode import NOISE_PLAYER_MODES
    from doomfj.world import player_resolves as _player_resolves
    from doomfj.world import MONSTER_TICS_PER_FRAME as _WT_TICS   # M7 P6+P7 E: the monsters' tempo, ONE definition
    # M7 P5 (doomfj.hurtcode, doomfj.projcode): the monsters' attacks LAND -- the player can be hurt and die, the imps'
    # fireballs fly and a hit bleeds. ONE switch for the whole splice, from the two model modes (p31_parts asserts
    # the pair is coherent) -- and a map WITH monsters (p31_parts, below: a monster-less game tier has nobody to
    # hurt the player, and no pools). The weapon then reads the health and death cells (weapon_parts(hurt=)), so it
    # is built once that is known.
    from doomfj.hurtcode import hurt_on as _hurt_on
    from doomfj.world import monster_attacks_land as _monster_attacks_land   # M7 P8a: "full", "push", "final"
    _P5 = bool(menu and _monster_attacks_land(MONSTER_MODE) and _hurt_on(PLAYER_MODE))
    # M7 P6+P7 (doomfj.lootcode, package B): the "full" player -- pickups and gives, blocking by things, nukage,
    # berserk and bonus, and the dead player's guards on the TIC-START death `p_dd0`. ONE switch, from the model mode;
    # the door tic reads `p_dd0` (built below, before the monster parts), so it is known here
    _LOOT = bool(_P5 and standalone and _lootcode.loot_on(PLAYER_MODE))
    # P10 (doomfj.statcode): LEVEL COMPLETE's stats -- the kill, item and secret counters and the digits -- in the game
    # tier, whose menu shows them (the full player: the kills land through damagecode, the items through lootcode)
    _STATS = _LOOT
    cmap = bake_bsp(map_wad, mapname)
    verts = cmap.vertexes
    lds = map_wad.linedefs(mapname); sds = map_wad.sidedefs(mapname)
    # M2/B2: the ONE sector read the emitter makes, so the door override lands here and
    # reaches every consumer -- pids, the band bank, V5 pieces, collision, thing-liveness.
    # Same helper the oracle's `scene_sectors` uses (R6): a door the two mirrors disagree
    # about is the failure this repo has paid for three times.
    secs = map_wad.sectors(mapname)
    # WHETHER THIS MAP HAS A SKY IS A PROPERTY OF THE MAP, not a caller's choice. The retired
    # `sky` flag was carrying two different things: "render V2 sky ceilings" (always yes now) and
    # "this wad has no sky lump at all", which is true of the square-room and arena fixtures. With
    # the flag gone the second meaning has to come from the data, or a sky-less map emits
    # `skyoff.lookup` against a bank that was never built -- an ASSEMBLY error, not a wrong
    # picture, and one no baseline config could have shown because all three are E1M1.
    _has_sky = map_has_sky(secs)

    # ---- M2-R3: THE RUNTIME DOOR -------------------------------------------------------------
    # R2 baked ONE height per door through `sector_heights`, now retired. `doors=True` bakes them ALL, once per
    # state, and puts a nibble in front: the state cell picks which constant block a door-touching
    # seg runs. `_dsecs[k]` is the whole map with every door at state k -- the same `secs` shape
    # every predicate and field builder below already reads, so a door state is expressed as
    # "which sector list do I build this block from" and nothing else has to know about doors.
    #
    # ⚠ THE STRUCTURAL DECISIONS ARE UNIONS, not the shut map's. Whether a seg is walked, whether
    # it marks planes, whether it carries a step face, whether a thing can stand in a subsector --
    # each is a compile-time yes/no that has to hold for EVERY state, because the emitted program
    # is one program. Taking them from the stored (shut) map is exactly the bug the handoff warns
    # about twice: the walk prunes a shut door's subsector, and `thing_live_subsectors` calls a
    # shut door uninhabitable (`ceil_h <= floor_h`). Both would be silently wrong the moment the
    # door opened, and neither shows up in a shut-door frame.
    _dst_tbl = door_states(secs, lds, sds, door_quant) if doors else {}
    _dslot = {si: i for i, si in enumerate(sorted(_dst_tbl))}
    _dmax = max((len(v) for v in _dst_tbl.values()), default=0)
    _dsecs = [apply_sector_heights(
        secs, heights_for_states(secs, lds, sds,
                                 {_si: min(k, len(_st) - 1) for _si, _st in _dst_tbl.items()},
                                 door_quant))
        for k in range(_dmax)]
    _dsecs_open = _dsecs[-1] if _dsecs else secs      # the union for every "could it ever" question

    # M7 P2b: THE MOVERS (doomfj.movers) -- the game tier's lifts and floor switch. A mover seg's
    # constants fan out over ITS mover's states exactly as a door seg's do over its door's (the
    # per-state sector lists `_msecs[si]`, each the map with that one mover moved), chosen at run
    # time by the mover's own state cell (`_mcell`: lstate + slot*dw for a lift, fswitch for the
    # switch's pillars). The union question ("could it ever be open?") takes the pillars LOWERED:
    # stored with floor == ceiling, they are uninhabitable until the switch fires.
    _movers_on = bool(standalone and _dst_tbl and player_sim)
    _lift_st = lift_states(secs, lds, sds, door_quant) if _movers_on else {}
    _lift_slot = {si: k for k, si in enumerate(sorted(_lift_st))}
    # M8 F1.3: every mover from the ONE table (movers.mover_table): the lifts, and each floor group's sectors on its
    # own cell (`movers.switch_cell(g)`; E1M1: the switch's three pillars on `fswitch`). M8 L1: a group's state list
    # moves ALL its sectors (E1M2's switch sectors border each other: a line between two must see both down).
    _floor_groups = _movers.floor_groups(secs, lds, sds, door_quant) if _movers_on else []
    _mtab = _movers.mover_table(secs, lds, sds, door_quant) if _movers_on else {}
    # M8 C4: a texture-change floor (20 / 22) wears its new flat in every state past its first (movers.apply_change_flats
    # -- the oracle's scene_sectors applies the same); {} on E1M1 / E1M2, whose lists are then unchanged
    _msecs = _movers.mover_secs(_mtab, secs, _movers.change_table(_floor_groups))
    _mcell = {si: c for si, (c, _h) in _mtab.items()}
    # M8 (doomfj.lights): THE SECTOR LIGHTS -- a map whose flag is on (config SECTOR_LIGHTS: E1M2), in the game tier,
    # whose world runs the thinkers (doomfj.lightcode's `lt_phase`). A light sector's constants fan out over ITS states
    # exactly as a mover's over its stops: `_lsecs[si]` the map at each of its light states (state 0 the stored light),
    # chosen at run time by the thinker's state nibble `_lcell[si]` (ltst + k*dw) -- the walls (seg_lit), the plane
    # pair ids (pids carry the light), the step faces' classes, a leaf's sprite light base, a baked thing's class.
    # Off (E1M1, and every other tier): all empty, and every predicate below is exactly what it was.
    # M8 C4: and the light switches' sectors (138, kind "switch") on any map that has one -- `lights.game_thinkers`, the
    # model's own list (World.light_thinkers: asserted equal below)
    _lth = _lights.game_thinkers(secs, lds, sds, bool(cfg.SECTOR_LIGHTS)) if _movers_on else []
    _lsecs = {th.sector: _lights.state_secs(secs, th) for th in _lth}
    _lcell = {th.sector: _lightcode.state_cell(k) for k, th in enumerate(_lth)}
    assert not set(_lsecs) & (set(_dst_tbl) | set(_msecs)), (
        f"{mapname}: animated light sectors {sorted(set(_lsecs) & (set(_dst_tbl) | set(_msecs)))} are doors or movers "
        "-- their states would have to be crossed with the machine's")
    _lt_extra = sorted({v for th in _lth for v in th.levels})          # every light an animated sector can show
    # M8 (doomfj.switches; the map's SWITCH_TEX): THE SWITCH TEXTURES CHANGE -- the switch lines a use changes, drawn
    # by the game picture's wall tones (below) and stepped by doomfj.switchcode's lines on the cells `swpr` / `swtm`
    # (the exit's latch is `lvdone`). [] on E1M1: no text anywhere
    from doomfj.reference_model import GAME_RENDER_KW as _GRKS
    _SWI = (_switches.map_switches(secs, lds, sds, verts)
            if (_LOOT and _movers_on and _GRKS.get("wall_tones") and map_cfg(cfg, mapname).SWITCH_TEX) else [])
    _SWI_LAT, _SWI_SR = _switches.latched(_SWI), _switches.repeating(_SWI)
    if any(s_.kind == "lift" for s_ in _SWI):
        assert sorted(_lift_st) == sorted(lift_states(secs, lds, sds)), "M8: a lift switch's slots are the lifts' order"
    # the union question ("could it ever be open?") takes each floor-group sector at its LOWEST floor (a mover's
    # ceiling never moves): E1M1's pillars lowered, as before; a raised floor (58) is at its widest stored
    _flow = {si: (min(h), secs[si].ceil_h) for g in _floor_groups for si, h in g.heights if min(h) < secs[si].floor_h}
    if _flow:
        _dsecs_open = apply_sector_heights(_dsecs_open, _flow)

    # M2-R4: one frame of every door, and the state it walks. Empty for a doors=False build, so
    # the prologue is the line-for-line text it was before doors existed.
    _door_lines = door_line_ids(secs, lds, sds, _dst_tbl) if _dst_tbl else {}
    def _make_door_tic(mon_press=frozenset(), mon_contact=()):
        """the doors' frame (and the lifts', after them); M7 P3.2b: the monsters' presses and contacts, once the
        monster parts are known (the call below is rebuilt then)"""
        dt = (door_tic_lines(sorted(_dst_tbl), {si: len(v) for si, v in _dst_tbl.items()},
                             use_boxes_xy(secs, lds, sds, verts), door_kinds(secs, lds, sds),
                             # M7 P2b: reversal on the player, in the game tier
                             contact=(door_contact_geo(secs, lds, sds, verts)
                                      if (standalone and player_sim) else None),
                             passes={si: pass_state(secs, lds, sds, si) for si in _dst_tbl},
                             mon_press=mon_press, mon_contact=mon_contact,
                             # M7 P7: a player dead at the tic's start presses no door and holds none open
                             dead="p_dd0" if _LOOT else None,
                             # M8 L2: the door switches (SR 63 / S1 103) and the doors a walk-over line opens
                             switches=door_switch_boxes(secs, lds, sds, verts),
                             walked=_doors.requested_doors(secs, lds, sds, map_wad.vertexes(mapname)),
                             # M8 C3: a mixed door's keyed boxes; the switches' cards, latches, stay presses; the
                             # close lines' doors (all empty / plain on E1M1 and E1M2: their text as it was)
                             keyed=_doors.keyed_boxes_xy(secs, lds, sds, verts),
                             switch_info={si_: [e_[1:] for e_ in v_] for si_, v_ in
                                          _doors.switch_entries(secs, lds, sds, verts).items()},
                             nwalk=len(_walk_trig), close=_doors.close_strides(secs, lds, sds),
                             # M8 w2fix: a door reversing at its top clamps there (E1M1 keeps the old step)
                             top_clamp=mapname not in DOOR_TOP_STEP_LEGACY)
              if (_dst_tbl and player_sim) else [])
        # M7 P2b: one frame of every lift, after the doors (the model's mover phase)
        if _movers_on and dt:
            dt = dt + lift_tic_lines(sorted(_lift_st), {si: len(v) for si, v in _lift_st.items()},
                                     {si: _movers.lift_stride(secs, lds, si) for si in _lift_st},
                                     # M8 C4: a perpetual lift (53) runs its own machine; None on E1M1 / E1M2
                                     {si: True for si in _lift_st if _movers.lift_perpetual(secs, lds, si)} or None)
            dt = dt + floor_tic_lines(_floor_groups)          # M8 F1.3: the moving floor groups (none on E1M1)
        if _SWI and dt:
            # M8 (doomfj.switchcode): the door phase's FIRST lines -- the SR countdown and the door switches, on the
            # doors' tic-start states (World._doors_phase -> switch_doors)
            dt = _switchcode.door_phase_lines(_SWI, _dslot, dead="p_dd0" if _LOOT else None) + dt
        return dt
    # M7 P2a.1: the walk-over triggers (doomfj.doors), fired from the collision move
    _walk_trig = walkover_triggers(secs, lds, sds, map_wad.vertexes(mapname)) if _dst_tbl else []
    # M8 C3: the S1 switch latches (W1 bits after the triggers': `wfired + nwalk + latch`) and the WR door lines
    _door_nlatch = len(_doors.switch_latches(secs, lds, sds)) if _dst_tbl else 0
    _door_repeats = _doors.repeat_triggers(secs, lds, sds, map_wad.vertexes(mapname)) if _dst_tbl else []
    _door_tic = _make_door_tic()

    def _seg_door(seg):
        """The door sector whose state this seg's constants depend on, or None.

        A seg is touched either because its OWN sector is the door (its pid and render constants
        come from that ceiling) or because it LOOKS AT one (its V5 stacked upper piece is the gap
        between its own ceiling and the door's). MEASURED on E1M1: 52 and 29 of 2,057, and no seg
        is both -- asserted, because a seg with a door on both sides would need a two-dimensional
        switch and this one is a nibble."""
        if not _dst_tbl:
            return None
        ld_ = lds[seg.linedef]
        f_ = sds[ld_.front if seg.side == 0 else ld_.back].sector
        b_ = sds[ld_.back if seg.side == 0 else ld_.front].sector if ld_.back != -1 else None
        if f_ in _dst_tbl and b_ in _dst_tbl:
            raise AssertionError(
                f"{mapname}: seg on linedef {seg.linedef} has a door on BOTH sides "
                f"({f_} and {b_}); the per-seg state switch addresses one door")
        if f_ in _dst_tbl:
            return f_
        return b_ if (b_ is not None and b_ in _dst_tbl) else None

    def _seg_movers(seg):
        """M8 L1: the mover sectors (lifts, switch pillars) this seg's constants depend on, sorted -- none, one, or
        (E1M2: e.g. linedef 1460 between movers 240 and 241) TWO. M8 C4: a door on the other side is allowed (E1M3's
        DR door lines 519 / 1077, a lift in front): `_seg_machines` pairs them, the door first."""
        if not _msecs:
            return ()
        ld_ = lds[seg.linedef]
        f_ = sds[ld_.front if seg.side == 0 else ld_.back].sector
        b_ = sds[ld_.back if seg.side == 0 else ld_.front].sector if ld_.back != -1 else None
        hit = tuple(sorted({x for x in (f_, b_) if x is not None and x in _msecs}))
        if len(hit) == 2 and _mcell[hit[0]] == _mcell[hit[1]] and _msecs[hit[0]] == _msecs[hit[1]]:
            return hit[:1]          # one machine (the floor-switch sectors: `fswitch`): its states carry both sectors
        return hit

    def _leaf_mover(s_):
        """M7 P2b: the mover sector subsector `s_` lies in (its first seg's front sector), or None"""
        if not _msecs:
            return None
        sec_ = sds[lds[cmap.segs[cmap.subsectors[s_].firstseg].linedef].front
                   if cmap.segs[cmap.subsectors[s_].firstseg].side == 0
                   else lds[cmap.segs[cmap.subsectors[s_].firstseg].linedef].back].sector
        return sec_ if sec_ in _msecs else None

    def _cell_dispatch(tag, cell, svs, block):
        """`hex.switch` on the state nibble `cell` into one block per state -- `block(sv)` gives a state's lines from
        its sector list `svs[k]` -- each ending at `<tag>_end` (states past the last reuse the last block). The
        landings' idiom: plain code, so `hex.set` is legal. (M8: a mover's and a light thinker's.)"""
        return state_dispatch_lines(tag, cell, [block(sv) for sv in svs])

    def _mover_dispatch(tag, m_, block):
        """M7 P2b: `_cell_dispatch` on mover `m_`'s state cell, over its states"""
        return _cell_dispatch(tag, _mcell[m_], _msecs[m_], block)

    def _seg_lights(seg):
        """M8: the ANIMATED light sectors on this seg's two sides, sorted -- none unless the map's lights animate"""
        if not _lsecs:
            return ()
        ld_ = lds[seg.linedef]
        f_ = sds[ld_.front if seg.side == 0 else ld_.back].sector
        b_ = sds[ld_.back if seg.side == 0 else ld_.front].sector if ld_.back != -1 else None
        return tuple(sorted({x for x in (f_, b_) if x is not None and x in _lsecs}))

    def _leaf_light(s_):
        """M8: the animated light sector subsector `s_` lies in (its first seg's front sector), or None"""
        if not _lsecs:
            return None
        sg_ = cmap.segs[cmap.subsectors[s_].firstseg]
        sec_ = sds[lds[sg_.linedef].front if sg_.side == 0 else lds[sg_.linedef].back].sector
        return sec_ if sec_ in _lsecs else None

    def _seg_machines(seg):
        """[(sector, state cell, its per-state sector lists)] -- the machines a dynamic seg's constants switch on:
        its door, or (M7 P2b) its mover, or (M8 L1) its two movers; then (M8) the animated light sectors on its sides.
        At most two, the door / mover first: two take the PAIR switch (`generate_pair_state_switch_fj`). M8 C4: a door
        and a mover (E1M3's door lines in front of a lift) -- the door first, then the mover."""
        d_ = _seg_door(seg)
        ms_ = [(d_, f"dstate + {_dslot[d_]}*dw", _dsecs[:len(_dst_tbl[d_])])] if d_ is not None else []
        ms_ += [(m_, _mcell[m_], _msecs[m_]) for m_ in _seg_movers(seg)]
        ms_ += [(l_, _lcell[l_], _lsecs[l_]) for l_ in _seg_lights(seg)]
        assert len(ms_) <= 2, f"{mapname}: seg on linedef {seg.linedef} switches on {len(ms_)} state cells"
        return ms_

    def _seg_cell(seg):
        """the state cell a dynamic seg's per-state blocks switch on: its door's `dstate` slot or
        (M7 P2b) its mover's cell -- M8: or its animated light's (`ltst + k*dw`); None for a static seg. M8 L1: a seg
        on two machines (two movers; M8: a mover or a door and a light, two lights) switches on BOTH: the pair of their
        cells (`_seg_machines`' order)."""
        ms_ = _seg_machines(seg)
        if len(ms_) == 2:
            return (ms_[0][1], ms_[1][1])
        return ms_[0][1] if ms_ else None

    def _seg_secs(seg):
        """The sector lists this seg's constants must be baked against: one per state of its door
        (M7 P2b: or mover; M8: or animated light), or just the map itself. This is the ONLY place the per-state fan-out
        is decided, so a seg nothing can move emits exactly what it emitted before doors existed."""
        ms_ = _seg_machines(seg)
        if len(ms_) == 2:
            # M8 L1: every PAIR of states, the first machine's major: its state's sector list with the second
            # machine's sector at that one's state (a lift and a light are one sector; the lists differ from the
            # map only there -- the seg's constants read its two sides alone)
            (_a, _ca, sva_), (b_, _cb, svb_) = ms_
            out_ = []
            for sa in sva_:
                for sb in svb_:
                    sv = list(sa)
                    sv[b_] = sb[b_]
                    out_.append(sv)
            return out_
        return [secs] if not ms_ else ms_[0][2]

    def _door_blocks(si, seg, label, build_fields):
        """(block lines, call lines) -- the constant block, or one per state behind a switch.

        `build_fields(sv)` builds the field list against sector list `sv`. For a door seg the call
        site becomes a single `dsw_<label>_go dstate + slot*dw`: no index arithmetic at all,
        because the switch is PER SEG and the door's state cell is already the index. (One shared
        switch over (seg, state) pairs was the alternative and costs a base-add and a wider index
        at every one of the ~81 call sites, to save a table of 16 entries.)"""
        variants = _seg_secs(seg)
        if len(variants) == 1:
            return _seg_xorby_block(label, build_fields(secs)), [f"    stl.fcall {label}, xb_ret"]
        cell = _seg_cell(seg)
        if isinstance(cell, tuple):
            # M8 L1: two movers (M8: or a machine and a light, or two lights) -- a block per PAIR of states behind a
            # switch on both cells (the first machine's state switch, whose landings hex.switch on the second's)
            na_, nb_ = (len(m_[2]) for m_ in _seg_machines(seg))
            assert len(variants) == na_ * nb_
            blk = []
            for i in range(na_):
                for j in range(nb_):
                    blk += _seg_xorby_block(f"{label}_st{i}_{j}", build_fields(variants[i * nb_ + j]),
                                            ret=f"dsw_{label}_x")
            blk += generate_pair_state_switch_fj(
                f"dsw_{label}", cell[1], [[f"{label}_st{i}_{j}" for j in range(nb_)] for i in range(na_)]).splitlines()
            return blk, [f"    dsw_{label}_go {cell[0]}"]
        blk = []
        for k, sv in enumerate(variants):
            blk += _seg_xorby_block(f"{label}_st{k}", build_fields(sv), ret=f"dsw_{label}_x")
        blk += generate_state_switch_fj(
            f"dsw_{label}", [f"{label}_st{k}" for k in range(len(variants))]).splitlines()
        return blk, [f"    dsw_{label}_go {_seg_cell(seg)}"]

    def _switch_seg_blocks(si, seg, label, build_fields, cell, tb_on):
        """M8: `switch_seg_blocks` for seg si -- its fields against the map, with its own tone and (`_tb=tb_on`) its
        used one. A switch seg nothing else moves (asserted: its constants have no door or mover state)"""
        assert len(_seg_secs(seg)) == 1, f"M8: switch seg {si} also moves with a door or a mover"
        # M8 (the polish merge): its two blocks are built against the stored map -- a switch seg on a door, a mover or an
        # animated light sector would need the two machines crossed: refused (none on E1M2)
        assert _seg_cell(seg) is None, (f"{mapname}: switch seg {si} (linedef {seg.linedef}) also moves with "
                                        f"{_seg_cell(seg)}")
        return switch_seg_blocks(label, build_fields(secs), build_fields(secs, _tb=tb_on), cell)

    # ⚠ THE OVERRIDE GOES HERE TOO. `secs` above has the doors applied and `scene` did not, so the
    # emitter held TWO sector sources that disagreed about where a door is. Only
    # `scene.asset_wad.colormap()` is read from it today, which is why nothing broke -- but "one
    # doored, one not" is precisely the two-mirror drift doors.py exists to prevent, and the next
    # reader of `scene` would have inherited it silently. (CR PR#78, R6.)
    scene = build_scene(map_wad, asset_wad, mapname)
    colormap = scene.asset_wad.colormap()
    proj = cfg.PROJECTION << 16
    defs = {d.name.upper(): d for d in asset_wad.texture_defs("TEXTURE1")}

    def _ts_draws_wall_early(seg) -> bool:
        """_seg_draws_wall, needed by the texture/WPX bakes that run before it is defined."""
        ld_ = lds[seg.linedef]
        if ld_.back == -1:
            return False
        fs_ = secs[sds[ld_.front if seg.side == 0 else ld_.back].sector]
        bs_ = secs[sds[ld_.back if seg.side == 0 else ld_.front].sector]
        return fs_.ceil_h > bs_.ceil_h or bs_.floor_h > fs_.floor_h

    def _ts_closed_early(seg) -> bool:
        """Is this two-sided line CLOSED in ANY of its door states, i.e. does it ever render as a
        solid wall? Needed by the texture bakes, which run before `_seg_closed_static`/`_seg_dual`
        are defined. Must select the SAME segs those two do between them."""
        ld_ = lds[seg.linedef]
        if ld_.back == -1 or not secs:
            return False
        fi_ = sds[ld_.front if seg.side == 0 else ld_.back].sector
        bi_ = sds[ld_.back if seg.side == 0 else ld_.front].sector
        for sv in _seg_secs(seg):
            f_, b_ = sv[fi_], sv[bi_]
            if min(f_.ceil_h, b_.ceil_h) <= max(f_.floor_h, b_.floor_h):
                return True
        return False

    # P10 (the owner's play-test, 2026-10-12): the exit, the switches and the doors each wear a tone of their own --
    # the game picture's (GAME_RENDER_KW `wall_tones`, where the full player loots: the game tier), from the map's own
    # level data, as the oracle's `_wall_tones` reads it
    from doomfj.reference_model import GAME_RENDER_KW as _GRKT, wall_tone_names as _wall_tone_names
    _wall_tones = (_wall_tone_names(lds, sds, map_wad.sectors(mapname),
                                    switch_tex=bool(map_cfg(cfg, mapname).SWITCH_TEX))   # M8: an SW2 switch's tone
                   if (_LOOT and _GRKT.get("wall_tones")) else {})
    # M8 (doomfj.switches): every animated switch line's tone once used (its other texture), and the cell its segs'
    # render constants switch on -- the exit's `lvdone` (the level done IS its latch), a latched one's `swpr` nibble
    _wall_tones_on = (_wall_tone_names(lds, sds, map_wad.sectors(mapname), switch_tex=True,
                                       pressed=frozenset(s_.line for s_ in _SWI)) if _SWI else {})
    _sw_cell = {s_.line: ("lvdone" if s_ not in _SWI_LAT else _switchcode.cell(_SWI_LAT.index(s_)))  # M8 C9: 2 exits
                for s_ in _SWI}
    assert not _SWI or _wall_tones, "M8: the switch textures draw through the wall tones"

    def _seg_wall_tex_name(seg):
        """The texture a seg's SOLID body wears.

        ⚠ A CLOSED TWO-SIDED LINE WEARS `upper`, NOT `middle`. Every E1M1 door line has
        middle='-' with the art on upper (AQDOOR02 / BIGDOOR2 / METAL2), so baking `middle` for a
        closed line occludes correctly and paints nothing recognisable. MIRRORS the oracle's
        `_wtex` choice in reference_model.render_wall_frame -- these two must pick the same name
        for the same seg or the frame differs (measured: 8 px on frame 2 when only the oracle had
        the change)."""
        ld_ = lds[seg.linedef]
        sd_ = sds[ld_.front if seg.side == 0 else ld_.back]
        name = sd_.middle
        if ld_.back != -1 and _ts_closed_early(seg) and sd_.upper not in ("-", "", None):
            name = sd_.upper
        # P10: the line's WALL TONE (reference_model.wall_tone_names), the game picture's alone -- the oracle's `_wtex`
        if name not in ("-", "", None):
            name = _wall_tones.get(seg.linedef, name)
        return name

    # the combined dispatch table over every distinct wall texture the one-sided segs use (downscaled to match
    # the oracle's _wall_texture), plus the 1x1 WALL_BG sentinel; per-seg texinfo precomputed via the oracle rule.
    cache = {}
    seg_texinfo = {}                                         # si -> (texbase, texheight, texwidth)
    seg_texinfo_on = {}                                      # M8: a switch seg's, once used (its cell: _sw_cell)
    names = set()
    for si, seg in enumerate(cmap.segs):
        ld = lds[seg.linedef]
        if ld.back != -1 and not _ts_closed_early(seg)                 and not ("tsfull" in ablate and secs and _ts_draws_wall_early(seg)):
            continue
        _tn = _seg_wall_tex_name(seg)
        if rm._wall_texture(asset_wad, _tn, cache, wall_mode=tex_mode) is not None:
            names.add(_tn.upper())
            if seg.linedef in _sw_cell:                      # M8: and its used tone
                names.add(_wall_tones_on[seg.linedef])
    combined, info = [], {}
    for nm in sorted(names) + [None]:
        key = nm if nm else "__WALLBG__"
        if nm is None:
            # W1R's canvas is TWO texels (t1 + the 2C alt), so the texture-less sentinel
            # matches its stride -- both texels the flat shade.
            th, tw, texels = (2, 1, [WALL_BG, WALL_BG]) if tex_mode == "W1R" else (1, 1, [WALL_BG])
        elif nm.startswith("#"):
            # P10: a WALL TONE (reference_model.wall_tone_names) -- its canvas is the oracle's own (`_wall_texture`)
            texels, th, tw = rm._wall_texture(asset_wad, nm, cache, wall_mode=tex_mode)
        else:
            c = downscale_canvas(composite_texture(asset_wad, defs[nm]), rm.downscale)
            th, tw, texels = len(c), len(c[0]), texture_texels(c)
            if tex_mode != "textured":                         # M13p4a: shrink to the tiny synthetic canvas
                texels, th, tw = rm._tiny_wall_canvas(
                    texels, th, tex_mode,
                    pal=asset_wad.playpal() if tex_mode == "W1R" else None)
        while len(combined) % th != 0:                        # align the slice to its texheight (the OR-trick)
            combined.append(0)
        info[key] = (len(combined), th, tw)
        combined += texels
    for si, seg in enumerate(cmap.segs):
        ld = lds[seg.linedef]
        if ld.back != -1 and not _ts_closed_early(seg)                 and not ("tsfull" in ablate and _ts_draws_wall_early(seg)):
            continue
        _tn = _seg_wall_tex_name(seg)
        t = rm._wall_texture(asset_wad, _tn, cache, wall_mode=tex_mode)
        seg_texinfo[si] = info[_tn.upper()] if t is not None else info["__WALLBG__"]
        if seg.linedef in _sw_cell and t is not None:
            # M8: the switch seg's used tone -- the oracle's `_wtex` with the line in `switch_on`
            assert _tn.startswith("#") and _tn == _wall_tones[seg.linedef], (si, _tn)
            seg_texinfo_on[si] = info[_wall_tones_on[seg.linedef]]

    tex = _texel_table("tex", combined, "per_entry", over_align=False)

    # M13-proj: compact one-sided-seg ids (walk-independent, seg-index order) for the 2-byte wire
    # records + the device-resident geometry table (30 B/row packed bytes via _bytes_stream --
    # stream_screen.PROJ_ROW_BYTES must match this layout).

    # M13d2 — the combined FLAT texel table over every distinct ceil/floor flat the one-sided seg sectors use
    # (64x64 RAW, NO downscale; the `&63` wraps). Each flat gets a SLICE offset; the textured span pass samples
    # `flat[slice_offset + (v&63)*64 + (u&63)]`. Missing flats (e.g. the sky placeholder before M16) become a
    # uniform WALL_BG tile via _flat_texels — identical to the oracle. Per-seg bakes the ceil/floor slice offset.
    # M13p1: floor_mode="flat" bakes the flat's 2-nibble BASE palette index instead (M13a tier, `_flat_base`)
    # and skips the combined flat table entirely (not sampled by draw_span_flat).
    flat_texcache: dict = {}
    flat_basecache: dict = {}
    flat_slice: dict = {}
    flat_table = ""

    def _flatval(name: str) -> int:
        return (rm._flat_base(asset_wad, name, flat_basecache))
    cmv = colormap_values(asset_wad, lights=COLORMAP_LIGHTS)
    cm = "\n".join([
        generate_emit_dispatch_table_fj("cm", cmv, index_nibbles=_index_nibbles(len(cmv)),
                                        over_align=True),
    ])
    tantoangle = generate_tantoangle_lut_fj("tantoangle", SLOPERANGE)
    # M13-ATANDISP (lines mode): the SAME tantoangle values as a D4 per-entry dispatch table, so
    # point_to_angle_m can trade its ~289@ packed read (4x read_byte_and_inc + a mul_const, per the
    # stl's documented complexities) for a ~20@ lookup. Byte-exact by construction: same values.
    ttang = (generate_dispatch_table_fj("ttang", tantoangle_table(SLOPERANGE),
                                        index_nibbles=3, result_nibbles=8))
    sdrecip = (generate_dispatch_table_fj("sdrecip", slopediv_recip8_table(),
                                          index_nibbles=3, result_nibbles=6))
    # M13-SRDISP: the SAME lever, FOURTH application. `proj.scale_recip_div` opens with a
    # `read_entry_packed 3` of `slopediv_recip` (~247@), and it runs twice per pass-2 seg, twice
    # per step-face seg and once per projected thing.
    srdisp = (generate_dispatch_table_fj("srdisp", slopediv_recip_table(),
                                         index_nibbles=3, result_nibbles=6))
    # M13-XTADISP: the SAME lever, third application. `proj.wall_scale_setup` runs once per
    # in-frustum seg (169 at E1M1 spawn, 202 at the worst sweep viewpoint) and opens by reading
    # xtoviewangle at x1 AND at x2 -- two ~289@ packed reads = ~15.6k ops per seg, ~2.6M/3.2M a
    # frame spent reading a 161-entry table. As a dispatch table each read is ~20@. Only 161
    # entries, so this costs ~1/25 the program size of the tantoangle conversion.
    xtadisp = (generate_dispatch_table_fj("xtadisp", xtoviewangle_table(cfg.VIEW_W, cfg.TRIG_N),
                                          index_nibbles=2, result_nibbles=8))
    # M13-VTXDISP: the SAME lever, fifth application -- and the largest one left. `proj.angle_to_x`
    # opens with a `hex.read_entry_packed 4` of `viewangletox` and runs TWICE per in-frustum seg
    # inside `wall_x_range_m`. MEASURED on the macro itself with only the `disp` flag changed, both
    # arms vacuity-checked (scratchpad/ca2_price.py): 8,827.7 -> 1,809.5 ops/call, 7,018.2 saved.
    # 2,048 entries at 8 nibbles -> ~41k words, against an 85.5M-word span.
    # ⚠ An earlier version of that probe compared the WHOLE macro against a BARE `vtxdisp.lookup`
    # and reported 8,404.7 -- it was crediting the change with angle_to_x's prologue, which the
    # change keeps. Measure a rep-gated macro by flipping its flag, never against its inner call.
    # ⚠ AND 7,018.2 IS STILL ONLY AN ISOLATED-PROBE PRICE: at one profiled shipped-tier frame it
    # predicts 3,017,826 ops of saving (430 calls) where the WHOLE frame saved 2,564,285. The
    # round-2 RESULT is measured (-1,121,842 shipped median, 260/260 byte-exact); its ATTRIBUTION
    # to these four changes is NOT. Do not estimate from it -- see docs/handoff-constaddr.md §13.8.
    # Values are the SAME `tables.viewangletox_table` the packed LUT bakes (R6 SSOT), masked to
    # 32 bits exactly as `generate_viewangletox_lut_fj` does (the columns are signed sentinels).
    vtxdisp = (generate_dispatch_table_fj(
        "vtxdisp", [v & 0xFFFFFFFF for v in viewangletox_table(cfg.VIEW_W, cfg.TRIG_N)],
        index_nibbles=3, result_nibbles=8))

    # M13-SINADISP: `proj.scale_from_global_angle` computes its DENOMINATOR sine from
    # anglea = ANG90 + (visangle - viewangle). Every caller builds visangle as
    # `viewangle + xtoviewangle[col]`, so viewangle cancels EXACTLY (mod 2^32) and anglea is a
    # function of the screen column alone. The whole prologue + read_sin therefore bakes into a
    # 161-entry dispatch indexed by the column -- the same domain and index width `xtadisp`
    # already uses, so a column valid for one is valid for the other by construction.
    # Values come from the same `tables.sine_table` / `tables.xtoviewangle_table` the fj path
    # reads (R6 SSOT), with the shift written as the config-derived ANGLE_SHIFT, not a literal.
    _ang_shift = 32 - (cfg.TRIG_N.bit_length() - 1)          # = 20 for TRIG_N=4096
    _sine = sine_table(cfg.TRIG_N, 16, 32)
    sinadisp = (generate_dispatch_table_fj(
        "sinadisp",
        [_sine[((a + (1 << 30)) >> _ang_shift) & (cfg.TRIG_N - 1)] & 0xFFFFFFFF
         for a in xtoviewangle_table(cfg.VIEW_W, cfg.TRIG_N)],
        index_nibbles=2, result_nibbles=8))
    # V2: the SKY bank. A sky column has no perspective and no distance lighting, so it is just a
    # band list -- which makes "sky" nothing more than a per-column CHOICE OF CEILING BAND LIST, and
    # needs no new emit path at all. One list per sky texture column, in the same
    # [y2_cumulative][colour] form the plane bands already use, plus a compile-time per-column
    # offset table; the frame supplies `skybase` and the existing prefix walk does the rest.
    skybands, skyoff = _lines_sky_bank(rm, asset_wad, cfg) if _has_sky else ("", "")
    skypid = ""                     # filled below, once the pid map exists
    # V3: the step-face shade bank + the (light, wall-units) class each face-carrying boundary bakes.
    stepcol, step_cls = (_lines_step_bank(rm, asset_wad, cfg, cmap, lds, sds, secs,
                                          w1r=bool(w1r_flag), has_sky=_has_sky,
                                          seg_secs=_seg_secs))
    # V4: the sprite run-list bank + the shade-row bank, and the per-type block bases the things bake.
    _do_things = lines and things
    assert not (things and sprite_wad is None), "things=True needs sprite_wad (see _lines_sprite_bank)"
    # M7 P1.6: `_anim` -- every frame and rotation's region, for P3's animation (nothing reads it yet)
    sprbank, spr_base, spr_dw, spr_ldbase, _anim = (
        _lines_sprite_bank(rm, sprite_wad, cfg, map_wad, mapname) if _do_things
        else ("", {}, {}, {}, {}))
    # M8 (E1M9: 275 classes): the game tier's monsters (_ANIM, below) redo this with TWO-byte classes, so its byte
    # limit is checked once _ANIM is known (`_spr_cls_byte_check`), not here
    sprlight, spr_cls = (_lines_sprite_light(rm, cfg, sprite_wad, map_wad, mapname,
                                             cmap, lds, sds, secs, moving_things=moving_things,
                                             extra_lights=_lt_extra, check=False)
                         if _do_things else ("", {}))
    # h -> [bucket_height:2][bucket:2], the one runtime step of the height quantisation
    sprbkt = (generate_dispatch_table_fj(
        "sprbkt", [0] + [sprite_bucket(h, cfg.VIEW_H) | (sprite_bucket_height(
            sprite_bucket(h, cfg.VIEW_H), cfg.VIEW_H) << 8) for h in range(1, cfg.VIEW_H + 1)],
        index_nibbles=2, result_nibbles=4) if _do_things else "")
    # M7 P1.6: (bucket, normalized row) -> screen row, the table every sprite row goes through
    rowmap = sprite_rowmap_fj(cfg) if _do_things else ""
    spr_cache: dict = {}
    # M14.5 — THE SPLIT. `things_by_ss` is what the leaf BAKES; `_mt_keep` is what the runtime
    # table carries. On a static build everything bakes, exactly as before. On a moving build the
    # SSOT (`baked_thing_mask`) decides, and the two sets are disjoint and cover the drawable set --
    # asserted below, because a thing in NEITHER is invisible with no other symptom (M14-a's
    # failure mode), and a thing in BOTH is drawn twice.
    things_by_ss: dict = {}
    _all_by_ss: dict = {}
    _mt_keep = None
    if _do_things:
        from doomfj.things import baked_thing_mask, drawable_things, vanishable_slots
        _drawable, _draw_idx = drawable_things(rm, map_wad.things(mapname), sprite_wad, spr_cache)
        # (M8 F1.4: the slot-id bound is checked below, once the skills and the runtime pools are known)
        from doomfj.things import mover_leaves as _mover_leaves, mover_mask_kw as _mover_mask_kw   # M8 F1.3
        # M8 C7: a hanging thing is drawn at its spawn sector's ceiling - height in every mirror -- REFUSED where that
        # sector can move (things.hanging_on_movers; scripts/level_survey.py reports the same rows)
        from doomfj.things import hanging_on_movers as _hanging_on_movers
        _hm = _hanging_on_movers(rm, cmap, map_wad, mapname)
        assert not _hm, "M8 C7: hanging things on a moving sector (wad index, type, sector): %s" % (_hm[:8],)
        _baked = (baked_thing_mask(rm, cmap, _drawable, MONSTER_TYPES,
                                   **_mover_mask_kw(rm, cmap, _drawable, _mover_leaves(map_wad, mapname, cmap)))
                  if moving_things
                  else (True,) * len(_drawable))
        _mt_keep = {i for i, b in zip(_draw_idx, _baked) if not b}
        # M14.5 §3.3: the baked things that can VANISH get a 1-nibble flag at a fixed address.
        # Static builds have no wire to carry it, so they keep none -- and stay byte-identical.
        _vis_slots = (vanishable_slots(_drawable, _baked, VANISHABLE_TYPES) if moving_things
                      else {})
        for _di, (_t, _b) in enumerate(zip(_drawable, _baked)):
            _ss0 = rm.point_in_subsector(cmap, _t.x, _t.y)
            _all_by_ss.setdefault(_ss0, []).append(_t)
            if _b:
                things_by_ss.setdefault(_ss0, []).append((_di, _t))
        # THE CONTROL (handoff-m14_5.md §7b.1): baked ∪ runtime == drawable, exactly, no overlap.
        _nb = sum(len(v) for v in things_by_ss.values())
        assert _nb + len(_mt_keep) == len(_drawable) and _nb == sum(_baked), (
            f"M14.5 split lost or duplicated things: {_nb} baked + {len(_mt_keep)} runtime != "
            f"{len(_drawable)} drawable")
        # ... and every leaf is HOMOGENEOUS at spawn, which is what keeps the per-leaf visit order
        # wad order in both mirrors (§4b). A mixed leaf here means the rule was edited without its
        # oracle half, and the gate would find it as a mysterious pixel diff 25 minutes later.
        assert not moving_things or not [s for s, v in _all_by_ss.items()
                                         if 0 < len(things_by_ss.get(s, ())) < len(v)], (
            "M14.5: a leaf holds BOTH baked and runtime things at spawn -- see baked_thing_mask")
    # M14-a — THE PRUNE, settled. Everything that decides whether a leaf/subtree may be dropped now
    # asks `thing_live_subsectors` ("could a thing EVER be here?") instead of `things_by_ss` ("is a
    # thing standing here right now?"). The second answer stops being true the moment the sim moves
    # anything, and it fails SILENTLY -- see the SSOT's docstring. `_do_things` keeps a things=False
    # build bit-identical: with no sprites emitted there is nothing to lose by pruning.
    # ...gated by `_do_things` for the PRUNE, but not for the bbox gate: like the old code, the
    # wedge boxes are inflated whether or not sprites are emitted, because the oracle's half is
    # computed the same way in both cases and the two sets must agree to the node.
    # M2-R3: the OPEN map. `thing_live_subsectors` calls a sector with `ceil_h <= floor_h`
    # uninhabitable, which is exactly what a SHUT door is -- so on the stored map every door
    # subsector is pruned out of the walk and out of the bbox gate, and the first frame after a
    # door opens has nothing emitted for it. The union is the open state.
    _thing_live_gate = thing_live_subsectors(cmap, lds, sds, closed_lifts_lowered(secs, lds, sds, _dsecs_open))
    _thing_live = _thing_live_gate if _do_things else frozenset()
    # THE LOUD FAILURE (handoff-m14.md section 3: "a silent vanish is unacceptable; a hard failure
    # is fine"). Anything the predicate calls uninhabitable must be provably unreachable, so a thing
    # already standing in one means the predicate is wrong -- refuse to emit rather than ship a
    # renderer that can drop it.
    _stranded = sorted(set(_all_by_ss) - _thing_live) if _do_things else []
    assert not _stranded, (
        f"thing_live_subsectors says subsectors {_stranded} are uninhabitable, yet {mapname} spawns "
        f"drawable things in them: {[(t.type, t.x, t.y) for s in _stranded for t in _all_by_ss[s]]}. "
        "The prune would drop those leaves and the sprites would vanish with no other symptom.")
    # M7 P3.1 (docs/gp-monsters.md section 7): the game tier's IDLE monsters -- states, animation,
    # rotation. `_ANIM` is the compile-time switch every P3.1 macro argument reads.
    _p31 = None
    # M8 F1.5 (docs/f1-runtime-ids.md, option A1): the per-leaf lists' id width -- Config.LIST_ID_BITS at the map's
    # MAP_CONFIG (the authority, as for SWITCH_TEX): 8 on E1M1 / E1M2 (every line below emits what it always did), 12
    # on a map whose runtime things + pools + drops pass 254 (the dual table, the `_w` list macros: things.list_macros)
    _LIST_BITS = map_cfg(cfg, mapname).LIST_ID_BITS
    # M8 wave 1 (E1M4, config.Config.THSS_COLD): `thss_rt` -- 16 cells a runtime thing, 5,536 ops on E1M4 -- leaves the
    # narrow-arm window for just past it (before `__hot_end`, the hot data block's declarations below): no arm5 reaches
    # it, and its one game-tier pointer reader (lootcode's pk_drop) re-arms into the window after it. The game tier
    # only (the hosted tiers' sim.bind_things reads it too); E1M1 / E1M2: 0, their text unchanged
    _thss_cold = bool(map_cfg(cfg, mapname).THSS_COLD) and standalone and moving_things
    if _do_things and standalone and moving_things:
        from doomfj.monstercode import p31_parts
        _p31 = p31_parts(rm, map_wad, mapname, sprite_wad, _anim,
                         [map_wad.things(mapname)[w_] for w_ in sorted(_mt_keep)],
                         spr_near=bool(DEG_SPR_NEAR_TZ), boot_skill=BOOT_SKILL, skills=SKILLS,
                         cache=spr_cache, mode=MONSTER_MODE, player=PLAYER_MODE if menu else "walk",
                         static_bank=(spr_base, spr_ldbase, spr_dw),
                         **({"stats": True} if _STATS else {}),         # P10: dm_kill counts the kill
                         list_bits=_LIST_BITS)                          # M8 F1.5: the lists' id width
    _ANIM = 1 if _p31 else 0                  # None: a map without monsters animates nothing
    # M8 C8 (doomfj.soulcode): THE LOST SOULS -- p31_parts' slots, their leaves, the aim's radius-16 class, the render's
    # z; off on a map without one (E1M1, E1M2: not one line)
    _SOUL = bool(_p31 and _p31.get("soul"))
    # M7 P3.3 (D3 d): the game tier's leaf walk is sim.thing_pass_depth (nearest first), which reads `cur_ssp`
    # and not `cur_ss` (P13: the leaf code sets cur_ss only for the index-order sim.thing_pass)
    _depth_pass = bool(_p31 and _p31.get("depth"))
    # M8 F1.5: wide lists have only the game tier's walk (sim.thing_pass_depth_w) and relink; the hosted tiers'
    # bind_things and the index-order sim.thing_pass stay 8-bit (a wide map is built as the game tier)
    assert _LIST_BITS == 8 or not moving_things or (standalone and _depth_pass), (
        "M8 F1.5: %s's %d-bit lists need the game tier's depth walk (tier %r)" % (mapname, _LIST_BITS, tier))
    _STATS = bool(_STATS and _p31)            # P10: the stats count from the monster parts' World
    # M7 P6 (doomfj.barrelcode, the player mode "full"): the barrels, their blasts, the drops and the puffs
    _bar = _p31.get("barrel") if _p31 else None
    _SEEN = 1 if (_p31 and _p31.get("mode") in ("wake", "chase", "decide", "full", "push", "final")) else 0
    # M7 P4.2a (doomfj.aimcode): the game tier's AIM WINDOW, when its player's shots resolve -- recorded by the runtime
    # monsters' projections (their seen machinery reaches xscale for every monster D3 e counts)
    _AIM = 1 if (_SEEN and menu and _player_resolves(PLAYER_MODE)) else 0
    # M8 C2 (docs/c2-slot-ids.md): a monster / barrel SLOT ID's width -- derived from the map's counts (world.slot_nibbles:
    # 3 past 254 slots, E1M6 / E1M7), and the map's Config.SLOT_ID_BITS must name it (MAP_CONFIG): a big map without
    # its entry fails HERE, at emission, never in a gate
    _SN = check_slot_bits(cfg, mapname, _p31["world"].layout) if _p31 else 2
    if _AIM:
        from doomfj import aimcode as _aimcode
        from doomfj.combat import aim_window as _aim_window
        assert _aim_window(rm) == (_aimcode.FIRST, _aimcode.FIRST + _aimcode.NCOLS - 1), "the window moved"
        # M7 P6: a standing barrel records too (radius class aimcode.RC_BARREL)
        _aim_leaf = _aimcode.leaf_lines(cfg.CENTERX, barrels=bool(_bar), centery=cfg.CENTERY, viewh=cfg.VIEW_H,
                                        **({"souls": True} if _SOUL else {}),       # M8 C8: the soul's class
                                        sn=_SN)                                     # M8 C2: the slot ids' width
        # issue #119 items 4 and 7: table_text runs the leaf's emit-time proofs (the MINZ order, every box >= 1 column;
        # a barrel's bound needs its standing frame from the sprite wad)
        _aim_decls = (_aimcode.decls(bool(_bar), **({"souls": True} if _SOUL else {}), sn=_SN)
                      + [_aimcode.table_text(
                          rm, bool(_bar), sprite_wad=sprite_wad,
                          **({"r0": _p31["chase"]["r0"]} if _p31.get("chase") and _p31["chase"]["r0"] != 20 else {}),
                          **({"souls": True} if _SOUL else {}))])                                        # M8 C8
    else:
        _aim_leaf = _aim_decls = []
    # M7 P3.2b: monsters that MOVE press the monster doors and hold closing doors open (docs/gp-monsters.md 8.4)
    _chase = _p31.get("chase") if _p31 else None
    if _chase:
        _door_tic = _make_door_tic(
            mon_press=frozenset(si for si, _b in _chase["mon_door_boxes"]),
            mon_contact=[(f"thpos_rt + {16 * t_}*dw", f"thpos_rt + {16 * t_ + 8}*dw", r_,
                          f"{_chase['live']} + {m_}*dw")         # M7 P4.2a: a LIVE monster (mon_shootable)
                         for m_, (t_, r_) in enumerate(_chase["slots_rt"])])
    # M7 P5 (docs/gp-p5-interface.md, the coordinator's part): the monsters' attacks -- hurtcode's player cells, dp_go,
    # the bar's health / armor and the palette; projcode's fireball and blood pools (p31_parts builds them: their
    # runtime things follow the WAD's, `nt`); the mobile rows (p31_parts' `nmob`, `mobview`)
    _proj = _p31.get("proj") if _p31 else None
    _hrt = None
    _P5 = _P5 and _p31 is not None                     # a map without monsters: nothing attacks
    if _LOOT and not _P5:
        # a map without monsters: nothing attacks (P5's rule above), so nothing loots either -- and the door tic,
        # built before that was known, is rebuilt without the dead player's guard (it would read an undeclared p_dd0)
        _LOOT = False
        assert not _chase
        assert not _SWI, "M8: the switch textures are the looting game tier's (a map with monsters)"
        _door_tic = _make_door_tic()
    # M7 P8a (docs/gp-final-plan.md 3.0): the final rung's three switches, each from its ONE rule -- and so OFF in
    # the "full" / "full" game tier, whose text is blocked51's byte for byte (scratchpad/cr/emit_baseline.py --check):
    # every P8a hook below is emitted behind one of them (after `_LOOT`'s last word: a
    # monster-less map loots nothing)
    from doomfj import world as _W8
    _SINK = bool(_LOOT and _W8.player_sinks(PLAYER_MODE))                      # A: the dying view sinks
    _KNOCK = bool(_LOOT and _W8.knockback_on(PLAYER_MODE, MONSTER_MODE))      # K: P_DamageMobj's thrust, the knock
    _FIGHT = bool(_LOOT and _W8.infighting_on(MONSTER_MODE))                  # I: monsters fight monsters
    # M8 C6: the timed powers ride the looting game tier; invisibility's aim turn the fight's target load (mt_pl)
    assert not _POWERS or _LOOT, "M8 C6: a map's timed powers need the looting player (a map with monsters)"
    assert _INVIS_T not in _POWERS or _FIGHT, "M8 C6: the shadow turn is the fight emission's (monsterdecide)"
    # M8 L4 (doomfj.teleportcode): THE WR TELEPORTS -- the game tier's player (his reactiontime persists, its gate is
    # the standalone prologue's) and its moving monsters; [] on a map without one (E1M1: no text anywhere)
    _TELE = list(_p31["world"].teleports) if (_LOOT and _chase) else []
    # M8 C9 (doomfj.exitcode): the W1 exit lines (52), where the game has the exit's screen ([] on E1M1 / E1M2)
    _EXIT_WALK = (_doors_mod.exit_walk_triggers(lds, map_wad.vertexes(mapname)) if (standalone and menu and _door_tic)
                  else [])
    _EXIT_FIRE = ["hex.set 1, lvdone, 1", "hex.set 1, mode, 1", f"hex.set 1, menu_scr, {LEVEL_DONE_ENTER}"]
    assert bool(_p31 and _p31.get("tele")) == bool(_TELE), "M8 L4: p31_parts' teleports and the emitter's disagree"
    if _TELE:
        from doomfj.monstercode import cell_nibbles as _cn8
        _teleportcode.check_barrels(_p31["world"])
        assert _W8.player_resolves(PLAYER_MODE), "M8: the telefrag kills through damagecode's dm_go (TELEFRAG)"
        assert _cn8(_p31["world"].schema, "mon_facing") == 1, "M8 L4: the knock stubs' facing cell is one nibble"
        # M8 C5: a destination some skill lacks (E1M5's 126) is tested on `g_skill`, a standalone cell
        assert standalone or all(t_.skills == 7 for t_ in _TELE), "M8 C5: a skill-gated teleport needs g_skill"
    assert bool(_p31 and _p31.get("knock")) == _KNOCK, "M7 P8a: p31_parts' knock hooks and the emitter's disagree"
    assert bool(_p31 and _p31.get("fight")) == _FIGHT, "M7 P8a I: p31_parts' fight parts and the emitter's disagree"
    assert not _SOUL or (_KNOCK and _FIGHT), "M8 C8: the lost soul flies on the knock cells and the fight's target load"
    # M8 soultele: a lost soul's teleport (EV_Teleport's z, momz and ceilingz: lostsoul._soul_teleported) -- mm_move's
    # copy (teleportcode.monster_lines soul="walk") and sk_try's (soul="knock"); tests/fj/test_soul_teleport_fj
    _D3 = bool(_LOOT and _W8.compositor_d3(PLAYER_MODE))                       # C: the compositor rules D3 a / b
    assert bool(_p31 and _p31.get("d3")) == _D3, "M7 P8a: p31_parts' compositor rules and the emitter's disagree"
    if _LOOT:                                 # the oracle's two D3 keys (reference_model.GAME_RENDER_KW) follow the rule
        from doomfj.reference_model import GAME_RENDER_KW as _GRK8
        assert bool(_GRK8.get("rt_rank")) == bool(_GRK8.get("exempt_barrels")) == _D3, (
            "M7 P8a (C): GAME_RENDER_KW's rt_rank / exempt_barrels must be %s at PLAYER_MODE %r (world.compositor_d3) "
            "-- flip them with the mode (reference_model.D3_RENDER_KW)" % (_D3, PLAYER_MODE))
    assert bool(_p31 and _p31.get("plasma")) == _PLASMA, "M8 C6: p31_parts' plasma ball and the emitter's disagree"
    # M8 C3 (doomfj.shotcode): the GR 46 shot lines -- recorded by the picture into the aim window, pressed by a gun's
    # shot. Only where the aim window is (`_AIM`) and the doors run; [] / {} on E1M1 and E1M2: no text anywhere
    _shot_spec = (_shotcode.shot_specs(secs, lds, sds, _SWI) if (_AIM and _dst_tbl and player_sim) else [])
    _shot_k = ({li_: k_ for k_, (li_, _t) in enumerate(_doors.shot_lines(secs, lds, sds))} if _shot_spec else {})
    _wpn = weapon_parts(map_wad, mapname, sn=_SN, shoot=_player_resolves(PLAYER_MODE),   # M8 C2: the shot's ids
                        noise=PLAYER_MODE in NOISE_PLAYER_MODES, hurt=_P5,
                        loot=_LOOT, shots=_shot_spec or None, plasma=_PLASMA) if menu else None   # M7 P6+P7: the latch, berserk ...
    # P9: the loot weapon's A_FireMissile calls the pool's rk_spawn -- p31_parts emits the rocket with the loot player
    assert not _LOOT or bool(_p31 and _p31.get("rockets")), (
        "P9: the loot player's launcher fires rk_spawn, which p31_parts emits only with knockback and infighting")
    if _P5:
        assert _proj and _p31.get("nmob"), (
            "M7 P5: MONSTER_MODE 'full' needs p31_parts' pools and mobile rows -- a map with monsters, the game tier")
        from doomfj.hurtcode import hurt_parts
        # issue #121 F7: reset a COPY -- p31_parts' World stays as p31_parts left it (World.reset only rebinds the
        # copy's attributes: `ws`, the tic count, the events, the door scene), so no reader of _p31["world"] sees a
        # state the parts were not built from
        import copy as _copy
        _w5 = _copy.copy(_p31["world"])
        _w5.reset(BOOT_SKILL)
        # boot_wad: the asset wad, whose palette 0 the boot sends as `palette` -- hurtcode asserts playpal0 equals it
        _hrt = hurt_parts(_w5, sprite_wad=sprite_wad, boot_wad=asset_wad,
                          loot=_LOOT,                               # M7 P6: the berserk and bonus palettes
                          **({"suit": True} if _SUIT_T in _POWERS else {}),   # M8 C6: the radiation palette
                          # M8 C2: dt_t's width -- the monsters' runtime rows turn_lines is given
                          **({"slot_rows": [t_ for t_, _r in _chase["slots_rt"]]} if _chase else {}),
                          **({"knock": True} if _KNOCK else {}))   # M7 P8a: dp_go thrusts
        _p5_model_asserts(_p31, _proj, _hrt)
    else:
        assert not _proj and not (_p31 and _p31.get("nmob")), "the pools and mobile rows are P5's (MONSTER_MODE 'full')"
    _ANIM_SEL = "thsel_leaf, thsel_ret" if _ANIM else "0, 0"
    if not _ANIM:               # the one-byte classes stand: their limit (`_lines_sprite_light`'s, deferred above)
        assert len(spr_cls) * STEP_COL_STRIDE <= 0x10000, f"sprite light classes overflow: {len(spr_cls)}"
    if _ANIM:
        sprlight, spr_cls = _lines_sprite_light(rm, cfg, sprite_wad, map_wad, mapname, cmap, lds,
                                                sds, secs, moving_things=moving_things,
                                                extra_heights=_p31["view_heights"],
                                                extra_lights=_lt_extra)        # M8: every light state's
    # M14-e: the runtime half of the same data, baked by INDEX rather than by (subsector, thing).
    _mt_tables, _mt_ptloc, _mt_decls, _MT_NT, _MT_NSS, _MT_LTB, _MT_BINDS = (
        _moving_thing_tables(rm, cmap, lds, sds, secs, map_wad, mapname, sprite_wad,
                             spr_base, spr_ldbase, spr_dw, spr_cls, spr_cache=spr_cache,
                             keep=_mt_keep, view_rows=_p31["view_rows"] if _p31 else (),
                             ltw=2 if _p31 else 1,
                             extra_lights=_lt_extra,       # M8: the animated lights' states reach the leaf bases
                             # M7 P6: + the drops' runtime things after the mobiles
                             mobiles=(_p31["nmob"] + _p31.get("ndrop", 0)) if _p31 else 0,
                             list_bits=_LIST_BITS)                     # M8 F1.5
        if moving_things else ("", "", [], 0, 0, {}, []))
    # M7 P1.3: the per-leaf lists those spawn bindings imply -- baked into the standalone image
    # (the hot block below), where they persist instead of being rebuilt every frame
    from doomfj.things import (byte_array_decl, list_macros, list_max, skill_absent, skill_level_start,
                               spawn_leaf_lists, thing_pos_value)
    # M7 P1.5: the game tier has SKILLS (docs/gp-skill-menu.md). Which things a skill spawns is
    # `skill_absent`'s answer; the runtime things are present by being LINKED, the baked vanishable
    # ones by their `thvis` flag. The image boots at HARD's level start (the skill set v2 runs at);
    # choosing a skill runs that skill's restart block. Hosted tiers are told presence by their host
    # and static tiers draw the whole image, so the skills are the standalone game tier's alone.
    _skills = bool(_do_things and standalone and moving_things)
    _rt_draw = [_draw_idx.index(w) for w in sorted(_mt_keep)] if moving_things else []
    if _skills:
        # a baked thing that varies by skill must have a flag to vary BY -- a map where one did not
        # needs a flag first, and says so here rather than drawing the wrong things
        _abs = [skill_absent(_drawable, _s) for _s in SKILLS]
        _varies = frozenset().union(*_abs) - frozenset.intersection(*_abs)
        _unflagged = sorted(di for di in _varies if _baked[di] and di not in _vis_slots)
        assert not _unflagged, (
            "M7 P1.5: baked things %s change with the skill but have no thvis flag"
            % [(_drawable[di].type, _drawable[di].x, _drawable[di].y) for di in _unflagged[:6]])
        _MT_HEAD, _MT_NEXT, _BOOT_VIS = skill_level_start(_drawable, _rt_draw, _MT_BINDS, _MT_NSS,
                                                          _vis_slots, BOOT_SKILL, max_things=list_max(_LIST_BITS))
    else:
        _MT_HEAD, _MT_NEXT = spawn_leaf_lists(_MT_BINDS, _MT_NSS) if moving_things else ([], [])
        _BOOT_VIS = [1] * len(_vis_slots) if _do_things else []   # (no things: no flags)
    if _do_things:
        # M8 F1.4: THE SLOT-ID BOUND -- the things one frame can hold: the drawable things a game has (one skill's, in the
        # tier with skills: the rest are unlinked / thvis 0; every one elsewhere, where the host or the image says),
        # the runtime pools (fireballs, puffs and blood) and the drops of the dead
        check_slot_ids(max(len(_drawable) - len(_a) for _a in _abs) if _skills else len(_drawable),
                       _p31["nmob"] if _p31 else 0, _p31.get("ndrop", 0) if _p31 else 0, cfg)
    # M14.5: one byte-wide slot per vanishable baked thing, filled from the wire before the walk.
    # ⚠ ZERO-init would mean "hidden", so the host sends the whole block every frame -- it is the
    # host that owns what has been picked up, and fj has no state between frames.
    _MT_NVIS = len(_vis_slots) if _do_things else 0
    # M7 P6 (doomfj.lootcode): the RUNTIME pickups' presence slots, after the baked vanishable ones -- THE thvis LAYOUT
    # (docs/gp-p67-interface.md, package A as built: monsters.MonsterViews' vis_slots then rt_pickups in runtime-thing
    # order; the probe reads "taken" for every pickup from thvis alike). Boot = the boot skill's; each skill's restart
    # half sets them (p6_restart_parts).
    _loot_slots = _lootcode.pickup_slots(_p31["world"], rm, map_wad, mapname, sprite_wad) if _LOOT else None
    _LOOT_EXTRA_VIS = {}
    if _loot_slots:
        assert _loot_slots["nvis"] == _MT_NVIS, (_loot_slots["nvis"], _MT_NVIS)
        _rtp = [r for r in _loot_slots["rt"] if r is not None]
        assert _rtp == sorted(_rtp), "M7 P6: the runtime pickups' thvis slots are in runtime-thing order (A's layout)"
        _LOOT_EXTRA_VIS = {sk: _lootcode.extra_vis(_p31["world"], _loot_slots, sk) for sk in SKILLS}
    if _MT_NVIS:
        # M5: standalone has no host to say what has been picked up, and nothing picks anything up
        # yet (that is C1), so every slot bakes its BOOT value -- since M7 P1.5, whether hard spawns
        # it. Zero means "hidden" -- the reason the hosted tier has to send the whole block every
        # frame.
        _mt_decls = list(_mt_decls) + (
            ["thvis:"] + [f"    hex.vec 2, {v}" for v in list(_BOOT_VIS) + _LOOT_EXTRA_VIS.get(BOOT_SKILL, [])]
            if standalone else
            [f"thvis: hex.vec {2 * _MT_NVIS}"])
    _MT_NROWS = _p31["nrows"] if _p31 else _MT_NT         # M7 P3.1: + the view rows
    # M7 P5: the mobiles are runtime things nt .. nt + nmob - 1 of THIS table -- the pools' `nt` must be its runtime
    # thing count (MonsterViews.nrt's index space: the drawables the bake leaves to the runtime path), and the lists'
    # declared `thnext` extent (2 * nt, the span the restore set carries) must hold the mobiles' links -- M8 F1.5
    # (docs/f1-runtime-ids.md 5): max(2 * nt, nt + nmob) cells, 2 * nt on every map so far (E1M5: 370 <= 478)
    _MT_NMOB = (_p31["nmob"] + _p31.get("ndrop", 0)) if _p31 else 0      # M7 P6: + the drops
    if _MT_NMOB:
        assert _proj["nt"] == _MT_NT == len(_mt_keep), (_proj["nt"], _MT_NT, len(_mt_keep))
    _MT_NTH = _index_nibbles(max(1, _MT_NROWS))       # the row index's width, as check_line's is
    _MT_NSSN = _index_nibbles(max(1, _MT_NSS))
    _MT_NLTI = _index_nibbles(max(1, len(_MT_LTB) * _MT_NROWS)) if moving_things else 1
    # M14.5: the baked call sites' own copy of the record body (`mt`=0). On a static build there is
    # only one body and it keeps its name, so that renderer is emission-identical to before.
    _baked_leaf = "thing_leaf_b" if moving_things else "thing_leaf"
    # M7 P6+P7 E (the owner, 2026-10-05): the game tier's monsters are exempt from the soft raise -- its `dsoftm` is the
    # hard MONSTER_BUDGET, the oracle's GAME_RENDER_KW `exempt_actors` (one key, read here); every other tier
    # keeps DEG_SOFT_MON (the hosted tiers' picture and deg_gate's visual tier do not move)
    from doomfj.reference_model import GAME_RENDER_KW as _GRK
    _DSOFTM = MONSTER_BUDGET if (_p31 and _GRK.get("exempt_actors")) else DEG_SOFT_MON
    # M7 P8a (C, D3 b): the scenery soft count with D3B_SOFT_FLAG -- the barrels' exemption (`sp_ex`), `_D3` alone
    _DSOFTS = DEG_SOFT_SCENERY | (D3B_SOFT_FLAG if _D3 else 0)
    _emit_baked_leaf = bool(moving_things and things_by_ss)

    def _thing_leaf_body(label, mt, aim_baked=False):
        """One instantiation of frame.thing_record_body. `mt` picks where the COLD half of the
        thing's row comes from: 1 = the runtime table (read after every reject), 0 = the leaf's
        xor_by block, where the rep expands to nothing and the table names are never referenced.
        M7 P6 `aim_baked`: a BAKED body that records the aim window (the standing baked barrels'
        `thing_leaf_bb`; every other baked thing keeps the body that never records)."""
        return [f"{label}:",
                # M8 C8: a soul's row select swapped the leaf's floor for its z (soulcode.select_lines): back
                *(_soulcode.leaf_restore_lines() if (_SOUL and mt and label == "thing_leaf") else []),
                f"frame.thing_record_body {THING_BUDGET}, {MONSTER_BUDGET}, {SPRITE_MINZ}, "
                f"{proj}, {cfg.CENTERX}, "
                f"{cfg.CENTERY}, {cfg.VIEW_W}, {cfg.VIEW_H}, {cfg.TEXTURE_DOWNSCALE}, "
                f"{sprite_hd_bucket(cfg)}, {SPR_SLOT_STRIDE}, "     # M7 P1.6: `hdb`
                f"{1 if 'thingtwice' in ablate else 0}, {deg_flag}, {_DSOFTS}, "
                f"{_DSOFTM}, {DEG_SPRB_MINH}, {1 if DEG_SPR_NEAR_TZ else 0}, "
                f"{DEG_SPR_LOWRES_H}, "
                f"{DEG_SPR_NEAR_TZ * 0x10000}, "
                f"{mt}, "
                f"{'throwc' if mt else '0'}, {_MT_NTH}, "
                f"{'sprlt' if mt else '0'}, {_MT_NLTI}, "
                # M7 P3.1: mirrored monster views, the animated runtime body only
                f"{1 if (mt and _ANIM) else 0}, {'trb_mir' if (mt and _ANIM) else 0}, "
                f"{'trb_mu' if (mt and _ANIM) else 0}, "
                # M7 P3.1: the light class's width in bytes (two in the animated game tier)
                f"{2 if _ANIM else 1}, "
                # M7 P3.2a: SEEN -- the runtime body of the wake mode marks each monster's flag
                f"{1 if (mt and _SEEN) else 0}, {'sp_sa' if (mt and _SEEN) else 0}, "
                f"{'trb_seenf' if (mt and _SEEN) else 0}, {'trb_one' if (mt and _SEEN) else 0}, "
                # M7 P4.2a: the runtime monsters' body records the aim window when the player's shots resolve
                f"{1 if ((mt and _SEEN and _AIM) or aim_baked) else 0}"]

    def _baked_barrel_site(cid, ti, tag, t, tfields, tsec, xorby_blocks):
        """M7 P6 (docs/gp-p67-interface.md 5) -- a BAKED barrel's call site: removed (bar_st 0) draws nothing; else a
        jump on its state's low nibble (hex.switch; the seven barrel states' low nibbles are distinct) into its
        state's block: S_BAR1's xor_by block is the map barrel's own (`tfields`, today's), each other state's
        carries its lump's row (monstercode.barrel_view_rows, the anim bank) -- art, depth bounds, bank regions and
        light class; standing (S_BAR1 / S_BAR2) it sets its aim id 1 + nmon + b and class RC_BARREL and draws with
        `thing_leaf_bb`, the baked body that records the aim window. sp_sid is SET (not xored): a runtime thing's
        stub leaves its own id there."""
        from doomfj import gamedata as _gd
        from doomfj.aimcode import RC_BARREL
        from doomfj import aimcode as _aimcode_c2                       # M8 C2: sid_set_lines
        from doomfj.barrelcode import barrel_states
        from doomfj.monstercode import _thing_key
        _w = _p31["world"]
        b = [_thing_key(x) for x in _w.barrel_things].index(_thing_key(t))
        nt_ = len(_p31["rt_slot"])
        sts = barrel_states()
        assert sts[:2] == ["S_BAR1", "S_BAR2"] and len(tfields) == len({n for n, _w_, _v in tfields})
        L = f"ss{cid}_thing{ti}"
        head = [f"    hex.if0 1, tstop, {L}_do", f"    ;{L}_skip", f"  {L}_do:",
                f"    hex.if0 2, bar_st + {2 * b}*dw, {L}_skip"]
        lows, blocks = {}, []
        for k, st in enumerate(sts):
            idx = _gd.STATE_INDEX[st]
            assert 0 < idx < 256 and (idx & 15) not in lows, (st, idx)
            lows[idx & 15] = f"{L}_s{k}"
            if k == 0:
                fields = list(tfields)
            else:
                r = _p31["view_rows"][_p31["bar_view"][idx] - nt_]
                fields = barrel_state_fields(tfields, r, tsec.floor_h,
                                             spr_cls[(rm.wall_lightnum(tsec.light, 0), max(1, r[2]))])
            if _D3:                       # M7 P8a (C, D3 b): every state's block flags the barrel (D3B_SOFT_FLAG)
                fields = list(fields) + [("sp_ex", 1, 1)]
            label = f"thing{tag}_consts" if k == 0 else f"thing{tag}_c{k}"
            xorby_blocks[f"T{tag}" if k == 0 else f"T{tag}_{k}"] = _seg_xorby_block(label, fields)
            stand = k < 2
            blocks += [f"  {L}_s{k}:"]
            if stand:
                blocks += [*_aimcode_c2.sid_set_lines(1 + _p31['nmon'] + b, _SN),      # M8 C2: 3 nibbles past 254
                           f"    hex.set 1, sp_rc, {RC_BARREL}"]
            blocks += [f"    stl.fcall {label}, xb_ret",
                       f"    stl.fcall {'thing_leaf_bb' if stand else _baked_leaf}, thing_ret",
                       f"    stl.fcall {label}, xb_ret", f"    ;{L}_skip"]
        head.append(f"    hex.switch bar_st + {2 * b}*dw, " + ", ".join(lows.get(n, f"{L}_skip") for n in range(16)))
        return head + blocks + [f"  {L}_skip:"]

    # V1: the pseudo-random wall grain, baked straight from the oracle so the two cannot drift (R6).
    # The hash is xors and shifts of the column index, so it evaluates entirely at COMPILE time and
    # the runtime cost is one ~20@ lookup per column -- no table read, no arithmetic, no per-run state.
    # W1R-ANCHOR: the pattern key is (x + wnoff) with wnoff in [0, 640), so the W1R tables
    # cover the whole shifted domain (the hash is pure, so this is just more baked entries).
    # M8 (doomfj.scrollcode): a scrolling map's game tier slides the key of its special-48 segs by lvtime's low byte,
    # so the tables cover WALL_SCROLL_MASK more keys -- only there (lvtime is a standalone cell); E1M1: 801, as before
    _scroll_on = bool(w1r_flag and lines and standalone and _scrollcode.scroll_on(cfg, mapname))
    _scroll_lds = _scrollcode.scroll_lines(lds) if _scroll_on else frozenset()
    assert not _scroll_on or _scroll_lds, ("WALL_SCROLL is set for %s, which has no special-48 line" % mapname)
    _wn_dom = _scrollcode.wnoise_domain(cfg.VIEW_W, bool(w1r_flag), _scroll_on)
    _wn_idx = 3 if w1r_flag else 2
    wnoise = (generate_dispatch_table_fj(
        "wnoise", [rm.wall_noise(x) for x in range(_wn_dom)],
        index_nibbles=_wn_idx, result_nibbles=2))
    # M13-W1R: the randomized-wall walkers, baked from the oracle's own pattern tables (R6).
    w1rpat = (generate_w1r_walls_fj(rm.W1R_TIER_BOUNDS, rm.W1R_PATTERNS)
              if w1r_flag else "")
    # W1R-LOD: the fine (2-px) and coarse (8-px) column-group hashes, dispatch tables like
    # wnoise's -- far tiers mix wnoise2 into their pattern pick, the near tier uses wnoise3.
    wnoise2 = (generate_dispatch_table_fj(
        "wnoise2", [rm.wall_noise2(x) for x in range(_wn_dom)],
        index_nibbles=_wn_idx, result_nibbles=2) if lines and w1r_flag else "")
    wnoise3 = (generate_dispatch_table_fj(
        "wnoise3", [rm.wall_noise3(x) for x in range(_wn_dom)],
        index_nibbles=_wn_idx, result_nibbles=2) if lines and w1r_flag else "")
    slopediv_recip = generate_slopediv_recip_lut_fj("slopediv_recip")   # perf #13
    slopediv_recip8 = generate_slopediv_recip8_lut_fj("slopediv_recip8")  # M13-coarseslope
    # M13-SINPERENTRY: `per_result_nibble` runs EIGHT dispatches per lookup (one per result
    # nibble); `per_entry` runs ONE. MEASURED on the real idiom (scratchpad/ca2_price.py, both
    # arms vacuity-checked): 983.2 -> 452.6 ops/call, i.e. 530.6 saved. read_sin+read_cos run 769
    # times at the sweep-median frame (scratchpad/ca2_callcount.py). The generator docstring
    # chose per_result_nibble for span on a "trig is ~160x/frame" estimate that is 4.8x low; the
    # span it buys is 65,536 -> 81,920 words, 0.02% of an 85.5M-word image.
    finesine = generate_trig_idioms_fj("finesine", cfg.TRIG_N, 16, mode="per_entry")
    finetangent = generate_finetangent_lut_fj("finetangent", cfg.TRIG_N)
    viewangletox = generate_viewangletox_lut_fj("viewangletox", cfg.VIEW_W, cfg.TRIG_N)
    xtoviewangle = generate_xtoviewangle_lut_fj("xtoviewangle", cfg.VIEW_W, cfg.TRIG_N)

    def lrow(light):
        return max(0, min(COLORMAP_LIGHTS - 1, light >> LIGHT_SHIFT))

    def wlit(light, texel, flat_wall=False):
        """The baked constant wall byte (`seg_lit`). W1R bakes it BRIGHTER by
        `W1R_BASE_BRIGHTEN` rows so the randomized run rows can move the tone BOTH ways
        around the W1 tone -- mirrors the oracle's W1R branch (`blr`) exactly (R6).
        W1R-FLAT walls (texture-less only since CR-2026-08; sky walls now pattern) keep the
        plain UNbrightened W1 tone."""
        row = lrow(light)
        if not flat_wall:
            row = max(0, row - rm.W1R_BASE_BRIGHTEN)
        return colormap[row][texel]

    # W1R-FLAT: the combined-table bases whose walls stay FLAT under W1R -- texture-less
    # (the WALL_BG sentinel) only. SKY-textured walls USED to be here too; owner 2026-08-09:
    # they read as blank white slabs, so they now take the standard masonry pattern (mirrors
    # the oracle's W1R-FLAT branch, R6).
    w1r_flat_tb = {info["__WALLBG__"][0]} if w1r_flag else set()

    # M13-bakedbands (the 12M campaign's LUT play): in lines mode EVERY POSSIBLE band list is
    # baked at compile time -- one list per (viewz class) x (height, light, flat-base) key, with
    # the FINAL palette colour folded in (colormap[zrow][base]) and CUMULATIVE absolute y2 per
    # entry -- so the runtime build machinery (build_bands, recip32, built-flags, planeheight)
    # vanishes entirely. Adjacent zrows sharing a final colour merge, so baked lists are also
    # SHORTER than the runtime-built ones (identical pixels). Layout: vpbank +
    # class_idx*(nkeys*130*dw) + key_idx*130*dw; each list = [nA][(y2,colour)xnA] at +0 and the
    # desc half at +65*dw, mirroring the old half-buffer layout.
    # M13-2S rung 3a: does this seg MARK its front sector's planes? One-sided always does; a
    # two-sided one only when its two sides differ in a band-bank key (height, light, flat) --
    # DOOM's R_StoreWallRange markfloor/markceiling test. Equal on both sides => attributing the
    # plane to either sector renders identically, so skipping it is free of error BY CONSTRUCTION.
    def _seg_marks_in(seg, sv) -> bool:
        return seg_marks_in(lds, sds, seg, sv)

    def _seg_marks(seg) -> bool:
        """M2-R3: ANY state. A seg the program must be able to mark in some door position has to be
        emitted in every one -- there is one program, and the compile-time cull cannot be
        conditional on a runtime cell."""
        return any(_seg_marks_in(seg, sv) for sv in _seg_secs(seg))

    # M8 (doomfj.lights): the oracle never skips a two-sided seg with an ANIMATED light on either side (its marking
    # test reads `sector_lights`' keys); the program walks a seg that marks in ANY state (`_seg_marks`). The two agree
    # because every such seg marks in some light state -- an animated light differs from a static neighbour in one of
    # its states, and two animated neighbours differ in some pair. Checked here seg for seg, so the oracle's rule is
    # this program's, not an argument about it.
    for _sg_lt in (cmap.segs if _lsecs else ()):
        assert lds[_sg_lt.linedef].back == -1 or not _seg_lights(_sg_lt) or _seg_marks(_sg_lt), (
            f"{mapname}: seg on linedef {_sg_lt.linedef} touches an animated light and marks in no state")

    def _seg_draws_wall(seg) -> bool:
        """M13-2S rung 3b (ablate "tsfull", measurement only): would this two-sided seg draw an
        upper or a lower wall run? (front ceiling above back ceiling / back floor above front
        floor). "tsfull" routes exactly these through the ONE-SIDED emission path -- full projection,
        scale setup, per-column params, WPX emit -- to price rung 3b's walk+emit BEFORE building it
        (R23/R32: the coarse-cull pre-pass was built before being priced and cost +24.7M). It emits
        FULL-HEIGHT walls instead of upper/lower slices, so it over-emits pixels and does NOT include
        rung 3b's per-column pair BUFFERING: read it as the projection/emit floor, not a bound."""
        ld_ = lds[seg.linedef]
        if ld_.back == -1:
            return False
        fs_ = secs[sds[ld_.front if seg.side == 0 else ld_.back].sector]
        bs_ = secs[sds[ld_.back if seg.side == 0 else ld_.front].sector]
        return fs_.ceil_h > bs_.ceil_h or bs_.floor_h > fs_.floor_h

    def _seg_closed_static(seg) -> bool:
        """Is this two-sided line CLOSED, and closed no matter what any door does?

        DOOM's R_ClipSolidWallSegment treats a closed two-sided line as a solid wall; without that
        the room beyond paints through it, which is what made a shut door "glass". The opening is
        DOOM's: min(ceilings) <= max(floors) means no gap at all.

        ⚠ `_seg_door(seg) is None` is load-bearing, not caution. Solid-vs-marking is decided HERE,
        at COMPILE time, so a seg whose opening changes with a door state cannot be classified
        statically -- it needs a per-state gate in the emitted code (stage B). The ORACLE excludes
        exactly the same segs, by testing `scene.sector_heights`; if these two tests ever disagree
        the mirrors diverge and byte-exactness is gone.
        MEASURED on E1M1: 80 segs qualify here, and 54 more are closed only while a door is shut.
        """
        ld_ = lds[seg.linedef]
        if ld_.back == -1 or _seg_cell(seg) is not None:      # M7 P2b: a mover's seg too
            return False
        fs_ = secs[sds[ld_.front if seg.side == 0 else ld_.back].sector]
        bs_ = secs[sds[ld_.back if seg.side == 0 else ld_.front].sector]
        return min(fs_.ceil_h, bs_.ceil_h) <= max(fs_.floor_h, bs_.floor_h)

    def _seg_dual_cell(seg):
        """A DOOR seg: CLOSED while its door is shut, open otherwise.

        Solid-vs-marking is a compile-time decision everywhere else, but this seg is both at
        different times, so the emitted code carries BOTH bodies behind a one-op state gate.
        The gate is cheap because a door is closed exactly when its state is 0 -- verified on every
        E1M1 door: state 0 puts the door ceiling ON the floor, so the opening is 0 and every later
        state opens it. MEASURED: 54 segs.
        """
        ld_ = lds[seg.linedef]
        if ld_.back == -1 or _seg_cell(seg) is None:          # M7 P2b: or a mover's
            return None
        fi_ = sds[ld_.front if seg.side == 0 else ld_.back].sector
        bi_ = sds[ld_.back if seg.side == 0 else ld_.front].sector

        def _shut(sv):
            f_, b_ = sv[fi_], sv[bi_]
            return min(f_.ceil_h, b_.ceil_h) <= max(f_.floor_h, b_.floor_h)

        st_ = [_shut(sv) for sv in _seg_secs(seg)]
        cell = _seg_cell(seg)
        cells_ = list(cell) if isinstance(cell, tuple) else [cell]
        # M8 C4 (`seg_shut_gate`, the survey's rule too): the gate reads ONE machine's state -- `hex.if0` when shut is
        # EXACTLY its state 0 (every E1M1 / E1M2 seg: their text unchanged), else `hex.if_flags` on its shut MASK (a
        # lift shut while near its top: E1M3's 515, E1M7's 269 ...; M8 L1 + F1.3: of two machines, the one the shut
        # pairs depend on -- E1M2's 1199 on floor 206's state 0). A pattern of both machines is refused
        g_ = seg_shut_gate(st_, [len(m_[2]) for m_ in _seg_machines(seg)])
        if g_ in ("never", "every"):
            return None                    # never shut: a marking seg; shut at EVERY state: `_seg_closed_moving`
        assert g_ is not None, (f"{mapname}: seg on linedef {seg.linedef} is shut at states "
                                f"{[k for k, x in enumerate(st_) if x]} of {cell}: no one machine's state decides it")
        m_, mask_ = g_
        return cells_[m_] if mask_ == 1 else (cells_[m_], mask_)

    def _seg_closed_moving(seg) -> bool:
        """M8 (CR of #146: E1M2 lines 2033 / 2062 (tag 10) and 2050 / 2075 (tag 41)): a DYNAMIC seg -- a door's or a
        mover's -- that is CLOSED AT EVERY STATE (the static side floor == ceiling, the moving floor lowering onto it):
        the oracle's `_closed2s` draws it solid at every state, so it takes the solid path at compile time like
        `_seg_closed_static`; its constants stay per state (`_door_blocks` switches on its cell), so the moving front
        floor still reaches the wall. `_ts_closed_early` already baked its solid texture."""
        ld_ = lds[seg.linedef]
        if ld_.back == -1 or _seg_cell(seg) is None:
            return False
        fi_ = sds[ld_.front if seg.side == 0 else ld_.back].sector
        bi_ = sds[ld_.back if seg.side == 0 else ld_.front].sector
        return all(min(sv[fi_].ceil_h, sv[bi_].ceil_h) <= max(sv[fi_].floor_h, sv[bi_].floor_h)
                   for sv in _seg_secs(seg))

    def _seg_dual(seg) -> bool:
        """A DOOR seg (or a mover's): CLOSED while its cell is at state 0, open otherwise (`_seg_dual_cell`)"""
        return _seg_dual_cell(seg) is not None

    def _seg_as_solid(seg) -> bool:
        """Does this seg go down the one-sided (wall-emitting) path?"""
        return (lds[seg.linedef].back == -1 or _seg_closed_static(seg) or _seg_closed_moving(seg)   # M8: CR of #146
                or ("tsfull" in ablate and _seg_draws_wall(seg)))

    def _seg_as_piece(seg) -> bool:
        """CR-2026-08 (the node-gate fix): is this a PIECE-CARRYING marking seg (um/lm nonzero)?
        Piece segs must keep running after claim-completion until the face budget is spent, so a
        gated subtree containing one needs the compound skip test, not plain tsstop."""
        ld_ = lds[seg.linedef]
        if ld_.back == -1 or not _seg_marks(seg):
            return False
        um_, lm_ = _seg_piece_modes(seg)
        return bool(um_ or lm_)

    def _seg_piece_modes(seg):
        """(um, lm) ORed over the seg's door states -- whether a FACE BLOCK is emitted at all is a
        compile-time decision, while which face it draws is a per-state constant (`seg_fmask`). A
        door that carries a riser only when it is open still needs the block baked when it is
        shut."""
        ld_ = lds[seg.linedef]
        um_ = lm_ = 0
        for sv in _seg_secs(seg):
            a_, b_ = rm.v5_side_modes(sv[sds[ld_.front if seg.side == 0 else ld_.back].sector],
                                      sv[sds[ld_.back if seg.side == 0 else ld_.front].sector], _has_sky)
            um_, lm_ = um_ or a_, lm_ or b_
        return um_, lm_

    def _seg_in_walk(seg) -> bool:
        """Does the emitted walk do per-seg work for this seg? (the prune predicate's unit)

        ablate "pnearprune" (measurement only): keep the PRE-rung-3a one-sided prune rule while
        still emitting the two-sided claim sites, to price what the wider prune costs. Renders
        wrong (claims inside pruned subtrees are lost) -- never ship it."""
        if "pnearprune" in ablate:
            return lds[seg.linedef].back == -1
        return (_seg_as_solid(seg) or (plane_near and _seg_marks(seg))
                or lds[seg.linedef].back == -1)

    lines_key_ids: dict = {}
    lines_vz_classes: dict = {}
    lines_pid: dict = {}                       # M13-2S rung 3a: (ceil key, floor key) -> pid (1-based)
    lines_bank_keys: list = []                 # the bank's key order (a LIST: pid pairs repeat keys)

    def _plane_keys(sec):
        return ((sec.ceil_h, plane_key_light(sec.light), _flatval(sec.ceil_tex), sec.ceil_tex.upper()),
                (sec.floor_h, plane_key_light(sec.light), _flatval(sec.floor_tex), sec.floor_tex.upper()))

    for _si_ss, _ss in enumerate(cmap.subsectors):
        _m_ss = _leaf_mover(_si_ss)
        for _sv_ss in ([secs] if _m_ss is None else _msecs[_m_ss]):    # M7 P2b: every state
            _sec = rm._seg_sector(lds, sds, _sv_ss, cmap.segs[_ss.firstseg])
            lines_vz_classes.setdefault(rm.view_z(_sec.floor_h), len(lines_vz_classes))
    for _seg in cmap.segs:
        # M13-2S rung 3a: a marking two-sided seg attributes ITS front sector's planes, so that
        # sector's two band lists must be in the bank too (E1M1: 159 -> 227 distinct keys).
        if not _seg_in_walk(_seg):
            continue
        # M2-R3: once per STATE of this seg's door (once, for a seg no door moves). A pid the
        # seg can bake in some state but that is not in this registry is an emit-time KeyError,
        # which is the right failure -- but only because the registry is filled here first.
        for _sv in _seg_secs(_seg):
            _ck, _fk = _plane_keys(rm._seg_sector(lds, sds, _sv, _seg))
            lines_key_ids.setdefault(_ck, len(lines_key_ids))
            lines_key_ids.setdefault(_fk, len(lines_key_ids))
            if (_ck, _fk) not in lines_pid:
                lines_pid[(_ck, _fk)] = len(lines_pid) + 1   # 1-based: 0 == "not attributed yet"
            # V5: a stacked piece's REGION shows its boundary's BACK sector, so back pairs need
            # pids (and band lists) too. Registered for every two-sided walk seg -- a superset
            # of the face-carrying ones, a few extra keys at most.
            if stack_flag and lds[_seg.linedef].back != -1:
                _bsec5 = _sv[sds[lds[_seg.linedef].back if _seg.side == 0
                             else lds[_seg.linedef].front].sector]
                _bck, _bfk = _plane_keys(_bsec5)
                lines_key_ids.setdefault(_bck, len(lines_key_ids))
                lines_key_ids.setdefault(_bfk, len(lines_key_ids))
                if (_bck, _bfk) not in lines_pid:
                    lines_pid[(_bck, _bfk)] = len(lines_pid) + 1
    # M13-2S rung 3a — the bank LAYOUT. With per-column attribution the emit half has to recover
    # a column's two band lists from ONE byte, so `plane_near` lays the bank out per SECTOR PLANE
    # PAIR (pid): pid p's ceiling list is slot 2(p-1), its floor list 2(p-1)+1, hence
    #   ceil = vzbank + (p-1)*4*half_slots*dw   and   floor = ceil + 2*half_slots*dw
    # -- one mul_const plus adds. The alternative (per-column address cells read back with
    # hex.ptr_index + hex.read_hex 8) measured ~780 dispatches per column, +5M/frame. Keys stop
    # being shared between pids, so the bank grows (E1M1 1.42M -> 1.91M words); without
    # plane_near the layout is EXACTLY the old shared-key one.
    lines_bank_keys = ([k for pair in lines_pid for k in pair])
    # CR-2026-08: a pid must fit ONE BYTE everywhere it flows (the per-column pclm store is
    # `hex.write_byte pptr, seg_pid`, and skypid dispatches on 2 nibbles). E1M1-lite bakes
    # ~230 pairs; a denser map would silently alias pids without this.
    # M4: the pid is PID_NIBBLES wide everywhere it flows -- the per-column pclm store, pval8/cpid,
    # and skypid's dispatch index. 2 nibbles (one byte) is the default and E1M1's shipped width;
    # the seven-level set needs 4. MEASURED per map: E1M1 222, E1M5 147, E1M8 90 fit a byte;
    # E1M2 376, E1M3 337, E1M4 276, E1M9 340 do not.
    # Printed on every build, not only on failure: the pid count is the budget that the DOOR
    # QUANTUM spends (each extra door stop is a new (ceil, floor) pair), and finding that out from
    # an AssertionError 10 minutes into a build is how one quant change was chosen twice.
    print("pid bake: %s pairs baked, %s addressable at PID_NIBBLES=%d"
          % (len(lines_pid), 16 ** cfg.PID_NIBBLES - 1, cfg.PID_NIBBLES), flush=True)
    assert len(lines_pid) < 16 ** cfg.PID_NIBBLES, (
        f"{mapname} bakes {len(lines_pid)} pids, past the {16 ** cfg.PID_NIBBLES - 1} that "
        f"{cfg.PID_NIBBLES} nibbles address -- raise Config.PID_NIBBLES")
    # ⚠ THERE IS NO "MUST BE EVEN" RULE, and an assert here used to claim there was. Only pclm[]
    # STORAGE is byte-granular (PID_BYTES = ceil(PID_NIBBLES/2)); the VALUE width is free. 3
    # nibbles is the right choice for a multi-level image: 4,095 against a global seven-map space
    # of 1,788, stored in 2 bytes with the top nibble permanently zero.
    # It is not cosmetic. `hex.cmp` bills m(3@+8) counting DOWN FROM THE MOST SIGNIFICANT nibble,
    # with m=n when the values are EQUAL -- the ditto-hit common case -- so an always-zero top
    # nibble is paid in full on every equal compare, four times per column in the V5 ditto block.
    # M4: the pid is PID_NIBBLES wide in every place it lives -- pclm[]/pval8/cpid/p2_dpid, the
    # skypid index, `seg_bpid`, and the V5 PIECE SLOT (PIECE_BYTES per piece, written by
    # `ts_piece_wr` and read back by BOTH the stacked and the non-stacked loaders).
    # ⚠ `sfslot`'s stride grows with it (Config.SLOT_SHIFT) -- but `spslot` has its OWN
    # SPR_SLOT_STRIDE and must NOT be scaled with it. Blanket-replacing the shift sites (they share
    # the local name `slot_idx`) scaled the SPRITE index into an array still sized for 16 and cost
    # three gate cycles. **A pid change is proved by ca2_sweep, not by deg_gate.**
    # ... and which PIDs are sky at all. A pid is (ceiling key, floor key) and the ceiling key
    # carries the flat NAME, so sky-ness is decided entirely at compile time: one dispatch per
    # column tells the emit loop whether to take the sky list or the plane list. pids are 1-based
    # (0 = "not attributed yet"), so slot 0 is a non-sky filler.
    skypid = (generate_dispatch_table_fj(
    "skypid",
    [0] + [1 if ck[3] == "F_SKY1" else 0 for (ck, _fk) in lines_pid],
    index_nibbles=cfg.PID_NIBBLES, result_nibbles=2) if _has_sky else "")
    n_bank_keys = max(1, len(lines_bank_keys))

    # M13-15M BANDS-AS-CODE: the shipping-tier emit path — every band half-list baked as raw-op
    # CODE (see lut_generator.generate_bands_walk_fj; ~40-70 executed ops per emitted pair vs
    # ~2,600 for the data walk). Ablate builds keep the data bank.
    ascode = 1 if (lines and not ablate) else 0
    bands_code, sky_base_id = "", 0
    if ascode:
        _main_lists = _band_pair_lists(rm, cfg, asset_wad, lines_vz_classes, lines_bank_keys,
                                       True)
        _sky_lists = _sky_pair_lists(rm, asset_wad, cfg) if _has_sky else []
        sky_base_id = len(_main_lists)
        bands_code = generate_bands_walk_fj(_main_lists + _sky_lists,
                                            index_nibbles=cfg.BAND_NIBBLES,
                                            # M8 size: VPB_DIRECT (MAP_SIZE_CONFIG; off on E1M1 / E1M2)
                                            direct=bool(map_cfg(cfg, mapname).VPB_DIRECT))
        skybands = ""                          # the sky DATA bank dies with the plane bank

    # M13-prune (lines): count one-sided segs below every subtree; zero => the subtree can be
    # skipped by the main walk entirely (byte-exact -- it would emit nothing and touch nothing).
    # M13-2S rung 3a: two counts now -- `_walk_below` (segs the walk does ANY work for, the compile-
    # time prune) and `_solid_below` (one-sided segs only: zero => the subtree can only ATTRIBUTE
    # planes, so it is dead once `tsstop` and gets the runtime tsstop gate instead).
    lines_walk_below: dict = {}
    lines_solid_below: dict = {}
    lines_piece_below: dict = {}
    _live_planes = _thing_live if moving_things else (
        frozenset(_all_by_ss) if _do_things else frozenset())

    def _cnt(child, pred, memo, live):
        if child & NF_SUBSECTOR:
            _si0 = child & (NF_SUBSECTOR - 1)
            _ss = cmap.subsectors[_si0]
            if _si0 in live:
                return 1
            return sum(1 for _si in range(_ss.firstseg, _ss.firstseg + _ss.numsegs)
                       if pred(cmap.segs[_si]))
        _n = cmap.nodes[child]
        tot = _cnt(_n.left, pred, memo, live) + _cnt(_n.right, pred, memo, live)
        memo[child] = tot
        return tot
    import sys as _sys
    _old_rl = _sys.getrecursionlimit()
    _sys.setrecursionlimit(20000)
    _cnt(cmap.root, _seg_in_walk, lines_walk_below, _thing_live)
    _cnt(cmap.root, _seg_as_solid, lines_solid_below, _live_planes)
    # ⚠ WR-14: the piece count decides the gate's FLAVOUR (mode 2's compound test), not whether
    # a node is gated at all -- and a live leaf has already forced `lines_solid_below` non-zero,
    # which returns mode 0 before the flavour is asked. So the live override is dead here, and
    # passing it only inflated the count into the costlier mode for nodes that reach it another
    # way. This one asks the predicate and nothing else.
    _cnt(cmap.root, _seg_as_piece, lines_piece_below, frozenset())
    _sys.setrecursionlimit(_old_rl)

    def _lines_prune(child):
        if child & NF_SUBSECTOR:
            _si0 = child & (NF_SUBSECTOR - 1)
            # V4: a subsector whose segs are ALL pruned can still hold THINGS, and the oracle
            # projects them the moment the walk arrives there. Pruning it made fj miss every
            # sprite in an open, purely two-sided area -- at the tree viewpoint, most of them.
            # M14-a: keep the leaf whenever a thing could EVER stand in it, not merely when one
            # stands in it at emit time.
            if _si0 in _thing_live:
                return False
            _ss = cmap.subsectors[_si0]
            return not any(_seg_in_walk(cmap.segs[_si])
                           for _si in range(_ss.firstseg, _ss.firstseg + _ss.numsegs))
        return lines_walk_below.get(child, 1) == 0

    def _lines_plane_gate(node_i):
        """Node blocks whose subtree holds no one-sided seg: skippable at runtime. Returns the
        gate MODE: 0 = no gate; 1 = plain tsstop (subtree is light-only -- dead at
        claim-completion); 2 = the compound test tsbstop|(tsstop&fbspent) (CR-2026-08: the
        subtree holds PIECE-carrying marking segs, which the oracle keeps scanning after
        claim-completion until the face budget is spent -- the old plain-tsstop gate dropped
        their riser/lip pieces, the (1210,1187)/(1698,892) divergence class at node level)."""
        if lines_solid_below.get(node_i, 1) != 0:
            return 0
        return 2 if lines_piece_below.get(node_i, 0) else 1

    if _do_things:
        # M14-a: the guard runs on the SAME two callables `_bsp_as_code` is about to be handed, so
        # it checks what is really emitted rather than a restatement of it. It is O(tree) at emit.
        # ⚠ CR-2026-08 (WR-1): the runtime gate is checked against `_live_planes`, the set that
        # build can actually put a thing in -- see the note at `_cnt`. On a moving build the two
        # arguments are the same object and this is the M14-a guard unchanged.
        assert_thing_live_survives_prune(
            cmap, thing_live=_thing_live, prune=_lines_prune,
            plane_gate=_lines_plane_gate,
            plane_live=_live_planes, where=f"{mapname}: ")

    def _lines_descend_leaf(s):
        # the descend pre-walk's landing action: bake this subsector's viewz + band-bank pointer
        _m = _leaf_mover(s)
        if _m is not None:                 # M7 P2b: a mover leaf's eye follows the mover's state
            assert ascode, "a mover leaf's landing is written for the as-code band ids"

            def _vz_block(sv):
                _vzk = rm.view_z(rm._seg_sector(lds, sds, sv, cmap.segs[cmap.subsectors[s].firstseg]).floor_h)
                return [f"    hex.set 8, viewz, {_vzk & 0xFFFFFFFF}",
                        f"    hex.set w/4, vzcbase, "
                        f"{(lines_vz_classes[_vzk] * n_bank_keys * 2 - 4) & 0xFFFFFFFF}"]
            return _mover_dispatch(f"dvz{s}", _m, _vz_block)
        _sec = rm._seg_sector(lds, sds, secs, cmap.segs[cmap.subsectors[s].firstseg])
        _vz = rm.view_z(_sec.floor_h)
        if ascode:
            return [f"    hex.set 8, viewz, {_vz & 0xFFFFFFFF}",
                    # T1: the "-4" (pids are 1-based) folded INTO the baked base, so lines_pid_ids does not
                    # subtract it per call. Class 0 wraps to 0xFFFFFFFC; the downstream add is mod 2^32
                    # and pid >= 1, so the ids are identical.
                    f"    hex.set w/4, vzcbase, {(lines_vz_classes[_vz] * n_bank_keys * 2 - 4) & 0xFFFFFFFF}"]
        return [f"    hex.set 8, viewz, {_vz & 0xFFFFFFFF}",
                f"    hex.set w/4, vzbank, vpbank + "
                f"{lines_vz_classes[_vz] * n_bank_keys * 130}*dw"]

    # M13-W2S/WPX carried per-seg wall colour strips; the W1R tier bakes its colour into
    # `seg_lit` instead, so there is no strip bank at all.
    lines_wstrip_off, lines_wstrip_txt = {}, ""

    _cid = [0]
    xorby_blocks = {}                                        # M12pp: seg{si}_xorby blocks, emitted once each
    def subsector_action(s):
        ss = cmap.subsectors[s]
        cid = _cid[0]; _cid[0] += 1
        psec = rm._seg_sector(lds, sds, secs, cmap.segs[ss.firstseg])
        viewz_val = rm.view_z(psec.floor_h)
        out = []
        # V4 THINGS: this subsector's things, projected the moment the walk ARRIVES here --
        # before its own segs, so a thing standing in a room is in front of that room's walls.
        # Front-to-back arrival order is the whole occlusion test (see frame.thing_record_body).
        # `tstop` gates the xorby block, exactly as `tsstop` does for the two-sided claim: both
        # of the oracle's stop conditions (the budget spent, every column claimed) are monotone,
        # so once the leaf sets it no later thing can matter and none pays its SET+CLEAR.
        if _do_things and ss.numsegs:
            # M14.5: BAKED FIRST, THEN THE RUNTIME LIST -- the order both mirrors keep (§4b).
            # (M7 P6: a baked BARREL draws its state's view -- `_baked_barrel_site` below)
            # A static build has no runtime half and this is the whole thing pre-pass, exactly
            # as before; a moving build bakes only the things whose leaf no monster shares, so
            # at spawn a leaf runs one branch or the other and the order is wad order either way.
            for _ti, (_di, _t) in enumerate(things_by_ss.get(s, ())):
                _art = rm.sprite_art(sprite_wad, _t.type, spr_cache)
                _tsec = _thing_sector(rm, cmap, lds, sds, secs, _t)
                _tag = f"{s}_{_ti}"
                _tfields = [
                    ("sp_x", 8, (_t.x << 16) & 0xFFFFFFFF),
                    ("sp_y", 8, (_t.y << 16) & 0xFFFFFFFF),
                    ("sp_z", 8, ((_tsec.floor_h + _gd.spawn_dz(_t.type, _tsec.floor_h, _tsec.ceil_h) + _art[6]) << 16)
                     & 0xFFFFFFFF),                          # M8 C7: + a hanging thing's height above the floor
                    ("sp_left", 8, (_art[5] << 16) & 0xFFFFFFFF),
                    ("sp_w", 8, (_art[3] << 16) & 0xFFFFFFFF),
                    ("sp_hh", 8, (_art[4] << 16) & 0xFFFFFFFF),
                    # The EXACT min-SIZE reject: past this depth the sprite projects to
                    # fewer than its category's minimum rows, so the projection stops before
                    # its two lateral multiplies and its reciprocal. ⚠ NOT the analytic
                    # wph*PROJECTION//min_h -- the block-FP reciprocal moves the true boundary
                    # by up to a map unit, so `sprite_tz_min_size` scans for it (R6: the oracle
                    # rejects the identical set at its `h < min_h` test).
                    ("sp_tzmax", 8, rm.sprite_tz_min_size(
                        _art[4], MIN_SPRITE_H_MONSTER if _t.type in DRAW_ACTOR_TYPES
                        else MIN_SPRITE_H) & 0xFFFFFFFF),
                    # 25M-CAP: the RAISED bar's bound, scanned the same way; picked at
                    # runtime by degfl once the SOFT count fills (graduated acceptance)
                    *([("sp_tzmax2", 8, rm.sprite_tz_min_size(
                        _art[4], DEG_MINH2_MON if _t.type in DRAW_ACTOR_TYPES
                        else DEG_MINH2_SCENERY) & 0xFFFFFFFF)]),
                    # which budget this thing spends -- baked, because the category is a
                    # property of the thing type and never changes at runtime
                    ("sp_mon", 2, 1 if _t.type in DRAW_ACTOR_TYPES else 0),   # P11 (a): + the sign
                    ("sp_base", 4, spr_base[_t.type]),
                    # SPR-NEAR: the packed coarse-region base -- read only for SHORT
                    # buckets of FAR things (the thfar flag project_thing sets)
                    *([("sp_base2", 4, spr_ldbase[_t.type])] if DEG_SPR_NEAR_TZ else []),
                    ("sp_dw", 2, spr_dw[_t.type]),
                    ("sp_lt", 2, spr_cls[(rm.wall_lightnum(_tsec.light, 0), max(1, _art[4]))])]
                # ⚠ CR-2026-08 (TS-3/ST-7) — THE SCHEMA CHECK. These registers must each be
                # cleared by `sim.thing_pass` on a hybrid build (xor_by self-restores only from
                # zero), and the test that ties the two lists together used to hand-copy THIS
                # list -- so a field added here was invisible to it. Now the schema is one
                # constant, the emitter asserts it built from that schema, and the test reads
                # the same constant: a new field cannot be added without both noticing.
                assert [(n, w) for n, w, _v in _tfields] == [
                    p for p in THING_XORBY_FIELDS
                    if p[0] not in ("sp_tzmax2", "sp_base2")
                    or p[0] == "sp_tzmax2"
                    or (p[0] == "sp_base2" and DEG_SPR_NEAR_TZ)], (
                    "the thing xor_by block no longer matches THING_XORBY_FIELDS -- update the "
                    "schema (and sim.thing_pass's clears) together")
                # T4's L-inf far reject derives its bound from sp_tzmax at runtime as
                # (tz_map<<2) + (tz_map>>2) + 2 with tz_map = floor(tzmax). That over-approximates
                # sqrt(17)*tzmax only when 0.127*tzmax > the truncation slop -- true for
                # tzmax >= 18 map units. E1M1's smallest baked tzmax is 266; this guard is for
                # M4's other maps, where a tiny sprite category could break the margin SILENTLY
                # (a wrongly rejected thing is missing pixels, not a crash).
                _tzmax_fixed = dict((n, v) for n, w, v in _tfields)["sp_tzmax"]
                _tz_map = _tzmax_fixed >> 16
                assert (_tz_map << 2) + (_tz_map >> 2) + 2 >= math.ceil(math.sqrt(17) * (_tz_map + 1)) + 1, (
                    f"T4 far-reject margin broken: tzmax={_tz_map} map units is too small for the "
                    f"4.25x+2 bound. Widen the margin in projection.fj's L-inf reject or reject "
                    f"this sprite category at emit time.")
                # P12 (T5): ... and inside the TIGHT far bound thing_leaf_b's body (no aim hook) rejects at, exactly
                from doomfj.things import tight_far_bound_ok as _tfb
                _tzmax2 = dict((n, v) for n, w, v in _tfields).get("sp_tzmax2", 0)
                assert _tfb(_tzmax_fixed, _art[5], _art[3], cfg.SPR_REACH) and _tzmax2 <= _tzmax_fixed, (
                    f"P12: baked thing type {_t.type} outside project_thing's tight far bound -- raise Config.SPR_REACH")
                # M8: a baked thing standing in an animated light sector -- its block once per light state
                _tl_ = _leaf_light(s)
                assert _tl_ is None or _tsec == secs[_tl_], ("M8: a baked thing's sector is not its leaf's", _tag)
                if _bar and _t.type == BARREL_TYPE:
                    assert _tl_ is None, f"M8: baked barrel {_tag} stands in animated light sector {_tl_}"
                    # M7 P6+P7: a baked barrel is hidden by its STATE here (bar_st 0); the vanishable slot its type
                    # has in every tier stays, kept equal to `bar_st != 0` by the phase (barrelcode.phase_lines'
                    # barrel_vis) -- package A's thvis layout reads it so
                    assert _di in _vis_slots, "M7 P6: a baked barrel has its type's thvis slot (A's layout)"
                    # M7 P6 (docs/gp-p67-interface.md 5): a baked BARREL draws its STATE's view -- a jump on its
                    # state into one xor_by block per state (S_BAR1's is the block above, the map's barrel as
                    # today; the others the anim bank's lump rows, monstercode.barrel_view_rows), removed: nothing;
                    # standing, it records the aim window (thing_leaf_bb)
                    out += _baked_barrel_site(cid, _ti, _tag, _t, _tfields, _tsec, xorby_blocks)
                    continue
                if _tl_ is None:
                    xorby_blocks[f"T{_tag}"] = _seg_xorby_block(f"thing{_tag}_consts", _tfields)
                    _tcall = f"    stl.fcall thing{_tag}_consts, xb_ret"
                else:
                    assert _ANIM, "M8: a light state's class needs the two-byte light class (sp_lt_hi)"
                    _tblk, _tcall = light_thing_blocks(f"thing{_tag}_consts", _lcell[_tl_], [
                        light_class_fields(_tfields, spr_cls[(rm.wall_lightnum(_sv[_tl_].light, 0), max(1, _art[4]))])
                        for _sv in _lsecs[_tl_]])
                    xorby_blocks[f"T{_tag}"] = _tblk
                out += [
                    # M14.5 §3.3: read-many, write-rarely, and the index is a COMPILE-TIME
                    # constant here -- so this is a fixed-address 1-nibble test, not a pointer
                    # build. A picked-up medikit costs exactly this test and skips its
                    # projection; a thing that cannot vanish emits nothing at all.
                    *([f"    hex.if0 1, thvis + {_vis_slots[_di]}*2*dw, "
                       f"ss{cid}_thing{_ti}_skip"] if _di in _vis_slots else []),
                    f"    hex.if0 1, tstop, ss{cid}_thing{_ti}_do",
                    f"    ;ss{cid}_thing{_ti}_skip",
                    f"  ss{cid}_thing{_ti}_do:"] + [
                        _tcall,
                        f"    stl.fcall {_baked_leaf}, thing_ret",
                        _tcall,
                        f"  ss{cid}_thing{_ti}_skip:"]
        if _do_things and ss.numsegs and moving_things:
            # M14-e: the leaf no longer knows which things are its own -- `bind_things` decided
            # that this frame from the wire's positions. Two lines, and the shared `thing_pass`
            # walks this leaf's list; `tstop` is re-tested per thing inside it, exactly as the
            # baked call sites gate themselves individually below.
            # ⚠ the leaf's FLOOR and LIGHT-ROW BASE go with it, as baked constants. Both are
            # properties of this subsector and fixed at level load, so reading them from tables
            # inside thing_load meant three `read_entry_packed`s PER THING for values constant
            # across the whole leaf -- 23,569 of thing_load's measured 69,503 ops.
            _m_fl = _leaf_mover(s)
            _l_lt = _leaf_light(s)                     # M8: an animated light's leaf takes its base from the state
            _ltb = _MT_LTB[rm.wall_lightnum(psec.light, 0)]
            # P13: the leaf's registers keep a ZERO INVARIANT between leaves -- the baked constants are XORed in
            # here and back out after the call (as the BSP partition blocks' constants are), where each was a
            # `hex.set`: a cold zeroing dispatch per nibble in code every visited leaf runs once (16 a leaf).
            # `cur_ss` only the index-order pass reads (sim.thing_pass); the game tier's depth pass reads
            # `cur_ssp`, so it sets no cur_ss at all. A mover leaf's floor comes from a runtime dispatch, so it
            # is cleared with hex.zero after the call instead of xored out.
            out += [*([] if _depth_pass else [f"    hex.set w/4, cur_ss, {s}"]),
                    f"    hex.xor_by w/4, cur_ssp, sshead + {s}*dw",
                    *([f"    hex.xor_by 4, ss_flr, {psec.floor_h & 0xFFFF}"] if _m_fl is None else
                      _mover_dispatch(f"sfl{cid}", _m_fl, lambda sv: [
                          f"    hex.xor_by 4, ss_flr, "
                          f"{rm._seg_sector(lds, sds, sv, cmap.segs[ss.firstseg]).floor_h & 0xFFFF}"])),
                    *([f"    hex.xor_by 4, ss_ltb, {_ltb}"] if _l_lt is None else
                      _cell_dispatch(f"slt{cid}", _lcell[_l_lt], _lsecs[_l_lt], lambda sv: [
                          f"    hex.xor_by 4, ss_ltb, "
                          f"{_MT_LTB[rm.wall_lightnum(rm._seg_sector(lds, sds, sv, cmap.segs[ss.firstseg]).light, 0)]}"])),
                    "    stl.fcall thing_pass_leaf, tp_ret",
                    f"    hex.xor_by w/4, cur_ssp, sshead + {s}*dw",
                    *([f"    hex.xor_by 4, ss_flr, {psec.floor_h & 0xFFFF}"] if _m_fl is None else
                      ["    hex.zero 4, ss_flr"]),
                    *([f"    hex.xor_by 4, ss_ltb, {_ltb}"] if _l_lt is None else ["    hex.zero 4, ss_ltb"])]
        for si in range(ss.firstseg, ss.firstseg + ss.numsegs):
            seg = cmap.segs[si]
            ld = lds[seg.linedef]
            # STAGE B: a door seg emits its marking body AND its solid body, gated on door state.
            _dual = _seg_dual(seg)
            _mark0 = len(out)
            if ld.back != -1 and not _seg_as_solid(seg):
                # M13-2S rung 2 (measured under the retired `tsprobe` mode): walk the DRAWABLE
                # two-sided segs through the
                # cheap cull only -- GEOM block + pass 1, no emit. This prices the one thing that
                # decides whether any two-sided emit design can fit the ops ceiling: what it
                # costs merely to VISIT 1284 segs instead of 432. A two-sided seg whose sectors
                # share BOTH ceiling and floor can never draw (773 of E1M1's 1482) and is
                # excluded, exactly as the real implementation will exclude it via a baked flag.
                # M13-2S rung 3a (retired `tsmark` mode): the same probe, but with the cull the PLANE
                # attribution actually needs. "Can never draw a WALL" (rung 2) is too strong for
                # planes: it drops the boundary between two sectors of equal heights but
                # different flats/lights, which is precisely where the near floor changes
                # surface -- measured at spawn, rung 2's cull left 3 flats claiming the near
                # floor, this one leaves exactly 1. It is DOOM's R_AddLine/R_StoreWallRange
                # markfloor/markceiling test: skip only when BOTH band-bank keys
                # (height, light, flat) are equal on the two sides, in which case attributing
                # the plane to the back sector renders identically anyway.
                if not _seg_marks(seg) or "pnearwalk" in ablate:
                    continue                     # the compile-time cull (see _seg_marks)
                _v1x, _v1y = verts[seg.v1]
                _v2x, _v2y = verts[seg.v2]
                _sa, _sb, _sc = seg_affine_coeffs(seg, verts)
                _ablk, _acall = _door_blocks(
                    si, seg, f"seg{si}_attrib_consts",
                    lambda sv, _sg=seg: [
                        ("seg_v1x", 8, (_v1x << 16) & 0xFFFFFFFF),
                        ("seg_v1y", 8, (_v1y << 16) & 0xFFFFFFFF),
                        ("seg_v2x", 8, (_v2x << 16) & 0xFFFFFFFF),
                        ("seg_v2y", 8, (_v2y << 16) & 0xFFFFFFFF),
                        ("seg_a", 8, _sa), ("seg_b", 8, _sb), ("seg_c", 8, _sc),
                        ("seg_pid", cfg.PID_BYTES * 2,
                         lines_pid[_plane_keys(rm._seg_sector(lds, sds, sv, _sg))])])
                xorby_blocks[si] = _ablk
                # V3: a SECOND block, emitted only for boundaries that actually carry a step
                # face (709 of E1M1's marking two-sided segs). `seg_fmask` is 0 for the rest,
                # which is what the leaf tests -- so a face-less boundary pays one 2-nibble
                # if0 and nothing else, and never pays this block's SET+CLEAR at all.
                # V5-DROP: per-side piece MODES (0 none / 1 riser / 2 lip) from the
                # SSOT -- drop-offs and level flat/light changes now carry a 1-row lip
                # piece so the far surface's region paints beyond the edge.
                # M2-R3: the modes are ORed over the door's states, because WHETHER the
                # block exists is compile-time while WHICH face it draws (`seg_fmask`) is
                # a per-state constant. A door that carries a riser only part-way open
                # still needs its block baked at every state.
                _um, _lm = _seg_piece_modes(seg)
                _tsq = list(_acall)
                _tsu = list(_acall)
                # ⚠ ONLY the `steps` half of this test was a constant. Deleting the
                # whole condition emitted the face block for EVERY marking seg
                # instead of the 709 that carry a face -- +27,397 chars, caught by
                # the emission baseline and by nothing else.
                if _um or _lm:
                    def _face_fields(sv, _sg=seg, _ld=ld):
                        f_ = rm._seg_sector(lds, sds, sv, _sg)
                        b_ = sv[sds[_ld.back if _sg.side == 0 else _ld.front].sector]
                        u_, l_ = rm.v5_side_modes(f_, b_, _has_sky)
                        ln_ = rm.wall_lightnum(f_.light, 0)
                        return [
                            ("seg_segangle", 8, _sg.angle),
                            ("seg_fmask", 2, u_ | (l_ << 4)),
                            ("seg_uh1", 4, f_.ceil_h & 0xFFFF),
                            ("seg_uh2", 4, b_.ceil_h & 0xFFFF),
                            ("seg_lh1", 4, b_.floor_h & 0xFFFF),
                            ("seg_lh2", 4, f_.floor_h & 0xFFFF),
                            ("seg_ucls", 2, step_cls.get(
                                (ln_, max(1, f_.ceil_h - b_.ceil_h)), 0) if u_ else 0),
                            ("seg_lcls", 2, step_cls.get(
                                (ln_, max(1, b_.floor_h - f_.floor_h)), 0) if l_ else 0),
                            # V5: the boundary's BACK pair id -- the plane region behind a
                            # stored piece re-derives its band lists from this
                            *([("seg_bpid", cfg.PID_BYTES * 2, lines_pid[_plane_keys(b_)])]
                              if stack_flag else [])]
                    _fblk, _fcall = _door_blocks(si, seg, f"seg{si}_face_consts",
                                                 _face_fields)
                    xorby_blocks[si] = xorby_blocks[si] + _fblk
                    _tsq += _fcall
                    _tsu += _fcall
                # V5-DROP-P2: LIGHT-ONLY marking segs (no pieces possible) stop at
                # claim-completion via tsstop; piece-carrying segs call unconditionally
                # and stop on the leaf's wall-drawn `full` entry test instead.
                # ... piece segs still respect the BUDGET latch (tsbstop), and (SMUDGE
                # FIX part 2) the IDLE stop: claim-complete (tsstop) AND face budget
                # spent (fbspent) means the seg provably writes nothing -- skip it.
                # Mirrors the oracle's piece-seg idle stop exactly.
                if not (_um or _lm):
                    out += [f"    hex.if0 1, tsstop, ss{cid}_seg{si}_mark",
                            f"    ;ss{cid}_seg{si}_marked"]
                else:
                    out += [f"    hex.if1 1, tsbstop, ss{cid}_seg{si}_marked",
                            f"    hex.if0 1, tsstop, ss{cid}_seg{si}_mark",
                            f"    hex.if0 1, fbspent, ss{cid}_seg{si}_mark",
                            f"    ;ss{cid}_seg{si}_marked"]
                out += [f"  ss{cid}_seg{si}_mark:",
                        *_tsq,
                        "    stl.fcall seg_pass1_ts_leaf, seg_ret",
                        *_tsu,
                        f"  ss{cid}_seg{si}_marked:"]
                _mark1 = len(out)          # ...otherwise fall through and emit the solid body too
                # A DUAL (door) seg falls THROUGH to the solid body below; every other
                # two-sided seg ends here.
                # ⚠ ORDER IS LOAD-BEARING. This `continue` must come AFTER the marking
                # body, never before it: putting the fall-through in front silently
                # emitted ZERO door gates, and the build still succeeded.
                # The M13-2S `tsprobe`/`tsmark` measurement arm used to sit here. It had
                # been unreachable since rung 3a (a078491) -- the marking body above
                # always ended the seg -- so neither ablation can have run since, and
                # restructuring for dual segs would have made it emit the probe body ON
                # TOP OF the marking body rather than instead of it, which is not what it
                # claimed to price. Its numbers are banked in docs/handoff-m13-2s.md
                # (+4.1M for the walk, rung 3a at 31.0M worst); the modes are retired.
                if not _dual:
                    continue
            v1x, v1y = verts[seg.v1]
            v2x, v2y = verts[seg.v2]
            ssec = rm._seg_sector(lds, sds, secs, seg)
            tb, th, tw = seg_texinfo.get(si, (0, 1, 1))
            sa, sb, sc = seg_affine_coeffs(seg, verts)
            # M13-splitxb: GEOM block (part 1's cull inputs) vs REST block (part 2 only) --
            # 375 of 432 walked segs stop in part 1, never paying the rest block's SET+CLEAR.
            gfields = [("seg_v1x", 8, (v1x << 16) & 0xFFFFFFFF), ("seg_v1y", 8, (v1y << 16) & 0xFFFFFFFF),
                       ("seg_v2x", 8, (v2x << 16) & 0xFFFFFFFF), ("seg_v2y", 8, (v2y << 16) & 0xFFFFFFFF),
                       ("seg_a", 8, sa), ("seg_b", 8, sb), ("seg_c", 8, sc)]
            def rfields(sv, _sg=seg, _si=si, _tb=None):
                # M8: `_tb` -- a switch seg's used tone (seg_texinfo_on); None its own (`tb`)
                tb_ = tb if _tb is None else _tb
                ssec = rm._seg_sector(lds, sds, sv, _sg)
                ckey, fkey = _plane_keys(ssec)
                return [("seg_segangle", 8, _sg.angle),
                       *([]),
                       ("ceilfix", 8, (ssec.ceil_h << 16) & 0xFFFFFFFF),
                       ("floorfix", 8, (ssec.floor_h << 16) & 0xFFFFFFFF),
                       ("seg_lit", 2, wlit(ssec.light, combined[tb_],
                                           flat_wall=tb_ in w1r_flat_tb)),
                       # W1R-2C: the SECOND colour byte -- the canvas's second texel
                       # (combined[tb+1] at the 2-texel W1R tier) through the same bake.
                       # W1R-FLAT: the per-seg stay-flat flag (texture-less only;
                       # sky walls pattern like any other since CR-2026-08).
                       *([("seg_lit2", 2, wlit(ssec.light, combined[tb_ + 1],
                                               flat_wall=tb_ in w1r_flat_tb)),
                          ("seg_w1rf", 1, 1 if tb_ in w1r_flat_tb else 0)]
                         if w1r_flag else []),
                       # 25M-CAP SLIVER: the UNbrightened flat tone. seg_lit carries the
                       # W1R_BASE_BRIGHTEN headroom (R44) so the pattern can darken from it;
                       # a sliver drawn flat must use the true W1-tone the oracle draws.
                       *([("seg_litf", 2, wlit(ssec.light, combined[tb_], flat_wall=True))]
                         if w1r_flag else []),
                       # M13-2S rung 3a: the emit half derives both list addresses from the
                       # column's plane-pair id, so ONE 2-nibble bake replaces the two offsets
                       # (and the same byte is what this seg writes when it claims a column).
                       *([("seg_pid", cfg.PID_BYTES * 2, lines_pid[(ckey, fkey)])])]
            # M2-R3: only the RENDER block moves with a door -- the geom block is vertices and
            # affine coefficients, which a ceiling cannot change. So a door's own wall pays one
            # switch dispatch, not two, and its pass-1 cull is untouched.
            if si in seg_texinfo_on:
                # M8 (doomfj.switches): a switch seg's render constants per switch state -- its own tone, its used one
                # -- behind the one-nibble state switch on its cell (`lvdone` / `swpr`), as a door seg's per door state
                _rblk, _rcall = _switch_seg_blocks(si, seg, f"seg{si}_render_consts", rfields,
                                                   _sw_cell[seg.linedef], seg_texinfo_on[si][0])
            else:
                _rblk, _rcall = _door_blocks(si, seg, f"seg{si}_render_consts", rfields)
            xorby_blocks[si] = (xorby_blocks.get(si, []) if _dual else []) + (
                _seg_xorby_block(f"seg{si}_geom_consts", gfields) + _rblk)
            # ss{cid}_seg{si}_unseen: keyed by the per-EMISSION counter (cid): _bsp_as_code emits each
            # leaf's action once per parent branch, so seg-index labels would collide (R6m).
            _shk = _shot_k.get(seg.linedef)        # M8 C3: a GR 46 line records into the aim window (shotcode)
            # M8 (doomfj.scrollcode): a scrolling line's seg slides wnoff around its pass 2
            out += solid_seg_call_lines(si, cid, _rcall,
                                        _scrollcode.pass2_lines(_scrollcode.seg_scrolls(seg, _scroll_lds)), _shk)
            if _dual:
                # [gate] marking body  ;done | solid: solid body | done:
                # `hex.if0` on the door's own state cell: state 0 IS shut, so shut takes the SOLID
                # arm (the closed line is a wall) and every open state takes the marking arm.
                _dc = _seg_dual_cell(seg)                  # M7 P2b: a door's or a mover's (M8: one of two)
                _gl = dual_gate_lines(_dc, f"ss{cid}_seg{si}_open", f"ss{cid}_seg{si}_solid")
                out[_mark0:_mark0] = _gl
                _mark1 += len(_gl) - 1
                out.insert(_mark1 + 1, f"    ;ss{cid}_seg{si}_dualend")
                out.insert(_mark1 + 2, f"  ss{cid}_seg{si}_solid:")
                out.append(f"  ss{cid}_seg{si}_dualend:")
        if out:
            out = ([f"    hex.if0 1, full, ss{cid}_visit", f"    ;ss{cid}_occluded", f"  ss{cid}_visit:"]
                   + out + [f"  ss{cid}_occluded:"])
        return out

    # M13-15M: the BBOX WEDGE CULL. Gate boxes come from the SSOT (bbox_gate_boxes); the gate
    # decides which marking segs spend PNEAR budget, so both sides must agree on the gated set to
    # the node -- the oracle's half (reference_model.render_wall_frame) computes the SAME set.
    # M14-a: that set was "subtrees holding a thing AT SPAWN", which inflates exactly the boxes the
    # spawn layout happens to need. A thing that walks into an un-inflated subtree loses its
    # off-wedge columns silently, so the inflation now follows `thing_live_subsectors` -- every
    # subtree a thing could ever enter.
    bbox_gate: dict = {}
    bbox_gate = bbox_gate_boxes(cmap, thing_subsectors=_thing_live_gate)

    def _bbox_gate_lines(i, ret_reg):
        box = bbox_gate.get(i)
        if box is None:
            return None
        _t, _b, _l, _r = box
        M32 = 0xFFFFFFFF
        stage = [f"    hex.xor_by 8, bbcl, {(_l << 16) & M32}",
                 f"    hex.xor_by 8, bbcb, {(_b << 16) & M32}",
                 f"    hex.xor_by 8, bbcr, {(_r << 16) & M32}",
                 f"    hex.xor_by 8, bbct, {(_t << 16) & M32}"]
        return (stage + ["    stl.fcall bbgate_leaf, bbtret"] + stage
                + [f"    hex.if0 1, bbvis, bbmiss{i}",
                   f"    ;bbgo{i}",
                   f"  bbmiss{i}:",
                   f"    stl.fret {ret_reg}",
                   f"  bbgo{i}:"])

    bsp = _bsp_as_code(_pfx(mapname), cmap, done_label="bsp_done", subsector_action=subsector_action,
                       full_abort_label="full",                              # M13pG1
                       # inline_side=True measured +0.42M on E1M1 (code bloat beats the
                       # fcall savings -- the layout tax again); kept available, OFF.
                       prune=_lines_prune, inline_side=False,
                       plane_gate=_lines_plane_gate if (lines and plane_near) else None,
                       plane_gate_label="tsstop",
                       extra_gate=_bbox_gate_lines if bbox_gate else None)
    # M8 (E1M9's dark sector): on a map whose sectors light the weapon with several colormap rows, the view's leaf sets
    # the row the weapon is drawn with (hudcode.weapon_row_lines; nothing on a one-row map, the text as before). An
    # animated light sector must keep its row through its states (the row is the leaf's, baked): refused otherwise.
    if _hud is not None:
        from doomfj.hud import psprite_light_row as _pslr
        for _th in _lth:
            assert {_pslr(rm, v) for v in _th.levels} == {_pslr(rm, secs[_th.sector].light)}, (
                f"{mapname}: light sector {_th.sector}'s states light the weapon with other colormap rows -- the "
                "weapon's row is baked per leaf (hudcode.weapon_row_lines)")
    from doomfj.hudcode import weapon_row_lines as _wrl
    from doomfj.mapcompiler import seg_sector_index as _ssi
    bsp += _bsp_descend_code(_pfx(mapname), cmap, lambda s: _wrl(_hud, _ssi(
        lds, sds, cmap.segs[cmap.subsectors[s].firstseg])) + list(_lines_descend_leaf(s)), done_label="dsc_done")
    xorby = [ln for blk in xorby_blocks.values() for ln in blk]   # the shared per-seg xorby blocks (once)

    if collide:
        assert player_sim and lines, "collide=True rides player_sim on the lines tier"
        # local import: doomfj.collision needs wall_renderer's _int_part_lines, so importing it at
        # module level would close a cycle (the seg_affine_coeffs precedent in mapcompiler)
        from doomfj.collision import (cell_lists, collision_cells_fj, line_rows,
                                      move_with_collision_lines, COLLISION_STATE_DECLS)
        # M7 P1.2: the player's collision CELLS (docs/gp-collision-cells.md). M2-R4: a door's
        # lines bake their opening at the door's OPEN height, and their line stubs read the door's
        # `dstate` against its pass state -- shut, the line refuses like a wall.
        _crows = line_rows(lds, verts, secs, sds, ML_BLOCKING, secs_open=_dsecs_open,
                           door_line_ids={li for lis in _door_lines.values() for li in lis})
        _cdoors: dict = {}                         # a line between two doors lists both
        for si, lis in sorted(_door_lines.items()):
            for li in lis:
                _cdoors.setdefault(li, []).append((_dslot[si], pass_state(secs, lds, sds, si)))
        # M7 P2b: the mover lines take their opening floor from their mover's state (M8 F1.3: through the cell it
        # depends on -- collision.mover_line_states; E1M1's lines each read their one mover)
        from doomfj.collision import mover_line_states
        _cmovers = dict(mover_line_states(lds, sds, _msecs, _mcell, max))
        _clists, _cthings = cell_lists(_crows, PLAYER_RADIUS), None
        if _LOOT:   # M7 P6: the static blockers (barrels by bar_solid, the solid decorations) in the PLAYER's cells
            _clists, _cthings = _lootcode.player_cell_things(_p31["world"], _clists)
        _collide_cells, _croot = collision_cells_fj(_pfx(mapname), _crows, _clists,
                                                    doors=_cdoors, movers=_cmovers, things=_cthings,
                                                    thing_test=_lootcode.THING_TEST16 if _LOOT else None)
        # M7 P6+P7 (doomfj.lootcode, package B): the player's side -- the pickups (the card is one item of them: they
        # replace P2a.1's card_pickup_lines), the gives, pb_mon, nukage, the tic's latch / pre / post / use guard; the
        # hooks into package C (barrelcode): a taken runtime pickup's unlink, a taken drop's drop_take<k>
        _loot = None
        if _LOOT:
            from doomfj import barrelcode as _barrelcode
            assert _chase and _bar, "M7 P6: the 'full' player needs the chase slots' rows and package C's barrels"
            _loot = _lootcode.loot_parts(
                _p31["world"], rm=rm, map_wad=map_wad, mapname=mapname, sprite_wad=sprite_wad,
                mon_rt=[t_ for t_, _r in _chase["slots_rt"]], cell_root=_croot,
                rt_unlink=lambda t_, _leaf: _barrelcode.rt_unlink_lines(t_),
                drop_take=lambda k_: [f"    stl.fcall drop_take{k_}, drt_ret"],
                # M7 P8a (package K): a corpse slides away from its drop -- the pickup reads the drop's own row
                **({"drop_rt": [_bar["drop_first"] + k_ for k_ in range(_bar["ndrop"])]} if _KNOCK else {}),
                **({"stats": True} if _STATS else {}),      # P10: the items counted, the secrets checked
                **({"thss_cold": True} if _thss_cold else {}),     # M8 wave 1: pk_drop re-arms (THSS_COLD)
                **({"plasma": True} if _PLASMA else {}))    # M8 C6: the rifle's give, the cells' switch
            assert _loot["slots"] == _loot_slots and _loot["extra_vis"] == _LOOT_EXTRA_VIS
            from doomfj.build import LOOT_PERSIST as _LOOT_PERSIST
            assert set(_loot["persist"]) <= set(_LOOT_PERSIST), "M7 P6: build.LOOT_PERSIST lacks lootcode's cells"
        # M7 P2a.1: the blue card's pickup at every tried candidate, and the walk-over triggers
        # after an accepted one -- where there are doors (pcard, dreq, wfired) and the card has a
        # vanish slot (it is drawable and the build keeps flags)
        _card_pick = None
        _card_di = [di for di, t in enumerate(_drawable) if t.type == 5] if _do_things else []
        if _dst_tbl and len(_card_di) == 1 and _card_di[0] in _vis_slots:
            from doomfj.combat import ITEM_RADIUS as _IR, PLAYER_R as _PR, REACH_DOWN as _RD, REACH_UP as _RU
            from doomfj.mapcompiler import seg_sector as _seg_sector
            _ct = _drawable[_card_di[0]]
            _cleaf = cmap.subsectors[rm.point_in_subsector(cmap, _ct.x, _ct.y)]
            _cz = _seg_sector(lds, sds, secs, cmap.segs[_cleaf.firstseg]).floor_h
            _cslot = "thvis + %d*2*dw" % _vis_slots[_card_di[0]]

            def _card_pick(tag, _ct=_ct, _cz=_cz, _cslot=_cslot):
                return card_pickup_lines(tag, (_ct.x, _ct.y), _cslot, _cz - _RU, _cz + _RD, _IR + _PR)
        def _after_accept(wo="wo", lw="lw", tp=None):
            """the walk-over lines an accepted player move runs (`move_with_collision_lines(after_accept=)`); M7 P8a:
            the knock move's copy (doomfj.knockcode.ptry_lines) with its own labels. M8 F1.3: then the W1 floor
            lines (labels `<lw>f<k>`; none on E1M1). M8 L4: the WR teleports LAST (they move him; `tp` the knock
            copy's prefix -- it restarts the knock loop at the destination)"""
            return ((walkover_lines(_walk_trig, sorted(_dst_tbl), PLAYER_RADIUS >> 16, prefix=wo)
                     if _walk_trig else [])
                    + (_doorcode.repeat_walk_lines(_door_repeats, sorted(_dst_tbl), PLAYER_RADIUS >> 16,
                                                   prefix=wo + "r") if _door_repeats else [])
                    + (lift_walk_lines(lift_walk_triggers(secs, lds, sds, map_wad.vertexes(mapname)),
                                       sorted(_lift_st), PLAYER_RADIUS >> 16, prefix=lw)
                       if _movers_on else [])
                    + (floor_walk_lines(_floor_groups, _movers.floor_walk_triggers(
                        lds, map_wad.vertexes(mapname), _floor_groups), PLAYER_RADIUS >> 16, prefix=lw + "f")
                       if _movers_on else [])
                    # M8 C9: the W1 exit (52; doomfj.exitcode) -- before the teleports, as the model's _walkover
                    + _exitcode.walk_lines(_EXIT_WALK, PLAYER_RADIUS >> 16, _EXIT_FIRE, prefix=(wo + "x"))
                    + (_teleportcode.player_lines(_TELE, prefix=tp or "tpw", knock_cells=_KNOCK, knock_ctx=bool(tp))
                       if _TELE else []))
        _collide_block = ([";simcollide_skip", "simcollide:"]
                          + move_with_collision_lines(
                              _croot, _pfx(mapname), radius=PLAYER_RADIUS,
                              height=PLAYER_HEIGHT >> 16, maxstep=MAX_STEP >> 16,
                              pickup=_loot["pickup"] if _loot else _card_pick,
                              block=_loot["block"] if _loot else None,      # M7 P6: pb_mon
                              skip_still=bool(_loot),                       # M7 P6: the model's still candidate
                              after_accept=_after_accept())
                          + ["    ;simmv_done", "simcollide_skip:"])
        _collide_decls = list(COLLISION_STATE_DECLS)
        # the SEED descent: the same point-location query the eye's pre-walk runs, at a CANDIDATE
        # position, tagged so it gets its own labels while sharing the partition blocks
        _collide_descend = _bsp_descend_code(
            _pfx(mapname), cmap,
            # M2-R4: the candidate position's seed ceiling comes from the OPEN map. A door's own
            # subsectors would otherwise seed the SHUT ceiling (== its floor), so `cp_ceil -
            # cp_floor` is zero and the player can never stand in a doorway however open the door
            # is -- while the door's LINE is what actually decides whether they get in.
            lambda s: ([f"    hex.set 8, cp_seedf, "
                        f"{rm._seg_sector(lds, sds, _dsecs_open, cmap.segs[cmap.subsectors[s].firstseg]).floor_h & 0xFFFFFFFF}",
                        f"    hex.set 8, cp_seedc, "
                        f"{rm._seg_sector(lds, sds, _dsecs_open, cmap.segs[cmap.subsectors[s].firstseg]).ceil_h & 0xFFFFFFFF}"]
                       if _leaf_mover(s) is None else
                       # M7 P2b: a mover leaf seeds from its mover's state (its floor decides the
                       # step test at every height -- the doors' open-map shortcut does not apply)
                       _mover_dispatch(f"cse{s}", _leaf_mover(s), lambda sv: [
                           f"    hex.set 8, cp_seedf, "
                           f"{rm._seg_sector(lds, sds, sv, cmap.segs[cmap.subsectors[s].firstseg]).floor_h & 0xFFFFFFFF}",
                           f"    hex.set 8, cp_seedc, "
                           f"{rm._seg_sector(lds, sds, sv, cmap.segs[cmap.subsectors[s].firstseg]).ceil_h & 0xFFFFFFFF}"])),
            # M4-R1: MAP-PREFIXED. Every other label this descent emits is already keyed on
            # `pfx` (+ `tag`); this one was the lone global, so two maps would both define it --
            # one of exactly the two collisions the R1 label gate found (m4_r1_labels.py). The
            # body is `stl.fret cs_ret` and `cs_ret` stays SHARED, so this costs one 2-line
            # block per map and nothing else.
            done_label=f"{_pfx(mapname)}_cs_seeded", tag="cs")
        _collide_descend += (BSn + _pfx(mapname) + "_cs_seeded:" + BSn
                             + "    stl.fret cs_ret" + BSn)
        # M7 P3.2b: the MONSTERS' move -- their cells (the player's construction, radius 30, ML_BLOCKMONSTERS, the
        # drop-off, the static blockers), the seed through ptloc_walk, and the shared leaves (monstermove)
        if _chase:
            from doomfj.collision import monster_cells_fj
            from doomfj.monstermove import (chase_leaf_lines, monster_seed_fj, move_leaf_lines, ncd_leaf_lines,
                                            things_leaf_lines, walk_leaf_lines)
            from doomfj.monsterdecide import decide_leaves as _decide_leaves
            from doomfj.world import CHASE_DEADZONE, DROPOFF_MAX, NEWCHASEDIR_MAX_TRIES, STEP_UP
            _mcells, _mroot = monster_cells_fj(
                _pfx(mapname), lds, verts, secs, sds, secs_open=_dsecs_open,
                door_line_ids={li for lis in _door_lines.values() for li in lis}, doors=_cdoors,
                msecs=_msecs, mcell=_mcell, ml_blocking=ML_BLOCKING, ml_blockmonsters=_gd.ML_BLOCKMONSTERS,
                things=_chase["static_things"])
            _mon_move = BSn.join(
                ["    ;mm_block_end", _mcells]
                + monster_seed_fj(cmap, lds, sds, _dsecs_open, _msecs, _mcell)
                + things_leaf_lines(_chase["slots_rt"], solid=_chase["solid"],   # M7 P4.2a: mon_solid
                                    hurt=bool(_chase.get("hurt")),                # M7 P5: a dead player blocks nothing
                                    window=_mm_window(mapname, verts))           # E1M6 v2: the windowed thing test
                # M8 L4: P_TeleportMove's stomp test (tp_stomp, jumping over itself)
                + (_teleportcode.stomp_leaf_lines(_chase["slots_rt"], hurt=bool(_chase.get("hurt")), knock=_KNOCK,
                                                  sn=_SN)
                   if _TELE else [])
                + move_leaf_lines(root=_mroot, lift_trigs=[(_lift_slot[t_[0]],) + tuple(t_[1:])
                                                           for t_ in _chase["lift_walk"]],
                                  door_boxes=[(_dslot[si_], b_) for si_, b_ in _chase["mon_door_boxes"]],
                                  dropmax=DROPOFF_MAX, stepup=STEP_UP, height=_chase["height"],
                                  **({"teleport": _teleportcode.monster_lines(
                                      _TELE, prefix="tpm", **({"soul": "walk"} if _SOUL else {}))}   # M8 soultele
                                     if _TELE else {}),
                                  list_bits=_LIST_BITS,                   # M8 F1.5: the relink's twins
                                  **({"r0": _chase["r0"]} if _chase.get("r0", 20) != 20 else {}),   # M8 C8
                                  **({"soul": True} if _SOUL else {}))       # M8 C8: a soul's float
                + ncd_leaf_lines(deadzone=CHASE_DEADZONE, max_tries=NEWCHASEDIR_MAX_TRIES,
                                 **({"fight": True} if _FIGHT else {}))    # M7 P8a I: toward the target
                + walk_leaf_lines(max_tries=NEWCHASEDIR_MAX_TRIES) + chase_leaf_lines()
                # M7 P3.2c: the decisions, the attack actions and the near LOS (monsterdecide, monstersight)
                + ((_decide_leaves(justhit=bool(_p31.get("justhit")),
                                   full=bool(_chase.get("hurt")),       # M7 P5: md_attack APPLIES its draws
                                   **({"knock": True} if _KNOCK else {}),   # M7 P8a: the attacker inflicts
                                   **({"fight": True} if _FIGHT else {}),   # M7 P8a I: the TARGET's
                                   # M8 C8: the Baron's attack (A_BruisAttack: brclaw, else pj_spawn)
                                   **({"bruiser": True} if "MT_BRUISER" in _p31["types"] else {}),
                                   **({"shadow": True} if _INVIS_T in _POWERS else {}),  # M8 C6: invisibility
                                   **({"soul": True} if _SOUL else {}),     # M8 C8: the soul's range
                                   sn=_SN)                                  # M8 C2: the codes' width
                    + _p31["decide_lines"])
                   if _p31.get("decide_lines") else [])
                # M7 P5: the leaves the attacks land through -- dp_go (hurtcode), the pools' spawns, phases and shared
                # leaves (projcode), and the missile cells (which jump over themselves); behind this block's guard,
                # where nothing falls in
                + ((list(_hrt["leaves"]) + list(_proj["lines"]) + [_proj["cells"]]) if _hrt else [])
                # M8 (doomfj.lightcode): the sector light thinkers' phase, lt_phase -- a leaf
                + (_lightcode.phase_lines(_lth) if _lth else [])
                # M7 P8a (doomfj.knockcode, package K): the thrust (kb_go), the player's and the monsters' knock
                # moves (kb_pmove, kb_mmove, the slot stubs kbs<m>) -- leaves, jumping over themselves
                + (_knockcode.leaf_lines(
                    _knockcode.slots_of(_p31["world"], [t_ for t_, _r in _chase["slots_rt"]]),
                    player_root=_croot, mon_root=_mroot, nib=_p31["world"].sec_nibbles,
                    lift_trigs=[(_lift_slot[t_[0]],) + tuple(t_[1:]) for t_ in _chase["lift_walk"]],
                    after_accept=_after_accept("kbwo", "kblw", "tpk"), solid=_chase["solid"],
                    **({"r0": _chase["r0"]} if _chase.get("r0", 20) != 20 else {}),             # M8 C8
                    **({"height": _chase["height"]} if _chase["height"] != 56 else {}),         # M8 C8
                    # M8 L4: a monster's knock step teleports too; its stub writes the facing back
                    **({"teleport": _teleportcode.monster_lines(_TELE, prefix="tpq", knock_ctx=True),
                        "slot_back": (lambda m_: _teleportcode.slot_back_lines(
                            m_, facing="mon_facing + %d*dw" % m_, knock=True, walk=False, tag="tpkb")),
                        "telefrag": True}                        # M8: the thrust of P_TeleportMove's 10000
                       if _TELE else {}),
                    **({"souls": dict(_p31["world"].soul_of)} if _SOUL else {}),
                    sn=_SN) if _KNOCK else [])                             # M8 C2: kb_tg, kb_live
                # M8 C8 (doomfj.soulcode): the lost souls' leaves -- the thinker stubs, the charge, the slam
                + (_soulcode.leaves(_p31["world"], slot_rt=[t_ for t_, _r in _chase["slots_rt"]], mon_root=_mroot,
                                    lift_trigs=[(_lift_slot[t_[0]],) + tuple(t_[1:]) for t_ in _chase["lift_walk"]],
                                    pick_slots=_loot_slots,
                                    drop_rt=[_bar["drop_first"] + k_ for k_ in range(_bar["ndrop"])],
                                    var=_soul_var(_p31["world"]),
                                    # M8 soultele: the soul's XY try teleports too
                                    **({"teleport": _teleportcode.monster_lines(_TELE, prefix="tps", knock_ctx=True,
                                                                                soul="knock")} if _TELE else {}))
                   if _SOUL else [])
                # M7 P6: the barrels' phase, blast, LOS entry, shot and drops (barrelcode) -- leaves
                + (list(_bar["lines"]) if _bar else [])
                # M7 P7: the dead view's turn to the killer (hurtcode.turn_lines; package B's death think calls it)
                + (_hurtcode.turn_lines([t_ for t_, _r in _chase["slots_rt"]], sink=_SINK, sn=_SN)   # P8a A: the drop
                   if (_hrt and menu and _restartcode.mortal(PLAYER_MODE)) else [])
                # M7 P6+P7: package B's leaves -- pk_go (the grid, the stubs, the drops, the gives), pb_mon, nk_go
                + (list(_loot["leaves"]) if _loot else [])
                + ["mm_block_end:"]) + BSn
        else:
            _mon_move = ""
    else:
        _collide_block = _collide_decls = []
        _collide_cells = _collide_descend = _mon_move = ""
        _loot = None
        assert not _LOOT, "M7 P6: the 'full' player moves through the collision cells"

    # M8: the map page, on a map whose MAP_CONFIG turns it on (config.Config.AUTOMAP) -- the menu's tier only; its
    # inks from the menu's palette
    _AUTOMAP = (_automap.pages_for(map_wad, mapname, bytes(b for rgb in asset_wad.playpal(0) for b in rgb), cfg)
                if menu else None)
    # M3: the menu frame + the branch past the world. Built here, where `asset_wad` is
    # resolved, so its colours come from the SAME palette the renderer bakes.
    if menu:
        assert _skills, "the menu's NEW GAME needs the game tier's skills (things, moving, standalone)"
        _rt_things = [map_wad.things(mapname)[w] for w in sorted(_mt_keep)]
        _p6_restart = p6_restart_parts(_p31["world"] if _p31 else None, _bar, _loot_slots)
        # M7 P7: ONE composition (compose_restart), the one tests/fj/test_restart_fj.py runs against the model.
        # INTEGRATION HOOK (P6, packages B / C): their cells' level start -- p6_common / p6_skills from
        # restartcode.level_start_lines(_p31["world"], SKILLS, <the P6 names their decls bring>) -- and the drop rows
        # (thpos_rt / thss_rt rows nt + 10 .., their thnext links: `nmobile` must count them)
        _restart = compose_restart(
            _spawn, len(_dslot) if _dst_tbl else 0, _MT_BINDS,
            [thing_pos_value(t) for t in _rt_things],     # the pristine thpos_rt's own values
            _MT_NSS,
            [skill_level_start(_drawable, _rt_draw, _MT_BINDS, _MT_NSS, _vis_slots, sk, max_things=list_max(_LIST_BITS))
             for sk in SKILLS], nwalk=len(_walk_trig) + _door_nlatch, nlift=len(_lift_slot),
            list_bits=_LIST_BITS,                                       # M8 F1.5: the list fragment's width
            nfs=_movers.fswitch_nibbles(_floor_groups),                 # M8 F1.3: the fswitch vector
            nfloor=len(_floor_groups),                                  # M8 C4 (#147): restarted without a lift
            monsters=_p31["restart"] if _p31 else None,
            hud_restart=_hud["restart"] if _hud else None, wpn_restart=_wpn["restart"] if _hud else (),
            aim=bool(_AIM), sn=_SN, hrt_restart=_hrt["restart"] if _hrt else (),
            proj_restart=_proj["restart"] if _hrt else (), nmobile=_MT_NMOB,
            # M7 P6: the barrels' level start (the same on every skill: barrelcode.check_model_rules), no drops; the
            # loot cells; each skill's runtime pickups' thvis slots (p6_restart_parts, the one composition)
            p6_common=_p6_restart[0], p6_skills=_p6_restart[1],
            p8a_common=p8a_restart_parts(_p31["world"] if _p31 else None),     # M7 P8a: the packages' cells
            p10_common=(list(_statcode.level_start_lines(_p31["world"]) if _STATS else ())   # P10: the stats at 0
                        + (_teleportcode.level_start_lines(_TELE) if _TELE else [])          # M8 L4: no reactiontime; C5: W1 armed
                        + (_exitcode.level_start_lines(lds) if standalone and menu else [])   # M8 C9: no exit used
                        + _powercode.level_start_lines(_POWERS)                       # M8 C6: no power (E1M1: none)
                        + (_lightcode.level_start_lines(_lth) if _lth else [])            # M8: the lights' start
                        # M8: every switch as the map has it (switchcode)
                        + (_switchcode.level_start_lines(len(_SWI_LAT), len(_SWI_SR)) if _SWI_LAT else [])))
    _am_cold = []                          # M8: the map page's producers, placed at the end of the last part
    _menu_block = (_menu_lines(cfg, asset_wad, list(menu_entries or DEFAULT_MENU),
                               DEFAULT_MENU_SELECTED if menu_entries is None else menu_selected,
                               restart=_restart,
                               stats=_p31["world"] if _STATS else None,     # P10: LEVEL COMPLETE's numbers
                               automap=_AUTOMAP, cold=_am_cold,             # M8: the map page (None: E1M1)
                               plasma=_PLASMA,                              # M8 C6: the help's key 6
                               # M7 P5: a menu frame shows PLAYPAL 0 (hurtcode.pal_menu_lines: sent only on a change)
                               hud=(list(_hud["menu"]) + (list(_hrt["menu_palette"]) if _hrt else []))
                               if _hud else ())
                   if menu else None)
    # M7 P2a.2: the exit switch, where the game has a menu to open and doors (its use key, `duse`)
    _exit = (exit_boxes(lds, map_wad.vertexes(mapname)) if (standalone and menu and _door_tic)
             else [])
    # M8 C9: the use press's edge exists wherever the exit's would (E1M8 has no exit switch, but lifts and switches)
    _use_edge = bool(standalone and menu and _door_tic)
    # M7 P2b: the SR lifts and the floor switch, on a use press that misses the exit
    # M8 F1.3: every lift of an SR line's tag, and every S1 floor group by its own lines (group 0's text is E1M1's)
    _press_miss = (use_line_lines(use_line_boxes(secs, lds, map_wad.vertexes(mapname), LIFT_USE_SPECIALS),
                                  [], _movers.lift_slots_of_tag(secs, sorted(_lift_slot)), _floor_groups,
                                  _movers.floor_use_boxes(lds, map_wad.vertexes(mapname), _floor_groups))
                   # M8 C4: and the light switches (138), after them (combat._use_lines' order); none on E1M1 / E1M2
                   + _lightcode.switch_use_lines(_lights.light_switch_uses(secs, lds, map_wad.vertexes(mapname), _lth))
                   if (_movers_on and _use_edge) else [])
    # M8 (doomfj.switchcode): the switch textures' floor and lift lines, on a use press before the exit's boxes
    _press_first = (_switchcode.use_press_lines(_SWI, _floor_groups, _movers.floor_wide(_floor_groups))
                    if _SWI else [])
    assert not _SWI or _use_edge, "M8: the switch textures' use press is the exit's edge (the menu's tier)"
    pass1 = [
        *(_standalone_input_lines(collide, menu=_menu_block, monster_tic=_p31["tic"] if _p31 else (),
                                  # M7 P5: the damage count fades right after the weapon tic (hurtcode's
                                  # `tic`: MonsterPhase.weapon's order, after the psprites)
                                  # M7 P6+P7: the "full" player's tic (lootcode.tic_lines): nukage, the weapon, the
                                  # fade -- or, dead at the tic's start, package D's dt_turn -- and the death think's
                                  # restart request and jump past the move, or the strength and bonus tic
                                  # M8 L4: and the reactiontime's gate, right before the move (teleportcode)
                                  weapon=((list(_loot["tic"](_wpn["tic"], _hrt["tic"]))
                                           + (_teleportcode.reaction_lines() if _TELE else [])) if _loot else
                                          (list(_wpn["tic"]) + (list(_hrt["tic"]) if _hrt else []))
                                          if _wpn else ()),
                                  weapon_bar=(_wpn.get("bar", ()) if _wpn else ()),   # M7 P6+P7: after the move
                                  # M7 P8a: the player's knock move (doomfj.knockcode's splice point, package K)
                                  knock_move=_knockcode.player_move_lines() if _KNOCK else (),
                                  automap=_AUTOMAP is not None,              # M8: the polls read M
                                  plasma=_PLASMA,                            # M8 C6: and key 6
                                  latch=_loot["latch"] if _loot else (),
                                  use_guard=_loot["use_guard"] if _loot else ((), ()),
                                  door_lines=_door_tic,
                                  exit_boxes_=_exit, press_miss=_press_miss,
                                  press_first=_press_first,           # M8: the switch textures (switchcode)
                                  # M8 C9 (doomfj.exitcode): the secret exit's lvsec, two exit lines' cells; the W1 exit
                                  exit_hits=(_exitcode.hit_lines(lds, _SWI_LAT) if _exit else None),
                                  exit_walk=bool(_EXIT_WALK), use_edge=_use_edge,
                                  # M7 P7: the restart on use after death, when the player can die (the menu's
                                  # tier: it holds the restart routines and g_rs)
                                  restart_tic=(_restartcode.tic_lines(len(SKILLS))
                                               if (menu and _hrt and _restartcode.mortal(PLAYER_MODE)) else ()))
          if standalone else
          _state_wire_lines(sim=player_sim, collide=collide,
                            door_lines=_door_tic)),
        *_collide_block,
        # M14-e: the thing positions follow the player's state on the wire, then every leaf's list
        # is rebuilt from them. `hex.input n` counts BYTES, so one call takes a whole 16.16 pair
        # into 16 nibbles at a COMPILE-TIME offset -- no per-byte writes, ~148k ops for all 251.
        # This has to precede the walk: `subsector_action` reads the lists the bind writes.
        # M7 P1.3: the STANDALONE tier bakes the lists (`things.spawn_leaf_lists`) and they
        # persist (`build.THING_PERSIST`), so nothing rebuilds them: a thing that moves is relinked
        # by its move (P3). The hosted tiers keep the wire protocol below.
        *([] if standalone else
          [f"rep({_MT_NT}, i) hex.input 8, thpos_rt + i*16*dw",
           # M14-e perf: last frame's thing->subsector bindings. Re-locating all of them every frame
           # cost 27.2M ops -- 73% of what M14-e added -- and it was only necessary because fj has
           # no state between frames. The binding is world state like the position, so it
           # round-trips, and `bind_things` locates ONLY what the host marked dirty. 2 bytes in
           # (the value's 4 nibbles), 4 bytes out (emit_bytes4 is the emitter this protocol has).
           f"rep({_MT_NT}, i) hex.input 2, thss_rt + i*16*dw",
           f"sim.bind_things thpos_rt, thss_rt, {_MT_NT}",
           *_bindings_echo_lines(_MT_NT)] if moving_things else []),
        # M14.5: ... and the baked things' visibility, last on the wire. IN only: the host decides
        # what has been picked up, fj only reads it, at a fixed address per call site (section 3.3).
        *([f"rep({_MT_NVIS}, i) hex.input 1, thvis + i*2*dw"]
          if (_MT_NVIS and not standalone) else []),
        # CR-2026-08 (PJ-2): the M13-absmul per-frame |viewx|/|viewy| + sign flags are GONE, and
        # with them 12 fj statements and 4 labels per frame. The abs form multiplied the magnitude
        # and negated the product, which truncates toward ZERO where the oracle's fixed_mul floors
        # -- equal only when the product's low 16 bits are zero, i.e. only at a whole map unit. M14
        # made the view position fractional and the two mirrors silently stopped agreeing (MEASURED:
        # scratchpad/_pj2_probe.py, 5 of 10 cases off by +1 ULP). The per-seg affine cull now
        # multiplies the SIGNED coord, with the sparse baked coefficient as the SECOND operand so
        # the ROW RULE still applies (that swap is bit-identical -- probe control 6).
        "hex.zero 2, n_drawn", "hex.zero 1, full",   # M13opt-P1: reset the drawn-column counter + full flag per frame
        # W1R-ANCHOR: wnoff = viewangle * 640 columns-per-turn >> 32 = (va*5) >> 25
        # exactly -- once per frame, ~2k ops. Widened cells keep the 34-bit step exact.
        *(["hex.zero 10, wnt", "hex.mov 8, wnt, viewangle",
           "hex.zero 10, wnt2", "hex.mov 8, wnt2, viewangle",
           "hex.shl_bit 10, wnt", "hex.shl_bit 10, wnt",
           "hex.add 10, wnt, wnt2",
           "hex.shr_hex 10, 6, wnt", "hex.shr_bit 10, wnt",
           "hex.zero 4, wnoff", "hex.mov 4, wnoff, wnt"] if (lines and w1r_flag) else []),
    ]
    # M13-bakedbands: lines mode has NO per-frame band state to reset (the lists are static data)
    pass1.append("proj.wedge_setup wqa, wna, wqb, wnb, wex, wey, weyx, wexy, viewangle, viewx, viewy")
    pass1 += [f";{_pfx(mapname)}_dsc_walk", "dsc_done:"]
    # M7 P8a (A, docs/gp-final-plan.md 4.3 step 9): the dying view's landing -- viewz -= p_vd << 16, once a frame, right
    # after the landing set the standing eye (the descend pre-walk) -- behind world.player_sinks. Only the render
    # reads viewz (the world tic below does not)
    if _SINK:
        pass1 += landing_drop_lines()
    # M7 P3.2a: the monsters tic AFTER the eye's point location (the wake mode's REJECT reads the player's
    # sector) and before the render, which marks this frame's seen flags for the next tic
    _wt_tic = list(_p31.get("tic_after_eye", ())) if _p31 else []
    # M7 P5: then the fireballs and the blood (world.tic's order: monsters, projectiles, barrels, effects -- each phase
    # skips itself while `lvdone`), then the bar's health and armor from what the frame's damage left (inside the
    # same guard: a frozen level changes neither)
    # M8 F7 (issue #123 item 4): a map where the exit frame can move the health or armor runs the bar after the
    # lvdone guard (E1M1 cannot: its text is unchanged)
    _bar_always = bool(_hrt and _exit and exit_frame_bar_hazards(map_wad, mapname, _exit)["hazards"])
    # M8 C9: a W1 exit (52) ends the level INSIDE the walk -- nukage and the move's pickups before it on that frame --
    # so its bar runs after the guard (`p5_tic_lines(bar_always=)`: it costs only the frozen frames)
    _bar_always = _bar_always or bool(_hrt and _EXIT_WALK)
    # M7 P6: + the barrels' phase; M8: + the light thinkers (doomfj.lightcode)
    _wt_pools = (p5_tic_lines(_hrt, barrels=bool(_bar), bar_always=_bar_always, lights=bool(_lth))
                 if _hrt else [])
    # M8 (doomfj.lights): the lights' states are the game tier world's -- its tic runs lt_phase (above, in the loop)
    # and its leaves hold it; and the thinkers baked here are the model World's, thinker for thinker
    assert not _lth or (_hrt and _chase and _wt_tic and _p31["world"].light_thinkers == _lth), (
        "M8: animated sector lights need the game tier's world tic, and the model's thinkers")
    # M7 P6+P7 E: the monsters' world (the monster tic and the pools) world.MONSTER_TICS_PER_FRAME times a frame
    pass1 += world_tic_lines(_wt_tic, _wt_pools, _WT_TICS if (_wt_tic and _hrt) else 1)
    # M7 P4.2a: an empty aim window and this frame's r_eff pair, before the walk records into it (the weapon, which
    # runs before this, has already read last frame's)
    if _AIM:
        from doomfj.aimcode import prologue_lines as _aim_prologue
        pass1 += _aim_prologue(_SN)                  # M8 C2: aim_sid's per-column width
    # M7 P5: the frame's palette -- after everything that moves the damage count, BEFORE the record stream starts
    # (a command byte inside the run-lists would corrupt them); sent only on a change (hurtcode.pal_lines)
    if _hrt:
        pass1 += list(_hrt["palette"])
    pass1.append(SW.FJ_DRAW_COLLINES)
    if "pass1" in ablate:                              # M13p0: skip the walk entirely (residue-only measurement)
        pass1.append("bsp_done:")
    else:
        pass1 += [f";{_pfx(mapname)}_bspcode_walk", "bsp_done:"]
    pass2 = []          # pass 2a (walls) and 2b (planes) were the FRAMEBUFFER raster's; the
    plane_pass = []     # lines tier emits both inline during the walk, so both stay empty.
    yslope = generate_yslope_lut_fj("yslope", cfg.VIEW_W, cfg.VIEW_H)
    zlight = generate_zlight_lut_fj("zlight", cfg.VIEW_W, COLORMAP_LIGHTS)
    distscale = generate_distscale_lut_fj("distscale", cfg.VIEW_W, cfg.TRIG_N)

    # the frame leaves the program AS the draw_collines records the walk emitted inline; `stl.screen.end_frame` closes the
    # command (END_CMD, where a column would start: x is never 0xFF for real, VIEW_W = 160) and presents it (0x1F).
    present_tail = [SW.FJ_END_FRAME]
    # the framebuffer raster's shared leaves went with `raster_mode`: the lines tier emits none.
    fb_leaves = []
    # M13-hotdata (stream only, R20): pointer-deref/dispatch wflip cost scales with the ADDRESS's
    # set bits, so the hot pointer-walked data (per-visplane band buffers, the packed LUTs, the
    # cm/byte EMIT tables) moves from the ~20M-word program tail to just after startup, behind a
    # jump guard (the static tables' own `;end` headers only matter on fall-through, which the
    # guard prevents). Measured: 78.54M -> 76.39M ops/frame, frame byte-identical.
    # the lists' DECLARED extents -- twice the reachable cells, the span the M1 restore set carries
    # M8 L1: sshead at cfg.SSHEAD_RATIO cells a leaf (2 on E1M1: the restore set's spans; 1 on E1M2: its hot block
    # must fit one 16^5 window -- config.Config.SSHEAD_RATIO)
    _ss_cells, _th_cells = cfg.SSHEAD_RATIO * _MT_NSS, max(2 * _MT_NT, _MT_NT + _MT_NMOB)   # M8 F1.5: + the mobiles
    def _thss_decl():
        return ([NLJ.join(["thss_rt:"]
                          + [f"    hex.vec 16, {ss}" for ss in _MT_BINDS]
                          # M7 P5: the mobiles' leaves -- 0, in no list, until a slot spawns
                          + ["    hex.vec 16, 0"] * _MT_NMOB)]
                if standalone else [f"thss_rt: hex.vec {16 * _MT_NT}"])
    _hot_arrays = ([f"pclm:{NLJ}" + NLJ.join(";0 * dw"
                                             for _ in range(cfg.VIEW_W * cfg.PID_BYTES)),
                    # P10 G2: `sfbase` -- a column's ceiling / floor BASE pid ([VIEW_W ceilings][VIEW_W
                    # floors], frame.ts_base_store) -- is reached from a column's sfflag pointer by a
                    # CONSTANT offset (VIEW_W / 2*VIEW_W cells), so it is declared right after sfflag, in
                    # the same string: nothing can ever land between the two. Never reset: a pid is
                    # read only under its sfflag bit, which the M1 set's byte array clears.
                    # P10 G1: and `sprflag` right after them, in the same string -- frame.rec_clip_read reaches a
                    # column's sfflag byte from its sprflag pointer, 3*VIEW_W cells back
                    f"sfflag:{NLJ}" + NLJ.join(";0 * dw" for _ in range(cfg.VIEW_W))
                    + f"{NLJ}sfbase:{NLJ}" + NLJ.join(";0 * dw" for _ in range(2 * cfg.VIEW_W))
                    + f"{NLJ}sprflag:{NLJ}" + NLJ.join(";0 * dw" for _ in range(cfg.VIEW_W))
                    # M8 L1: a two-byte pid's HIGH base bytes ([VIEW_W ceilings][VIEW_W floors]), 3*VIEW_W cells past
                    # sfbase's low bytes -- only when a pid needs them (E1M1 declares nothing new)
                    + (f"{NLJ}sfbhi:{NLJ}" + NLJ.join(";0 * dw" for _ in range(2 * cfg.VIEW_W))
                       if cfg.PID_BYTES == 2 else "")]
                   # T-HOTSLOTS (2026-09-03): sfslot/spslot were the LAST hot pointer-walked
                   # arrays still in the ~20M-word tail -- every one of their ~1,530 derefs a
                   # frame paid wflip chains on a dense 31-bit address, the exact cost this
                   # block exists to avoid (see the R20 note above; the same move measured
                   # 78.54M -> 76.39M once). Same decls, same labels, hot addresses.
                   + [f"sfslot:{NLJ}" + NLJ.join(";0 * dw"
                                        for _ in range(cfg.VIEW_W * cfg.SLOT_STRIDE))]
                   + ([f"spslot:{NLJ}" + NLJ.join(";0 * dw"
                                        for _ in range(cfg.VIEW_W * SPR_SLOT_STRIDE)),
                       # M7 P1.4: the per-THING fragment constants, [y0 + 32768 lo][hi][light]
                       # [bucket] per slot id (frame.thing_record_body writes, stream.frag_derive
                       # reads; the bucket since M7 P1.6).
                       # HERE, inside the narrow-arm window: its reads and writes are full arms,
                       # but an arm5 read may FOLLOW one, and arm5 is exact only while its
                       # predecessor arm is in this block too.
                       f"gpslot:{NLJ}" + NLJ.join(";0 * dw"
                                        for _ in range(SPR_THING_SLOTS * SPR_THING_SLOT_BYTES))]
                      if _do_things else [])
                   + (([byte_array_decl("sshead", _MT_HEAD, _ss_cells, bits=_LIST_BITS),
                        byte_array_decl("thnext", _MT_NEXT, _th_cells, bits=_LIST_BITS)] if standalone else
                       [f"sshead: hex.vec {_ss_cells}", f"thnext: hex.vec {_th_cells}"])
                      # M5: the hosted tier is fed last frame's binding every frame; standalone
                      # bakes the SPAWN one -- and since M7 P1.3 the lists it implies, which
                      # persist (build.THING_PERSIST) where bind_things rebuilt them every frame.
                      # The 2x extents are unchanged: the M1 restore set spans them.
                      + ([] if _thss_cold else _thss_decl())
                      if moving_things else []))
    # ⚠ ANCHOR, not decoration. frame.arm5 -- the five-hex pointer arm -- is exact only while
    # every narrow-armed table lies inside ONE 16^5 window, and this block IS those tables
    # (pclm .. wrej). Left to float, its position is whatever the sum of everything before it
    # happens to be, so ANY upstream change can push it across the boundary and make every
    # narrow arm produce a wild pointer. That is not hypothetical: widening a `pad` inside
    # hex.mul.init moved it 2,048 ops against 1,827 of headroom and cost a build (15,975 px
    # wrong, and the run died early). `pad 16384` puts pclm on op 16,384 = bit 0x100000, which
    # is both popcount 1 and the base of a fresh window -- the block is ~5,900 ops, so it now has
    # ~10,500 ops of headroom and upstream padding cannot reach it.
    # Unreachable: the `;__hot_end` guard below jumps over all of this.
    hotdata = ([";__hot_end", "pad 16384"] + _hot_arrays
              + _lines_mode_decls(cfg, rm, asset_wad, lines_vz_classes, lines_bank_keys,
                                  False)
              + [tantoangle, slopediv_recip, slopediv_recip8, finesine, finetangent, viewangletox, xtoviewangle,
                 tex, cm, ttang, sdrecip, srdisp, xtadisp, vtxdisp, sinadisp, wnoise, wnoise2, wnoise3, w1rpat, skybands, skyoff, skypid]
              # M7 P3.0 (docs/gp-monsters.md): the monster phase's tables, in the game tier only and
              # called by nothing yet -- the build that carries them prices the placement tax
              + (_monster_tables(_p31["types"] if _p31 else None) if _movers_on else [])
              + ([_p31["mview"], _p31["mrot"]] if _p31 else [])            # M7 P3.1
              + ([_p31["mobview"]] if (_p31 and _p31.get("mobview")) else [])   # M7 P5: the mobiles' view rows
              + ([_p31["barview"]] if (_p31 and _p31.get("barview")) else [])   # M7 P6: the barrels' view rows
              + (list(_p31.get("tables", ())) if _p31 else [])             # M7 P3.2a: REJECT rows, lfsec
              # ⚠ appended only when the flag is ON. An unconditional "" still costs a newline,
              # which changes the shipped text and so its emit hash -- caught by
              # scratchpad/cr/emit_baseline.py, which is exactly what that control is for.
              + ([_mt_tables] if moving_things else [])
              + (_thss_decl() if _thss_cold else [])           # M8 wave 1: past the window (THSS_COLD)
              + ["__hot_end:"])
    # THE BOOT SCREEN, once per run (the M1 reset re-enters at `__hot_end`, below the entry's jump to it): init_screen,
    # then the palettes into slots 0..n-1 (PLAYPAL 0..n-1: the hurt / bonus / suit ones where the tier has them;
    # init_screen selects slot 0) -- and the window's chrome after them, as the API requires (no command before
    # init_screen). init_screen starts the device over (picture, palettes), so per frame it would put slot 0 back behind
    # hurtcode's `pal_cur` and blank every bar column hudcode's tail does not redraw (it redraws only the changed ones).
    # The ~11k ops of palette bytes are COLD: `io_boot` sits at the very end of the program (the entry jumps there and
    # back), so they move no table and no op of the renderer -- the entry keeps the shape it had: startup, chrome, jump.
    _icon_macro, _chrome_calls = window_chrome_fj()
    _boot_rgbs = _hrt["palettes"] if _hrt else [asset_wad.playpal(0)]
    _boot_screen = (["io_boot:", "    " + SW.FJ_INIT_SCREEN]
                    + [ln for k, rgb in enumerate(_boot_rgbs) for ln in SW.fj_lines(SW.define_palette(k, rgb), "    ")]
                    + ["    ;io_boot_done"])
    postlude_palette = []
    # ── PARTITIONED EMISSION ────────────────────────────────────────────────────────────
    # The emitted program is built as ORDERED, NAMED PARTS instead of one 107M-char blob, so
    # the huge generated regions (LUT/dispatch tables, per-seg constant blocks, the BSP walk,
    # the baked banks) assemble as their OWN FILES and the file holding the actual program
    # stays small and readable. ⚠ ORDER IS LOAD-BEARING and the parts are NOT reordered:
    # concatenating them in this order reproduces the previous single-file text BYTE FOR
    # BYTE (asserted by scratchpad/cr/emit_baseline.py), so the assembled binary is unchanged.
    # A consequence of not reordering: a few small declarations that sit after the first
    # big array in the original order ride along in the "banks" part rather than "state".
    _parts = [
      ("entry", [
        "// == GENERATED PROGRAM: label vocabulary ==================================",
        "//   ss<c>_visit / _occluded        a subsector's per-seg block; _occluded = the screen",
        "//                                  was already full when the walk reached it",
        "//   ss<c>_seg<s>_mark / _marked    a MARKING (two-sided) seg: attribution + step faces",
        "//   ss<c>_seg<s>_unseen            pass 1 said this one-sided seg is not visible,",
        "//                                  so pass 2 is skipped",
        "//   ss<c>_thing<t>_do / _skip      a sprite, gated by the per-frame thing budget",
        "//   seg<s>_geom_consts             pass-1 constants (vertices + affine coeffs)",
        "//   seg<s>_render_consts           pass-2 constants (angle, heights, light)",
        "//   seg<s>_attrib_consts           a marking seg's plane-attribution constants",
        "//   seg<s>_face_consts             its step-face (riser/lip) constants",
        "//   thing<ss>_<t>_consts           a sprite's constants. ⚠ <ss> is the SUBSECTOR index,",
        "//                                  NOT the <c> above: <c> counts EMISSIONS (a leaf is emitted",
        "//                                  once per parent branch) while this block is deduped per",
        "//                                  subsector, so the two numbers differ.",
        "//     ^ every *_consts block is fcall'd TWICE -- SET then CLEAR. It is built from",
        "//       hex.xor_by, and xor is an involution (x^v^v = x), so the second call restores",
        "//       the registers to zero for the next seg. Deleting the CLEAR corrupts every",
        "//       seg after the first.",
        "//   <map>_bspcode_node<n>          one BSP node: the baked partition line's side test",
        "//     ..._open                     not occluded -> do the test",
        "//     ..._far                      the far child (the near child is visited first)",
        "//     ..._partition                its partition constants (SET/CLEAR, same involution)",
        "//     ..._ret                      its fcall return register",
        "//     ..._planes_live / _planes_dead   runtime skip for a subtree that can no longer",
        "//                                      contribute plane attribution or pieces",
        "//   <map>_dsc_node<n>              the descend-only pre-walk that locates the eye",
        "//   vpb_*                          the baked visplane band-list walker (generated by",
        "//                                  lut_generator; ~1.2M labels, machine-read only)",
        "// =========================================================================",
        *_icon_macro,                                  # the icon macro DEFINITION (emits no ops)
        "stl.startup_and_init_all",
        # BOOT-ONLY: everything below `;__hot_end` is re-entered by the M1 reset every frame, everything above it runs
        # once. The screen's init and palettes first (`io_boot`, cold, at the end of the program: no command may
        # precede init_screen), then the title and icon.
        ";io_boot",
        "io_boot_done:",
        *_chrome_calls,
        *hotdata[:1],                                  # the `;__hot_end` jump over the tables
      ]),
      ("tables", [
        *hotdata[1:],                                  # shared decls + trig/reciprocal LUTs + dispatch tables
      ]),
      ("main", [
          *pass1, *pass2, *plane_pass,
          # M3: both frame producers fall into ONE tail. The label goes BEFORE the tail's
          # `screenwire.FJ_END_FRAME`, so the line preceding `stl.loop` is still that end of frame and
          # `selfreset.emit_reset_part`'s structural assert is untouched.
          *postlude_palette, *(_hud["tail"] if _hud else []),            # M7 P4.0: the weapon, the bar
          *(["frame_end:"] if menu else []), *present_tail, "stl.loop",
          "bad: stl.loop",
          *(_aim_leaf if _AIM else []),                 # M7 P4.2a: the aim window's shared leaf
          *(_shotcode.leaf_lines() if _shot_spec else []),   # M8 C3: the GR lines' record
          *fb_leaves,
          *((["seg_pass1_leaf:", "stl.fret seg_ret"]
             + (["seg_pass2_leaf:", "stl.fret seg_ret2"])) if "segstub" in ablate else
            # M13-wedge attribution: segstub + the wedge test only. (segstub - wedgestub)/segs gives the
            # test's true in-context unit cost; both walk the WHOLE tree (`full` is never set).
            (["seg_pass1_leaf:",
              "proj.wedge_reject wrej, seg_v1x, seg_v1y, seg_v2x, seg_v2y, wqa, wna, wqb, wnb, wex, wey, weyx, wexy",
              "stl.fret seg_ret"]
             + (["seg_pass2_leaf:", "stl.fret seg_ret2"])) if "wedgestub" in ablate else
            (["seg_pass1_leaf:", "hex.if0 1, full, xrs_work", "stl.fret seg_ret",
              "xrs_work:", "hex.zero 1, visible", "stl.fret seg_ret"]
             # lines mode fcalls a pass-2 leaf too, so the stub ladder has to define one (it is never
             # reached: part 1 always leaves `proceed` = 0 here).
             + (["seg_pass2_leaf:", "stl.fret seg_ret2"])) if "xrstub" in ablate else
            # Hot-region base tuning (2026-09-03): 16 UNEXECUTED ops land the pass-1 leaf
            # region -- whose hex.add/sub/cmp switch labels are the frame's bulk wflip values --
            # on a cheaper base address. Tuned JOINTLY with the pos_leaf filler across 7 per-op
            # frame profiles (4 deg viewpoints + 3 sweep-grid frames) by the popcount census
            # predictor (scratchpad/popcount_census.py + joint_tune.py), constrained so that NO
            # profiled frame loses: predicted -94,702..-268,178 per frame. A single-frame tune
            # said 1552 here and was overfit (+9,550 on one gate viewpoint). The count must stay
            # a multiple of 16 so every downstream `pad 2/4/16` passes the shift through exactly
            # (the stl's larger pads all sit in the low-address table init, which never shifts).
            # (re-tuned 16 -> 4080 with idea 16: the loader restructure grew the pass2 leaf
            # ~2,240 ops and de-tuned this filler -- joint_tune3.py, 4 frames, all winning.)
            ["rep(5136, i) stl.fj 0, 0",
             "seg_pass1_leaf:", f"frame.seg_pass1_leaf_body_lines {atan_dbl}, {slope_dbl}, {table_dbl}, "
             f"{1 if 'noprescan' in ablate else 0}",
             # CR-2026-08: the deg attribution budget must provably never bind (a binding budget
             # = the smudged-column bug) -- n_ts counts a subset of the map's segs, so total segs
             # below the baked cap is the sufficient condition. 4095 is also the 3-nibble
             # counter's max, enforced together here.
             *([_assert_pnear_unbound(marking_seg_count(cmap, lds, _seg_marks), cfg.TSV_BUDGET),
                # idea 19 coupled retune: 1200 ops land the ts leaf region on a cheaper base
                # (tune_round on the narrowed-compare layout; first time this point fires).
                "rep(1200, i) stl.fj 0, 0",
                "seg_pass1_ts_leaf:",
                # idea 19's narrowed gate compares (hex.cmp 6) require every operand < 16^6:
                # the face scale is the clamped [SCALE_MIN, 0x400000] interpolant, and these
                # two baked gate constants are asserted so a retune cannot silently break it.
                _assert_gate_scales_fit((DEG_STACK_SCALE, DEG_LIP_SCALE)),
                f"frame.seg_pass1_leaf_body_ts {cfg.TSV_BUDGET}, {atan_dbl}, {slope_dbl}, "
                f"{table_dbl}, 1, {STEP_SEG_BUDGET}, {cfg.CENTERY * 0x10000}, "
                f"{cfg.VIEW_H - 1}, {proj}, {cfg.SLOT_STRIDE}, {stack_flag}, {deg_flag}, "
                f"{DEG_STACK_SCALE}, {1 if DEG_DDA_FACES else 0}, {DEG_LIP_SCALE}"]),
             # CR-2026-08: project_thing's istep/downscale is a compile-time SHIFT by
             # log2(ds) (`rep(#ds - 1, ...)`), exact only for power-of-two downscales.
             *([_assert_pow2_ds(cfg.TEXTURE_DOWNSCALE),
                # M14.5: up to TWO bodies. `mt` is a COMPILE-TIME rep, so a build that has both
                # baked call sites and a runtime list cannot share one -- the baked one must not
                # read a cold row it has no index into, and the runtime one must. Same macro, same
                # arguments but `mt`; the duplicate is program TEXT, not per-frame ops.
                *_thing_leaf_body("thing_leaf", 1 if moving_things else 0),
                *(_thing_leaf_body(_baked_leaf, 0) if _emit_baked_leaf else []),
                # M7 P6: the standing baked barrels' body, which records the aim window
                *(_thing_leaf_body("thing_leaf_bb", 0, aim_baked=True) if (_emit_baked_leaf and _bar) else [])]
               if _do_things else []),
             # M14-e: the ONE thing walk every leaf calls, in place of its baked per-thing blocks
             *(["thing_pass_leaf:",
                # M7 P3.3 (D3 d): the game tier's walk draws a leaf's runtime things nearest first
                f"{list_macros(_LIST_BITS)['depth'] if _depth_pass else 'sim.thing_pass'} throw, {_MT_NTH}, thpos_rt, "
                f"{_ANIM}, {_ANIM_SEL}, "
                f"{'sp_lt_hi' if _ANIM else 0}"
                # M7 P8a (C): the 9-parameter walk -- D3 a's first rank-0 row, D3 b's barrel flag cleared per record
                + (f", {_p31['rank0']}, 1" if _D3 else ""),
                "stl.fret tp_ret"] if moving_things else []),
             # M7 P3.1: the row select and the rotation leaf it calls
             *((_p31["select"] + _p31["rotation"] + list(_p31.get("leaves", ()))) if _p31 else []),
             # idea 20 / tuning round 5: 288 ops land the pass-2 leaf region on a cheaper
             # base -- the first time THIS point fired in five rounds.
             "rep(288, i) stl.fj 0, 0",
             "seg_pass2_leaf:",
             (f"frame.seg_pass2_leaf_body_lines {cfg.CENTERY}, {cfg.VIEW_H - 1}, {cfg.VIEW_H}, {proj}, "
              f"{LINES_HALF_SLOTS}, {w2s_flag}, {wpx_flag}, {w1r_flag}, {2 * WPX_RUN_CAP}, {pnear_flag}, "
              f"{eabl_flag}, {1 if 'noproj' in ablate else 0}, "
              f"{1 if 'projtwice' in ablate else 0}, {1 if 'scaletwice' in ablate else 0}, "
              f"1, {1 if _has_sky else 0}, {2 * LINES_HALF_SLOTS}, "
              f"{1 if 'skyall' in ablate else 0}, 1, "
              f"{1 if _do_things else 0}, "
              f"{0 if 'sprnoemit' in ablate else 1}, {ascode}, {sky_base_id}, {stack_flag}, "
              f"{deg_flag}, {DEG_SLIVER_W}")]
            ),
          # the stub ablations replace the lines leaves wholesale, so the two-sided claim leaf the
          # plane_near call sites jump to has to be stubbed alongside them (measurement only).
          *(["seg_pass1_ts_leaf:", "stl.fret seg_ret"]
            if (plane_near and (ablate & {"segstub", "xrstub", "wedgestub"})) else []),
          # M13-15M: the bbox wedge gate's shared test leaf -- corners staged per node via xor_by
          *(["bbgate_leaf:",
             "proj.wedge_bbox bbvis, bbcl, bbcb, bbcr, bbct, wqa, wna, wqb, wnb, "
             "wex, wey, weyx, wexy",
             "stl.fret bbtret"] if bbox_gate else []),
      ]),
      ("segconsts", [
          *xorby,                                           # M12pp: the shared per-seg xorby blocks (fcall'd SET/CLEAR)
      ]),
      ("walk", [
          bsp,
          _collide_descend,          # M14-d: the candidate-position point location
          # M7 P1.2: the collision cells -- conditional, so a tier without collision emits the text
          # it did before (an unconditional "" is still a newline)
          *([_collide_cells] if collide else []),
          *([_mon_move] if _mon_move else []),                              # M7 P3.2b: the monsters' move
          # M14-e: the per-thing point location, baked as code -- conditional for the same reason
          # the tables above are: an unconditional "" is still a newline the shipped text lacks
          *([_mt_ptloc] if moving_things else []),
      ]),
      ("state", [
          "vx: hex.vec 10", "vy: hex.vec 10",
          # M5: the standalone tier BAKES the player start into the view state, because nothing
          # else ever writes it: there is no wire, the sim only ever adds a delta to it, and the
          # M1 reset is told to leave it alone (build.STANDALONE_PERSIST). So this declaration IS
          # the initial condition of the game, and every later frame is the sim's own doing.
          *([f"viewx: hex.vec 8, {_spawn.x & 0xFFFFFFFF}",
             f"viewy: hex.vec 8, {_spawn.y & 0xFFFFFFFF}",
             f"viewangle: hex.vec 8, {_spawn.angle & 0xFFFFFFFF}"] if standalone else
            ["viewx: hex.vec 8", "viewy: hex.vec 8", "viewangle: hex.vec 8"]),
          # M2-R3: one nibble per door, in `sorted(door sector)` order -- the index every per-seg
          # state switch dispatches on. Zero is SHUT for every door by construction of
          # `doors.door_states`, so this declaration is the level's initial condition, exactly as
          # `viewx/viewy/viewangle` are for the player.
          *(door_decls(len(_dslot), len(_walk_trig) + _door_nlatch) if _dst_tbl else []),
          *(mover_decls(len(_lift_slot), _movers.fswitch_nibbles(_floor_groups)) if _movers_on else []),  # M7 P2b
          *(_p31["decls"] if _p31 else []),                               # M7 P3.1: the monsters
          *(_hud["decls"] if _hud else []),                               # M7 P4.0: the bar
          *(_wpn["decls"] + _wpn["tables"] if _wpn else []),                # M7 P4.1: the weapon
          # M7 P5: the player's hurt cells and the attacks' tables (mbul, trclaw, sgbite, dpsav, palidx, and playpal0..8
          # as device data), the pools' cells, window and tables (fxrnd, pjst) -- data and self-guarded tables
          *((list(_hrt["decls"]) + list(_proj["decls"]) + list(_hrt["tables"]) + list(_proj["tables"]))
            if _hrt else []),
          # M7 P8a (package K): the thrust's interface, the knock cells and scratch, the barrels' z table
          # M8 C2: kb_tg / kb_live at the map's slot-id width (_SN)
          *((_knockcode.decls(_p31["world"].layout.nmon, sn=_SN) + _knockcode.tables_fj(_p31["world"])) if _KNOCK else []),
          *((_restartcode.view_decls() + _hurtcode.sink_decls()) if _SINK else []),   # M7 P8a A: p_vd, its cap
          *((list(_bar["decls"]) + list(_bar["tables"])) if _bar else []),  # M7 P6: the barrels and drops
          *((list(_loot["decls"]) + list(_loot["tables"])) if _loot else []),   # M7 P6+P7: the player's loot
          *(_statcode.decls(_p31["world"]) if _STATS else []),           # P10: the stats' cells and scratch
          # M8 L4: p_rct and the scratch; C5: tp_w1; soultele: the stomp's radius-16 bound
          *(_teleportcode.decls(_TELE, **({"souls": True} if _SOUL else {})) if _TELE else []),
          *(_exitcode.decls(lds) if standalone and menu else []),          # M8 C9: lvsec (a map with a secret exit)
          *((_lightcode.decls(_lth) + _lightcode.tables(_lth)) if _lth else []),   # M8: the light cells, their tables
          *(_switchcode.decls(len(_SWI_LAT), len(_SWI_SR)) if _SWI_LAT else []),   # M8: the switch textures' cells
          *_aim_decls,                                                      # M7 P4.2a: the aim window
          *(_shotcode.decls(cfg.CENTERY) if _shot_spec else []),            # M8 C3: the GR lines' record
          *(_p31.get("decls_wake", ()) if _p31 else ()),
          *(WT_DECLS if (_p31 and _hrt and _WT_TICS > 1) else []),   # M7 P6+P7 E: the tempo loop's counter
          *_collide_decls,                                  # M14-d collision state
          *hoisted_scratch_decls(cfg),                      # M1-HOIST: ex-@-local storage
          # M14-b: the binary state wire's magic byte + the frame's key byte (both 1 byte = 2
          # nibbles). M5: standalone has no wire and so no magic byte, but it still builds `pkeys`.
          *(["pkeys: hex.vec 2"] if standalone else
            ["wmagic: hex.vec 2", "pkeys: hex.vec 2"]),
          # M5: the keyboard poll's scratch, and the four PERSISTENT held-key flags. The flags are
          # the only cells besides the view state that the M1 reset must leave alone.
          *(standalone_scratch_decls(_PLASMA) if standalone else []),     # M8 C6: kb_w6, a 14-nibble kb_now
          *(_scrollcode.DECLS if _scroll_on else []),       # M8: the scrolling wall's wnoff save / slide
          # M8: the map page's state and scratch (doomfj.automap), on a map that has it
          *((AUTOMAP_STATE_DECLS + _automap.decls(_AUTOMAP)) if (standalone and _AUTOMAP is not None) else []),
          # M14-c: the player tic's scratch -- the signed 16.16 move magnitude, the
          # finesine index it is projected through, and the two 16.16 deltas
          *(["pmove: hex.vec 8", "pangt: hex.vec 8", "pangi: hex.vec 3",
             "pmvc: hex.vec 8", "pmvs: hex.vec 8",
             "pmvdx: hex.vec 8", "pmvdy: hex.vec 8"] if player_sim else []),
          # M7 P4.1: the strafe's side magnitude and its two deltas (the game tier's sim)
          *(["psid: hex.vec 8", "psdx: hex.vec 8", "psdy: hex.vec 8"] if standalone else []),
          # the shared affine-distance output of wall_x_range (consumed by wall_setup_sgn as
          # rw_distance-pre-abs). ⚠ CR-2026-08 (PJ-2) removed viewxa/viewxs/viewya/viewys from
          # here; `sgn_aff` is NOT dead with them -- it is the OUTPUT, read at 10 call sites.
          "sgn_aff: hex.vec 8",
          "viewz: hex.vec 8", "viewzw: hex.vec 8", "vz_set: hex.vec 1",
          "seg_v1x: hex.vec 8", "seg_v1y: hex.vec 8", "seg_v2x: hex.vec 8", "seg_v2y: hex.vec 8",
          "seg_segangle: hex.vec 8", "seg_a: hex.vec 8", "seg_b: hex.vec 8", "seg_c: hex.vec 8",  # perf #9
          "seg_texoff: hex.vec 8",
          "seg_texbase: hex.vec 5", "seg_texheight: hex.vec 4", "seg_tw: hex.vec 8", "seg_hm: hex.vec 3",
          "seg_light: hex.vec 2", "xb_ret: ;0",             # M12pp: xorby block fcall/fret return register
          *(["bbcl: hex.vec 8", "bbcb: hex.vec 8", "bbcr: hex.vec 8", "bbct: hex.vec 8",
             "bbvis: hex.vec 1", "bbtret: ;0"] if bbox_gate else []),   # M13-15M bbox wedge gate
          "ceilfix: hex.vec 8", "floorfix: hex.vec 8",
          "seg_ceil: hex.vec 8", "worldtop: hex.vec 8",     # M12pp: seg_ceil baked (pure); worldtop leaf-computed
          "seg_floor: hex.vec 8", "seg_plight: hex.vec 2",  # M13d2 plane bakes (pure floor_h + raw light + flat slices)
          "seg_ceilbase: hex.vec 5", "seg_floorbase: hex.vec 5",   # 5-nib flat slice offsets
          "visible: hex.vec 1", "x1: hex.vec 8", "x2: hex.vec 8", "rwa: hex.vec 8",
          "normalangle: hex.vec 8", "rw_distance: hex.vec 8", "scale: hex.vec 8", "scalestep: hex.vec 8",
          "rw_offset: hex.vec 8", "rw_centerangle: hex.vec 8", "x: hex.vec 8",
          "texcol: hex.vec 8", "cfrac0: hex.vec 4", "stepv: hex.vec 4", "base: hex.vec 5",
          "seg_ret: ;0",
          "top: hex.vec 8", "bottom: hex.vec 8",
          "y: hex.vec 2", "ret_reg: ;0",                    # M12oo trampoline: runtime row counter + shared return reg
          "frac: hex.vec 4", "v3: hex.vec 3", "idx: hex.vec 5", "cmidx: hex.vec 4",
          "lit: hex.vec 2", "base_reg: hex.vec 5", "step: hex.vec 4",
          "heightmask: hex.vec 3", "pixel_ret: ;0",
          # M13d2 pass-2b textured-plane registers (render_planes_spans sets these per span; draw_span reads them)
          "planeheight: hex.vec 8", "light: hex.vec 2", "flatbase: hex.vec 5",
          "basexscale: hex.vec 8", "baseyscale: hex.vec 8",   # per-frame R_ClearPlanes seeds (clear_leaf)
          "span_ret: ;0", "clear_ret: ;0",
          # M13opt2 span-scan state + classify scratch (globals shared by render_planes_spans + plane_col)
          "inspan: hex.vec 1", "spanR: hex.vec 2", "spanph: hex.vec 8", "spanfb: hex.vec 5",
          "spanlt: hex.vec 2", "spanx1: hex.vec 2", "cR: hex.vec 2", "cph: hex.vec 8", "cfb: hex.vec 5",
          "clt: hex.vec 2", "cexcl: hex.vec 2", "fstart: hex.vec 2",
          f"col_top: rep({cfg.VIEW_W}, i) hex.vec 8, 1", f"col_bottom: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          f"col_base: rep({cfg.VIEW_W}, i) hex.vec 8, 0", f"col_step: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          f"col_frac0: rep({cfg.VIEW_W}, i) hex.vec 8, 0", f"col_heightmask: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          f"col_light: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          # M13c3 per-column plane param arrays (8-nibble stride, written by store_col_field/8)
          f"col_cexcl: rep({cfg.VIEW_W}, i) hex.vec 8, 0", f"col_fstart: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          f"col_ceil_ph: rep({cfg.VIEW_W}, i) hex.vec 8, 0", f"col_floor_ph: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          f"col_plight: rep({cfg.VIEW_W}, i) hex.vec 8, 0", f"col_ceilbase: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          f"col_floorbase: rep({cfg.VIEW_W}, i) hex.vec 8, 0",
          # M13-raster/lines declare their OWN packed-byte `drawn` (stride 1, in their hotdata decls)
          # -- this shared nibble-vec (stride 4) declaration is for fb-mode/stream-mode only.
          # M13opt-P1 byte-exact early-out: count claimed columns; `full` short-circuits later (occluded) segs.
          "n_drawn: hex.vec 2", "full: hex.vec 1", f"vieww: hex.vec 2, {cfg.VIEW_W}",
          # M13-2S rung 3a: the per-column PLANE ATTRIBUTION state -- ONE byte per column holding the
          # claiming seg's plane-pair id (0 = not attributed yet), a stride-1 packed-byte array walked
          # in lockstep with `drawn`. `tsstop` = attribution can no longer change (every column done,
          # or the seg budget spent) -- the early-out that makes
          # the extra two-sided walk affordable.
          # M13-2S rung 3b: per column [chi][flo][tcnt][bcnt] (the window's exclusive-end row bounds
          # and the bytes used in its two pair buffers), plus the buffers themselves -- tcap bytes of
          # TOP pairs then bcap of BOTTOM blocks. A column can never hold more than VIEW_H pairs in
          # total (each pair advances the fill cursor by >= 1 row), so 2*VIEW_H bytes per side plus a
          # length trailer per block is a hard bound, not a guess.
      ]),
      ("banks", [
          *([             "pbase: hex.vec w/4", "pptr: hex.vec w/4",
             f"pval8: hex.vec {cfg.PID_BYTES * 2}",
             # n_tsv is TSV_NIBBLES (3; E1M7 4): the deg attribution budget is cfg.TSV_BUDGET (its max: 4095 =
             # DEG_PNEAR at 3), with never-binds ENFORCED by _assert_pnear_unbound -- see seg_pass1_leaf_body_ts
             "n_claimed: hex.vec 2", f"n_tsv: hex.vec {cfg.TSV_NIBBLES}", "tsstop: hex.vec 1",
             "tsbstop: hex.vec 1",              # V5-DROP-P2b: the budget-only latch
             # SMUDGE FIX part 2: the faces-spent latch. Declared under `lines` (NOT lines+steps,
             # CR-2026-08: the piece-seg call sites reference it in every plane_near build) --
             # a steps=0 build leaves it permanently 0, which matches the oracle: with
             # near_steps off, n_face never fills so the idle stop never fires.
             "fbspent: hex.vec 1",
             "viewh_stub: hex.vec 2, 100",
             f"cpid: hex.vec {cfg.PID_BYTES * 2}",
             # the UNATTRIBUTED-COLUMN WINDOW: every column < pmin or > pmax is attributed already
             "pmin: hex.vec 2, 0", f"pmax: hex.vec 2, {cfg.VIEW_W - 1}"]),
          # V3 step faces: the per-column WRITE-ONCE slots. `sfflag[x]` is one byte (nibble 0 = an
          # upper face is stored, nibble 1 = a lower one) so a column with no face costs ONE read on
          # the emit path; `sfslot[x]` holds [uy1][uy2][ucls][ly1][ly2][lcls] at a power-of-16 stride
          # so its byte offset is a whole-nibble shift. `n_face` is the per-frame SEG budget counter
          # (STEP_SEG_BUDGET) -- separate from n_tsv, because it must count only the boundaries that
          # actually pay a wall_scale_setup_m.
          # sfslot itself moved to the M13-hotdata block (T-HOTSLOTS) -- the layout comment
          # above still describes it; only its ADDRESS changed.
          *([
             "n_face: hex.vec 2", "seg_fmask: hex.vec 2",
             "seg_uh1: hex.vec 4", "seg_uh2: hex.vec 4",
             "seg_lh1: hex.vec 4", "seg_lh2: hex.vec 4",
             "seg_ucls: hex.vec 2", "seg_lcls: hex.vec 2",
             f"seg_bpid: hex.vec {cfg.PID_BYTES * 2}",  # V5: the boundary's baked BACK pair id
             stepcol]),
          # V4 THINGS: the per-column write-once SPRITE FRAGMENT. `sprflag[x]` is one byte (1 = slot
          # A, 2 = A and B, P10 G3: 3 = A, B and C) so a column without a sprite costs ONE read on the
          # emit path; `spslot[x]` holds, since M7 P1.4, [s][blk_lo][blk_hi] (P10 G1: + the clip
          # counts) for A at byte 0, for C at byte 4 (P10 G3) and for B at byte 8, at a
          # power-of-16 stride: the thing's slot id and the bank block. The thing's constants -- its
          # top row biased by 32768 (two bytes: a near sprite's top sits far above row 0) and its
          # light row -- are in `gpslot[s]`, written once per thing. `n_thing`/`tstop` are the
          # budget and its monotone early-out. spslot and gpslot live in the M13-hotdata block.
          *([
             "n_thing: hex.vec 2", "n_mon: hex.vec 2", "tstop: hex.vec 1", "thing_ret: ;0",
             "sp_x: hex.vec 8", "sp_y: hex.vec 8", "sp_z: hex.vec 8",
             "sp_left: hex.vec 8", "sp_w: hex.vec 8", "sp_hh: hex.vec 8",
             "sp_base: hex.vec 4", "sp_dw: hex.vec 2", "sp_lt: hex.vec 2",
             # M7 P3.1: the light class's SECOND byte, right behind `sp_lt` (`ltw` = 2, animated only)
             *(["sp_lt_hi: hex.vec 2"] if _ANIM else []),
             "sp_tzmax: hex.vec 8", "sp_mon: hex.vec 2",
             # M14-perf: the thing INDEX the hot load ran on, so the deferred cold load can read
             # its row after the reject. Declared unconditionally (it costs w/4 nibbles) because
             # `frame.thing_load_cold` externs it, and an extern with no global is an assembler
             # error even on the static path where the macro is never instantiated.
             "sp_ti: hex.vec w/4",
             "sp_tzmax2: hex.vec 8",             # 25M-CAP: the raised min-size depth bound
             "sp_base2: hex.vec 4",              # OPTION B: the low-res LD region base
             "n_hd: hex.vec 2", "hdfl: hex.vec 1",      # ... its budget counter + per-thing flag
             "degfl: hex.vec 1", "ballow: hex.vec 1",   # ... and the per-thing runtime flags
             "thfar: hex.vec 1",                 # SPR-NEAR: beyond the detail radius?
             *_mt_decls,                         # M14-e: the runtime table's state + point location
             sprbkt, rowmap, sprlight, sprbank] if _do_things else []),
          *([_lines_bake_bank(rm, cfg, asset_wad, lines_vz_classes, lines_bank_keys,
                              True)] if not ascode else []),
          *([bands_code] if ascode else []),
          *([lines_wstrip_txt] if lines_wstrip_txt else []),
          *([] if True else      # M13-hotdata: retired with the non-lines modes
            [tantoangle, slopediv_recip, slopediv_recip8, finesine, finetangent, viewangletox, xtoviewangle, tex, cm]),
          yslope, zlight, distscale, flat_table,        # M13d2 textured-floor LUTs + combined flat table
          # M8: the map page's producers (automap_cold_lines) -- LAST, after every table, so the ~90k ops of baked
          # page move no op of the renderer; reached only by the menu's `;mf_am`, and every path leaves by a jump
          *((["// M8 (doomfj.automap): the map page's producers, cold"] + _am_cold) if _am_cold else []),
          # the boot screen (init_screen + the palettes), cold: reached once, by the entry's `;io_boot`
          "// the boot screen: init_screen and the palettes (doomfj.screenwire), run once from the entry",
          *_boot_screen,
      ]),
    ]
    _texts = [(n, chr(10).join(g)) for n, g in _parts if g]
    if _hrt:                                       # M7 P5: every label the attacks' text reads is defined
        _p5_assert_labels(_texts)
    main = chr(10).join(t for _, t in _texts)
    return (_texts if return_parts else main)


# ── M1-HOIST: macro `@`-local STORAGE, promoted to named globals ─────────────────────────────────
# An `@`-local has no name outside its macro: it is one cell PER EXPANSION, so the assembler names
# it by the expansion path (`f<file>:l<line>:macro(arity)---local`). The M1 restore set is keyed on
# those, and they break on any line or arity drift -- 313 of 344 keys needed re-keying for LINE
# NUMBERS ALONE (2026-08-25). Promoting the storage to a global gives it a PERMANENT name, so the
# set stops naming anything positional.
#
# COSTS NOTHING. An `@`-local is already a baked constant address; a global is the same address with
# a name, so the emitted op is identical. `deg_gate` certifies exactly that -- byte-exact pixels AND
# op counts identical to the digit.
#
# ⚠ ONLY SOUND BECAUSE EVERY MACRO HERE IS INSTANTIATED ONCE. With one expansion, one cell either
# way. A macro with N live expansions would need a compile-time index (`base + i*dw`) instead of a
# shared cell; scratchpad/m1_hoist.py refuses those unless the caller has checked they may share.
#
# Generated by: python scratchpad/m1_hoist.py --file F --macro M --prefix P
def hoisted_scratch_decls(cfg=None) -> list:
    """The ex-@-local registers, hoisted to globals by M1. ONE definition (R6).

    It became a function when M4 made `p2_dpid` PID_NIBBLES wide: it was a module-level list, so
    `cfg` was not in scope and an f-string there is a NameError at IMPORT. `cfg` is optional so
    the nine no-arg callers in tests/fj/test_projection_kernels.py keep working unchanged."""
    cfg = cfg or Config()
    return [
        # ROUND 1: single-instantiation macros (exact by construction)
        "p2_cVH: hex.vec 8",
        "p2_cbufa: hex.vec w/4",
        "p2_cbufd: hex.vec w/4",
        "p2_cexcl: hex.vec 8",
        "p2_cw16: hex.vec 2, 16",
        "p2_dbot: hex.vec 8",
        "p2_dcexcl: hex.vec 2",
        "p2_dfstart: hex.vec 2",
        "p2_dgn: hex.vec 2",
        "p2_dgn2: hex.vec 2",
        "p2_dgn3: hex.vec 2",
        f"p2_dl1bp: hex.vec {cfg.PID_BYTES * 2}",
        "p2_dl1cls: hex.vec 2",
        "p2_dl1y1: hex.vec 2",
        "p2_dl1y2: hex.vec 2",
        f"p2_dl2bp: hex.vec {cfg.PID_BYTES * 2}",
        "p2_dl2cls: hex.vec 2",
        "p2_dl2y1: hex.vec 2",
        "p2_dl2y2: hex.vec 2",
        "p2_dlcnt: hex.vec 2",
        "p2_dlcol: hex.vec 2",
        "p2_dly1: hex.vec 2",
        "p2_dly2: hex.vec 2",
        f"p2_dpid: hex.vec {cfg.PID_BYTES * 2}",
        "p2_ds: hex.vec 2",                  # M7 P1.4: the fragment signature is (slot, block)
        "p2_dsb: hex.vec 2",
        "p2_dsblk: hex.vec 4",
        "p2_dsblkb: hex.vec 4",
        "p2_dscale: hex.vec 8",
        "p2_dsoff: hex.vec 2",
        "p2_dsstep: hex.vec 8",
        "p2_dtop: hex.vec 8",
        f"p2_du1bp: hex.vec {cfg.PID_BYTES * 2}",
        "p2_du1cls: hex.vec 2",
        "p2_du1y1: hex.vec 2",
        "p2_du1y2: hex.vec 2",
        f"p2_du2bp: hex.vec {cfg.PID_BYTES * 2}",
        "p2_du2cls: hex.vec 2",
        "p2_du2y1: hex.vec 2",
        "p2_du2y2: hex.vec 2",
        "p2_ducnt: hex.vec 2",
        "p2_ducol: hex.vec 2",
        "p2_duy1: hex.vec 2",
        "p2_duy2: hex.vec 2",
        "p2_dvalid: hex.vec 1",
        "p2_face_flags: hex.vec 2",
        "p2_fbufa: hex.vec w/4",
        "p2_fbufd: hex.vec w/4",
        "p2_fstart: hex.vec 8",
        "p2_gnrow: hex.vec 2",
        "p2_issky: hex.vec 2",
        "p2_lcol: hex.vec 2",
        "p2_lfl: hex.vec 1",
        "p2_ly1: hex.vec 2",
        "p2_ly2p1: hex.vec 2",
        "p2_one: hex.vec 2",
        "p2_s: hex.vec 2",
        "p2_sb: hex.vec 2",
        "p2_sblk: hex.vec 4",
        "p2_sblkb: hex.vec 4",
        "p2_skb: hex.vec 2",
        "p2_sliver_cap: hex.vec 2",
        "p2_sliver_w: hex.vec 2",
        "p2_soff: hex.vec 2",
        "p2_sprfl: hex.vec 2",
        "p2_ucol: hex.vec 2",
        "p2_ufl: hex.vec 1",
        "p2_uy1: hex.vec 2",
        "p2_uy2p1: hex.vec 2",
        "p2_wlen: hex.vec 2",
        "p2_wtc8: hex.vec 8",
        "p2_wtf8: hex.vec 8",
        "p2_xkey: hex.vec 4",
        # P10 G2: the column's BASES (frame.lines_base_split), their cache key and ditto shadows, the
        # sfbase pointer, and the effective ceiling pid the sky test reads
        "p2_basep: hex.vec w/4",
        f"p2_bcpid: hex.vec {cfg.PID_BYTES * 2}",
        f"p2_bfpid: hex.vec {cfg.PID_BYTES * 2}",
        f"p2_cbcpid: hex.vec {cfg.PID_BYTES * 2}",
        f"p2_cbfpid: hex.vec {cfg.PID_BYTES * 2}",
        f"p2_dbcpid: hex.vec {cfg.PID_BYTES * 2}",
        f"p2_dbfpid: hex.vec {cfg.PID_BYTES * 2}",
        f"p2_ecpid: hex.vec {cfg.PID_BYTES * 2}",
        # P10 G8: a stacked piece's sky flags and the column's sky pair ids (frame.lines_piece_sky)
        "p2_u1sk: hex.vec 2",
        "p2_u2sk: hex.vec 2",
        "p2_skyca: hex.vec w/4",
        "p2_skycd: hex.vec w/4",
        "tsf_base_p: hex.vec w/4",              # P10 G2: frame.ts_base_store's sfbase pointer
        "tsf_col_x: hex.vec 8",
        "tsf_cviewh1: hex.vec 8",
        "tsf_drawn_b: hex.vec w/4",
        "tsf_drawn_p: hex.vec w/4",
        "tsf_drawn_v: hex.vec 2",
        "tsf_face_cap: hex.vec 2",
        "tsf_face_dist: hex.vec 8",
        "tsf_face_norm: hex.vec 8",
        "tsf_face_scale: hex.vec 8",
        "tsf_face_scalestep: hex.vec 8",
        "tsf_frac_l1: hex.vec 8",
        "tsf_frac_l2: hex.vec 8",
        "tsf_frac_u1: hex.vec 8",
        "tsf_frac_u2: hex.vec 8",
        "tsf_out_y1: hex.vec 8",
        "tsf_out_y2: hex.vec 8",
        "tsf_row_a: hex.vec 8",
        "tsf_row_b: hex.vec 8",
        "tsf_sfflag_b: hex.vec w/4",
        "tsf_sfflag_p: hex.vec w/4",
        "tsf_sfflag_v: hex.vec 2",
        "tsf_sfslot_b: hex.vec w/4",
        "tsf_sfslot_p: hex.vec w/4",
        "tsf_slot_idx: hex.vec w/4",
        "tsf_step_l1: hex.vec 8",
        "tsf_step_l2: hex.vec 8",
        "tsf_step_u1: hex.vec 8",
        "tsf_step_u2: hex.vec 8",
        "tsf_wtl1: hex.vec 8",
        "tsf_wtl2: hex.vec 8",
        "tsf_wtu1: hex.vec 8",
        "tsf_wtu2: hex.vec 8",
        "ecl_ccy: hex.vec 2",
        "ecl_cmidx: hex.vec 4",
        "ecl_colr: hex.vec 2",
        "ecl_ctake: hex.vec 2",
        "ecl_ent_i: hex.vec 2",
        "ecl_full_hi: hex.vec 2",
        "ecl_full_lo: hex.vec 2",
        "ecl_n_ent: hex.vec 2",
        "ecl_ptr: hex.vec w/4",
        "ecl_spr_bot: hex.vec 2",
        "ecl_spr_top: hex.vec 2",
        "ecl_whi: hex.vec 2",
        "ecl_win_end: hex.vec 2",
        "ecl_win_hi: hex.vec 2",
        "ecl_win_lo: hex.vec 2",
        "ecl_wlen: hex.vec 2",
        "ecl_wlo: hex.vec 2",
        "ecl_y2r: hex.vec 2",
        "ws_angt: hex.vec 8",
        "ws_c1: hex.vec 1, 1",
        "ws_c2: hex.vec 1, 2",
        "ws_c4: hex.vec 1, 4",
        "ws_c6: hex.vec 1, 6",
        "ws_cang45: hex.vec 8, 0x20000000",
        "ws_cang90m1: hex.vec 8, 0x3FFFFFFF",
        "ws_mdir: hex.vec 1",
        "ws_nout: hex.vec 1",
        "ws_qout: hex.vec 1",
        "pos_dxv: hex.vec 10",
        "pos_dxv_mag: hex.vec 8",
        "pos_dyv: hex.vec 10",
        "pos_dyv_mag: hex.vec 8",
        "pos_p1: hex.vec 8",
        "pos_p2: hex.vec 8",
        "pos_signA: hex.vec 1",
        "pos_signB: hex.vec 1",
        "pos_sign_dxv: hex.vec 1",
        "pos_sign_dyv: hex.vec 1",
        "cpm_c_centeryfix: hex.vec 8",
        "cpm_c_viewh1: hex.vec 8",
        "cpm_consts_set: hex.vec 1",
        "cpm_prod: hex.vec 8",

        # ROUND 2 (under bisection): multi-instantiation macros sharing one cell each
        "trb_blk: hex.vec w/4",
        "trb_blk_const: hex.vec w/4",
        "trb_bucket: hex.vec 4",
        "trb_bucket_h: hex.vec 8",
        "trb_cbound: hex.vec 8",
        "trb_climit: hex.vec 2",
        "trb_col_x: hex.vec 8",
        "trb_drawn_b: hex.vec w/4",
        "trb_drawn_p: hex.vec w/4",
        "trb_drawn_v: hex.vec 2",
        "trb_dthp: hex.vec 8",
        "trb_dtis: hex.vec 8",
        "trb_dtx1: hex.vec 8",
        "trb_dtx2: hex.vec 8",
        "trb_dtyt: hex.vec 8",
        "trb_dvis: hex.vec 1",
        "trb_dw_max: hex.vec 2",
        "trb_frac_u: hex.vec 8",
        "trb_negx1: hex.vec 8",
        "trb_run_last: hex.vec 2",
        "trb_shade_row: hex.vec 2",
        "trb_slot_flag: hex.vec 2",
        "trb_slot_ofs: hex.vec w/4",
        "trb_sprflag_b: hex.vec w/4",
        "trb_sprflag_p: hex.vec w/4",
        "trb_sprflag_v: hex.vec 2",
        "trb_tab_idx: hex.vec w/4",
        "trb_tbl_b: hex.vec w/4",
        "trb_tbl_p: hex.vec w/4",
        "trb_thpx: hex.vec 8",
        "trb_tistep: hex.vec 8",
        "trb_tx1: hex.vec 8",
        "trb_tx2: hex.vec 8",
        "trb_tytop: hex.vec 8",
        "trb_u: hex.vec 8",
        "trb_vis: hex.vec 1",
        "trb_y0: hex.vec 8",
        "wxr_adup: hex.vec 8",
        "wxr_ang1: hex.vec 8",
        "wxr_ang2: hex.vec 8",
        "wxr_c2clip: hex.vec 8, 0x40000000",
        "wxr_cclip: hex.vec 8, 0x20000000",
        "wxr_cnegclip: hex.vec 8, 0xE0000000",
        "wxr_diff: hex.vec 8",
        "wxr_sgn_b: hex.vec 8",
        "wxr_span: hex.vec 8",
        "wxr_tspan: hex.vec 8",
        "wxr_tx1: hex.vec 8",
        "wxr_tx2: hex.vec 8",
        "pth_ang: hex.vec 8",
        "p2_sffp: hex.vec w/4",
        "p2_prodc: hex.vec 8",
        "p2_prodf: hex.vec 8",
        "p2_stepc: hex.vec 8",
        "p2_stepf: hex.vec 8",
        "p2_sfsp: hex.vec w/4",
        "p2_spfp: hex.vec w/4",
        # idea 16 (2026-09-03): the loader dirty flags -- 1 while the load2/spr_load output
        # registers may be nonzero. A clean no-piece column skips the zero preambles. Declared
        # LAST-ish so the addition shifts as few sibling registers as possible (v1 sat mid-list
        # and the ripple killed the median).
        "p2_ldirty: hex.vec 1",
        # ts-idea 1: the per-seg lip modes (fmask-1 per side), hoisted out of four per-column
        # sites in ts_step_faces.
        "tsf_lip_u: hex.vec 1",
        "tsf_lip_l: hex.vec 1",
        "p2_sdirty: hex.vec 1",
        "p2_sspp: hex.vec w/4",
        "pth_dbound: hex.vec 8",
        "pth_dtest: hex.vec 8",
        "pth_c_centerxfix: hex.vec 8",
        "pth_c_centeryfix: hex.vec 8",
        "pth_c_viewh: hex.vec 8",
        "pth_c_vieww: hex.vec 8",
        "pth_cproj: hex.vec 8",
        "pth_czlim: hex.vec 8",
        "pth_gxt: hex.vec 8",
        "pth_gyt: hex.vec 8",
        "pth_gzt: hex.vec 8",
        "pth_one16: hex.vec 8",
        "pth_sin_idx: hex.vec 3",
        "pth_tmp: hex.vec 8",
        "pth_tr_x: hex.vec 8",
        "pth_tr_y: hex.vec 8",
        "pth_trig_cached: hex.vec 1",
        "pth_tx: hex.vec 8",
        "pth_tx_abs: hex.vec 8",
        "pth_tx_left: hex.vec 8",
        "pth_tx_right: hex.vec 8",
        "pth_tz: hex.vec 8",
        "pth_tz_lim: hex.vec 8",
        "pth_vcos: hex.vec 8",
        "pth_vsin: hex.vec 8",
        "pth_xscale: hex.vec 8",
        "ssc_ceil_end: hex.vec 2",
        "ssc_rcbufa: hex.vec w/4",
        "ssc_rcbufd: hex.vec w/4",
        "ssc_rfbufa: hex.vec w/4",
        "ssc_rfbufd: hex.vec w/4",
        "ssc_rlo2: hex.vec 2",
        "ssc_ucnt2: hex.vec 1",
        "ssc_win_end: hex.vec 2",
        "ssc_win_lo: hex.vec 2",
        "ssc_zero_row: hex.vec 2",
        "ssf_cviewh: hex.vec 2",
        "ssf_floor_end: hex.vec 2",
        "ssf_floor_lo: hex.vec 2",
        "ssf_fstart2: hex.vec 2",
        "ssf_lcnt2: hex.vec 1",
        "ssf_rcbufa: hex.vec w/4",
        "ssf_rcbufd: hex.vec w/4",
        "ssf_rfbufa: hex.vec w/4",
        "ssf_rfbufd: hex.vec w/4",
        "ssf_win_end: hex.vec 2",
        "ssf_win_lo: hex.vec 2",
        "wss_scale2: hex.vec 8",
        "wss_visang1: hex.vec 8",
        "wss_visang2: hex.vec 8",
        "sst_diff: hex.vec 8",
        "sst_quot: hex.vec 8",
        "sst_rem: hex.vec 8",
        "sst_span: hex.vec 8",
        # ── M7 P1.4: the sprite fragment as (slot, block) ──────────────────────────────────────
        # the record's slot write (frame.thing_record_body) -- gps_nslot is FRAME STATE (the next
        # slot id), 0 at every frame start, which is why it must be in the restore sets
        "gps_nslot: hex.vec 2",
        "gps_s_rec: hex.vec 2",
        "gps_sidx: hex.vec w/4",
        "gps_sbase: hex.vec w/4",
        "gps_ptr: hex.vec w/4",
        "gps_yb8: hex.vec 8",
        "gps_boff: hex.vec w/4",            # frame.blk_addr's alone; nibbles 0-2 and 7 stay 0
        # the emit's derive (stream.frag_derive) -- gps_cur_s is FRAME STATE too (the slot whose
        # constants gps_y0 / gps_lr hold), and a stale one draws the previous frame's rows
        "gps_cur_s: hex.vec 2",
        "gps_ridx: hex.vec 4",              # M7 P1.6: A's rowmap index, [row lo][row hi][bucket]
        "gps_y0: hex.vec 4",
        "gps_lr: hex.vec 2",
        "gps_b: hex.vec 2",                 # M7 P1.6: the cached slot's bucket (the rowmap's row)
        "gps_r0: hex.vec 4",                # 4 wide, written 2: the high byte stays 0 for add4
        "gps_last: hex.vec 4",
        "gps_cvh: hex.vec 4",
        "gps_ybase: hex.vec 4",
        "gps_top: hex.vec 4",
        "gps_sy1: hex.vec 4",
        "gps_sy2: hex.vec 4",
        "gps_smidx: hex.vec 4",
        # the walkers (stream.frag_runs / frag_runs_win)
        "gps_rel: hex.vec 4",               # 4 wide, written 2 (see gps_r0)
        "gps_yabs: hex.vec 4",
        "gps_wptr: hex.vec w/4",
        "gps_wlo4: hex.vec 4",
        "gps_whi4: hex.vec 4",
        # the second fragment's derived rows, kept while the first is derived (V4b)
        "gpsb_ybase: hex.vec 4",
        "gpsb_top: hex.vec 4",
        "gpsb_sy1: hex.vec 4",
        "gpsb_sy2: hex.vec 4",
        "gpsb_smidx: hex.vec 4",
        "gpsb_ptr0: hex.vec w/4",
        "gpsb_ridx: hex.vec 4",             # M7 P1.6: B's, kept across A's derive
        # P10 G1: the fragments' clip windows (stream.frag_clip / frag_clamp), B's two run windows beside A, the loaded
        # snapshots and their ditto shadows, and the record's snapshot pointer and byte (frame.rec_clip_read)
        "gps_ct: hex.vec 2",
        "gps_cb: hex.vec 2",
        "gps_cut: hex.vec 1",
        "gpsb_ct: hex.vec 2",
        "gpsb_cb: hex.vec 2",
        "gpsb_cut: hex.vec 1",
        "ecl_bwlo: hex.vec 2",
        "ecl_bwhi: hex.vec 2",
        "p2_sc: hex.vec 2",
        "p2_scb: hex.vec 2",
        "p2_dsc: hex.vec 2",
        "p2_dscb: hex.vec 2",
        "trb_clip_p: hex.vec w/4",
        "trb_clip_v: hex.vec 2",
        # P10 G3: slot C -- the loaded fragment and snapshot, their ditto shadows, and the emit's derived rows, clip
        # window, presence flag and composited window (stream.emit_region_c)
        "p2_s3: hex.vec 2",
        "p2_sblk3: hex.vec 4",
        "p2_scc: hex.vec 2",
        "p2_ds3: hex.vec 2",
        "p2_dsblk3: hex.vec 4",
        "p2_dscc: hex.vec 2",
        "gpsc_has: hex.vec 1",
        "gpsc_ybase: hex.vec 4",
        "gpsc_top: hex.vec 4",
        "gpsc_sy1: hex.vec 4",
        "gpsc_sy2: hex.vec 4",
        "gpsc_smidx: hex.vec 4",
        "gpsc_ptr0: hex.vec w/4",
        "gpsc_ridx: hex.vec 4",
        "gpsc_ct: hex.vec 2",
        "gpsc_cb: hex.vec 2",
        "gpsc_cut: hex.vec 1",
        "gpsc_w1: hex.vec 2",
        "gpsc_w2: hex.vec 2",
        # P11: the shared third-slot painter's window (stream.emit_region_c -> emit_col_lines' erc leaf)
        "erc_lo: hex.vec 2",
        "erc_hi: hex.vec 2",
        # P11 (c)+(d): the ledge test (frame.ledge_box / ledge_test) -- a thing's clamped box, and the test's registers
        "trb_ylo1: hex.vec 2",
        "trb_yhi1: hex.vec 2",
        "lb_t: hex.vec 8",
        "lb_c: hex.vec 8",
        "lt_y: hex.vec 2",
        "lt_top: hex.vec 2",
        "lt_bot: hex.vec 2",
        "lt_b: hex.vec w/4",
        "lt_p: hex.vec w/4",
        "lt_idx: hex.vec w/4",
        "srd_csh10: hex.vec 2, 10",
        "srd_csh5: hex.vec 2, 5",
        "srd_csh6: hex.vec 2, 6",
        "srd_csh8: hex.vec 2, 8",
        "srd_den_norm: hex.vec 8",
        "srd_num_wide: hex.vec 14",
        "srd_prod: hex.vec 14",
        "srd_recip: hex.vec 6",
        "srd_recip_wide: hex.vec 14",
        "srd_shift_nibs: hex.vec 2",
        "sga_anglea: hex.vec 8",
        "sga_angleb: hex.vec 8",
        "sga_cang90: hex.vec 8, 0x40000000",
        "sga_csmax: hex.vec 8, 0x400000",
        "sga_csmin: hex.vec 8, 0x100",
        "sga_den: hex.vec 8",
        "sga_num: hex.vec 8",
        "sga_qneg: hex.vec 1",
        "sga_sin_idx: hex.vec 3",
        "sga_sinv: hex.vec 8",
        # ── proj.point_to_angle (x4 expansions) ──────────────────────────────────────────────
        # CR 2026-08-25: this macro was believed unhoistable. It was not -- m1_hoist.py appended
        # declarations it declined to hoist AFTER the body, and point_to_angle's last body line is
        # its terminal label `done:`, so data words landed in the fall-through EXIT. The six-run
        # bisect measured the TOOL. Fixed there; these are the registers it always could have taken.
        "pta_c1: hex.vec 1, 1",
        "pta_c2: hex.vec 1, 2",
        "pta_c4: hex.vec 1, 4",
        "pta_c6: hex.vec 1, 6",
        "pta_den: hex.vec 8",
        "pta_dx: hex.vec 8",
        "pta_dy: hex.vec 8",
        "pta_num: hex.vec 8",
        "pta_oct_idx: hex.vec 1",
        "pta_slope_idx: hex.vec 3",
        "pta_tan_base: hex.vec 8",
    ]


def hoisted_scratch_fj(cfg=None) -> str:
    """`hoisted_scratch_decls` as fj text, for any program that expands these macros STANDALONE.

    The macros now name these registers in their `<` lists, so a program that expands one but
    does not emit the `state` part fails to assemble ("Can't evaluate label pos_dxv"). The
    shipped build gets them via the state part; tests get them from here, so there is ONE
    source (R6) and a new hoist cannot leave the tests behind.
    """
    return NLJ.join(hoisted_scratch_decls(cfg)) + NLJ


def write_program_files(parts, outdir, mapname: str = "e1m1") -> list:
    """Write the emitted parts as SEPARATE .fj files and return them in ASSEMBLE ORDER.

    The generated program is ~4.76M lines, of which the actual program is ~58. Splitting it
    keeps the huge machine-written regions (LUT/dispatch tables, per-seg constant blocks, the
    BSP walk, the baked banks) out of the file a human opens to read the program.

    ⚠ ORDER IS THE CONTRACT. fj top-level labels are global, so N files assembled in this order
    are exactly equivalent to their concatenation -- which is byte-identical to the previous
    single file. Do NOT sort or reorder these paths: the parts are emitted in address order and
    the program's baked address constants depend on it.
    """
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, (name, text) in enumerate(parts):
        p = out / ("%s_%02d_%s.fj" % (mapname.lower(), i, name))
        p.write_text(text, encoding="utf-8")
        paths.append(p)
    return paths


LINES_HALF_SLOTS = 1 + 2 * (MAX_BANDS // 2)   # per half-window list: [count] + <=32 x 2-byte pairs


def _band_pair_lists(rm, cfg, asset_wad, vz_classes: dict, key_ids, ft1: bool = False):
    """The SSOT pair-list producer both band representations bake from: for every (viewz class,
    bank key), the asc then desc half-window [absolute y2, final colour] lists — class-major,
    key, half order, which IS the vpb_walk id order (id = (class*nkeys + key)*2 + half)."""
    colormap = asset_wad.colormap()
    flatcache: dict = {}
    H, CY = cfg.VIEW_H, cfg.CENTERY
    lists = []
    for vz in vz_classes:
        from doomfj.fixedpoint import _signed as _sgn
        vzs = _sgn(vz, 32)
        for (h, light, base, flatname) in key_ids:
            ph = abs((h << 16) - vzs)
            lvl = max(0, min(15, light >> 4))
            # M13-FT1: the flat's DIAGONAL texels -- band ordinal j takes texel strip[j & 63]
            # instead of every band sharing the flat's single base texel. Costs ZERO runtime ops
            # (it only changes which byte is baked), and gives the floor real depth-varying texel
            # colour on top of the distance shading. Sampling by band ORDINAL (not world u,v) is
            # what keeps it free -- see docs/plan-w2-ft1.md for the honest scope statement.
            strip = None
            if ft1:
                tx = rm._flat_texels(asset_wad, flatname, flatcache)
                strip = [tx[(i * 64 + i) % len(tx)] for i in range(64)]
            for rows in (list(range(0, CY)), list(range(CY, H))):
                zidx = rm._zidx_band_walk(ph, rows)
                zrows = [rm.zlight[lvl][z] for z in zidx]
                pairs, ordinal, prev_z = [], 0, None
                for k, zr in enumerate(zrows):
                    y2 = rows[k] + 1
                    if prev_z is not None and zr != prev_z:
                        ordinal += 1
                    prev_z = zr
                    colr = (colormap[zr][strip[ordinal & 63]] if ft1 else colormap[zr][base])
                    if pairs and pairs[-1][1] == colr:
                        pairs[-1][0] = y2
                    else:
                        pairs.append([y2, colr])
                lists.append([tuple(pr) for pr in pairs])
    return lists


def _sky_pair_lists(rm, asset_wad, cfg):
    """The sky lists in vpb_walk id order (u-major, asc then desc), mirroring _lines_sky_bank's
    half() exactly — SKY_BANK_MUL*tw entries of u so skybase+skyoff never needs a mask."""
    tex = rm._wall_texture(asset_wad, "SKY1", {}, wall_mode="textured")
    if tex is None:
        return []
    _texels, _th, tw = tex
    H, CY = cfg.VIEW_H, cfg.CENTERY
    out = []

    def half(u, y0, y1):
        pairs, prev = [], None
        for y in range(y0, y1):
            c = rm.sky_texel_u(asset_wad, {}, u, y)
            if c != prev:
                if prev is not None:
                    pairs[-1][0] = y
                pairs.append([y1, c])
                prev = c
        return [tuple(pr) for pr in pairs]

    for u in range(SKY_BANK_MUL * tw):
        out.append(half(u, 0, CY))
        out.append(half(u, CY, H))
    return out


def _lines_bake_bank(rm, cfg, asset_wad, vz_classes: dict, key_ids: dict,
                     ft1: bool = False) -> str:
    """M13-bakedbands: the compile-time band-list bank. For every (viewz class, (h,light,base))
    pair, both half-window lists ([0,centery) asc + [centery,H) desc) with entries
    [y2_absolute:1B][final_colour:1B], grouped by FINAL colour (adjacent zrows sharing a colour
    merge -- identical pixels, fewer pairs). The lists come from `_band_pair_lists` -- the SAME
    SSOT walk the bands-as-code tier bakes from, itself mirroring the fj runtime build
    (rm._zidx_band_walk + zlight + colormap) -- so frames are byte-identical to the
    runtime-built ones. Layout: list (class,key) at (class*len(keys)+key)*130 dw; asc half at +0
    ([n][pairs]), desc half at +65 dw."""
    half = LINES_HALF_SLOTS
    out = [f"// M13-bakedbands: {len(vz_classes)} viewz classes x {len(key_ids)} keys, 130 dw/list",
           "vpbank:"]
    for pairs in _band_pair_lists(rm, cfg, asset_wad, vz_classes, key_ids, ft1):
        assert len(pairs) <= MAX_BANDS // 2, f"half list overflow: {len(pairs)}"
        cell = [len(pairs)] + [b for pr in pairs for b in pr]
        for b in cell:
            out.append(f";{b:#x} * dw")
        for _ in range(half - len(cell)):
            out.append(";0 * dw")
    return NLJ.join(out) + NLJ


def _lines_wall_strips(rm, asset_wad, cmap, lds, sds, secs, wall_mode, colormap, lrow):
    """M13-W2S: per-seg RUN-MERGED wall colour strips + their bank text.

    Each one-sided seg's 16-texel strip (the shared `_tiny_wall_canvas` reduction, R6) is
    colormapped at its sector's light level and then run-merged into entries
    `[cum_band:1][colour:1]` -- cum_band is the CUMULATIVE band index (1..16) at which the colour
    changes, so the emit computes `y2 = top + ((cum*h) >> 4)` with no divide. Segs whose strip is
    one flat colour (83 of 575 on E1M1) collapse to a single entry, i.e. exactly today's W1 cost.
    Returns (offsets_by_seg, bank_text); STRIDE dw per seg keeps the offsets baked constants."""
    STRIDE = 1 + 2 * 16                       # [n][ (cum,colour) x <=16 ]
    cache = {}
    off_by_seg, lines_out, k = {}, ["// M13-W2S: per-seg run-merged wall colour strips", "wstrips:"], 0
    for si, seg in enumerate(cmap.segs):
        if lds[seg.linedef].back != -1:
            continue
        sd = sds[lds[seg.linedef].front if seg.side == 0 else lds[seg.linedef].back]
        sec = rm._seg_sector(lds, sds, secs, seg)
        lr = lrow(sec.light)
        tex = rm._wall_texture(asset_wad, sd.middle, cache, wall_mode=wall_mode)
        if tex is None:
            cols = [colormap[lr][WALL_BG]]
        else:
            texels, th, _tw = tex
            cols = [colormap[lr][texels[i]] for i in range(min(16, len(texels)))]
        runs = []
        for j, c in enumerate(cols):
            if runs and runs[-1][1] == c:
                runs[-1][0] = j + 1
            else:
                runs.append([j + 1, c])
        runs[-1][0] = 16                      # the last run always reaches the wall bottom
        off_by_seg[si] = k * STRIDE
        body = [len(runs)] + [b for r in runs for b in r]
        for b in body:
            lines_out.append(f";{b:#x} * dw")
        for _ in range(STRIDE - len(body)):
            lines_out.append(";0 * dw")
        k += 1
    return off_by_seg, NLJ.join(lines_out) + NLJ


def _lines_mode_decls(cfg, rm, asset_wad, vz_classes: dict, key_ids: dict,
                      w2s: bool = False) -> list[str]:
    """M13-lines decls, post-bakedbands: the baked bank + the frame's bank pointer. No
    build_bands, no recip32, no built-flags, no planeheight math, no yslope table -- the lists
    are static data. `drawn` stays the stride-1 packed byte; wedge registers shared-named with
    raster/proj."""
    return [
        "seg_lit: hex.vec 2",                          # the W1 wall's fully-baked constant lit byte
        "seg_lit2: hex.vec 2",                         # W1R-2C: ... and its SECOND colour byte
        "seg_w1rf: hex.vec 1",                         # W1R-FLAT: this wall stays one flat tone
        "w1rslv: hex.vec 1",                           # 25M-CAP: runtime sliver twin of seg_w1rf
        "wnoff: hex.vec 4",                            # W1R-ANCHOR: the per-frame column offset
        "wnt: hex.vec 10", "wnt2: hex.vec 10",         # ... and its widened scratch
        "seg_litf: hex.vec 2",                         # ... and the unbrightened sliver tone
        "gnrow2: hex.vec 2",                           # W1R-LOD: the fine 2-px group key
        "gnrow3: hex.vec 2",                           # ... and the coarse 8-px one
        # V5: the current column's stacked boundary pieces (GLOBALS so emit_region's windowed
        # splices reach them without threading 18 parameters through every signature)
        "ucnt: hex.vec 2", "u1y1: hex.vec 2", "u1y2: hex.vec 2", "u1cls: hex.vec 2",
        f"u1bp: hex.vec {cfg.PID_BYTES * 2}", "u2y1: hex.vec 2", "u2y2: hex.vec 2",
        "u2cls: hex.vec 2", f"u2bp: hex.vec {cfg.PID_BYTES * 2}",
        "lcnt: hex.vec 2", "l1y1: hex.vec 2", "l1y2: hex.vec 2", "l1cls: hex.vec 2",
        f"l1bp: hex.vec {cfg.PID_BYTES * 2}", "l2y1: hex.vec 2", "l2y2: hex.vec 2",
        "l2cls: hex.vec 2", f"l2bp: hex.vec {cfg.PID_BYTES * 2}",
        "seg_wstrip: hex.vec w/4", "wstripbase: hex.vec w/4",   # M13-W2S strip bank
        "seg_cvpidx: hex.vec w/4", "seg_fvpidx: hex.vec w/4",   # baked dw-offsets into the bank
        f"seg_pid: hex.vec {cfg.PID_BYTES * 2}",         # M13-2S rung 3a: baked plane-pair id (1-based)
        "vzbank: hex.vec w/4",                         # set per frame by the player-subsector block
        "vzcbase: hex.vec w/4",                        # M13-15M: the as-code per-frame class base ID
        # M13-splitxb: part-1/part-2 shared state + the rest-block gate
        "proceed: hex.vec 1", "dbase: hex.vec w/4", "dptr: hex.vec w/4", "dval8: hex.vec 2",
        "seg_ret2: ;0",
        "drawn:" + NLJ + NLJ.join(";0 * dw" for _ in range(cfg.VIEW_W)),
        "wrej: hex.vec 1", "wqa: hex.vec 1", "wna: hex.vec 1", "wqb: hex.vec 1", "wnb: hex.vec 1",
        "wex: hex.vec 8", "wey: hex.vec 8", "weyx: hex.vec 8", "wexy: hex.vec 8",
    ]

STEP_SLOT_STRIDE = 16      # bytes per column in `sfslot`, at the DEFAULT pid width. Rounded to a
                           # POWER OF 16 so the per-column byte offset is a whole-nibble shift
                           # (`hex.shl_hex w/4, SLOT_SHIFT, idx`) rather than a mul_const (~72@).
                           # ⚠ THE "6 used" THIS COMMENT USED TO CLAIM IS V3-ERA AND WRONG NOW.
                           # V5 stores TWO pieces per group and added the bpid byte, so a slot is
                           # 2 groups x 2 pieces x 4 bytes (fy1, fy2, cls, bpid) = 16 of 16 --
                           # COMPLETELY FULL. A wider pid makes a piece 5 bytes and the stride has
                           # to go to 256; `Config.SLOT_SHIFT` is the derivation, and it is 1 here.
STEP_COL_STRIDE = 256      # ... and bytes per light class in `stepcol`, same whole-nibble reason.


def _lines_step_bank(rm, asset_wad, cfg, cmap, lds, sds, secs, w1r=False, has_sky=False,
                     seg_secs=None):
    """V3 — the step-face SHADE bank, plus the (lightnum, units) -> class map the segs bake.

    A step face is flat-shaded: one palette index for the whole run. But it still takes DOOM's
    scalelight row for its own on-screen height, exactly as a wall column does (near reads
    brighter), and that row is `wall_light_row(lightnum, h, units)` — a pure function of two
    COMPILE-TIME per-seg facts and the run's clipped height. So the whole thing bakes: one
    `STEP_COL_STRIDE`-byte row per class, indexed by h.

    ⚠ `STEP_FACE_BASE` (96), NOT `WALL_BG` (4). A palette INDEX carries no brightness ordering you
    can guess at — DOOM's ramp puts 4 near WHITE, and the first version of this blew every face out
    (the same bug as V1's confetti grain, twice).

    Values come from `ReferenceModel.wall_light_row`, so oracle and fj cannot drift (R6)."""
    colormap = asset_wad.colormap()
    cls_of: dict = {}
    # M2-R3: `seg_secs(seg)` yields one sector list per state of that seg's door (just `secs` when
    # no door moves it), so a door's face class exists at EVERY height it can stop at. The seg
    # bakes `seg_ucls` per state from this same map; a missing class is a KeyError at emit, but
    # only because both sides enumerate states the same way.
    for seg in cmap.segs:
        ld = lds[seg.linedef]
        if ld.back == -1:
            continue
        for sv in (seg_secs(seg) if seg_secs else [secs]):
            fsec = rm._seg_sector(lds, sds, sv, seg)
            bsec = sv[sds[ld.back if seg.side == 0 else ld.front].sector]
            ln = rm.wall_lightnum(fsec.light, 0)
            # V5-DROP: lips (mode 2) collapse to units=1; risers keep their true delta (R6:
            # exactly the keys the seg bakes below)
            um, lm = rm.v5_side_modes(fsec, bsec, has_sky)
            if um:
                cls_of.setdefault((ln, max(1, fsec.ceil_h - bsec.ceil_h)), len(cls_of))
            if lm:
                cls_of.setdefault((ln, max(1, bsec.floor_h - fsec.floor_h)), len(cls_of))
    assert len(cls_of) * STEP_COL_STRIDE <= 0x10000, f"step classes overflow the 4-nibble index: {len(cls_of)}"
    out = [f"// V3 step-face shades: {len(cls_of)} (light, wall-units) classes x "
           f"{STEP_COL_STRIDE} dw, indexed class<<8 | height", "stepcol:"]
    for (ln, units) in cls_of:                      # insertion order == class index
        row = [0] * STEP_COL_STRIDE
        for h in range(1, cfg.VIEW_H + 1):
            lr = rm.wall_light_row(ln, h, units)
            # M13-W1R-FACES: the W1R tier splits faces into randomized runs at emit time, so
            # the baked byte pre-brightens exactly like seg_lit (colormap headroom, R44) --
            # mirrors the oracle's `_face_paint` (R6).
            if w1r:
                lr = max(0, lr - rm.W1R_BASE_BRIGHTEN)
            row[h] = colormap[lr][STEP_FACE_BASE]
        out += [f";{v:#x} * dw" for v in row]
    return NLJ.join(out) + NLJ, cls_of


SPR_BLOCK_STRIDE = 64      # V4-HD: cap 24 needs 3+48 bytes -- was 32 at cap 12.
                           # V4: dw per baked sprite-column block -- [n][ (rel,texel) x <=cap ] with
                           # SPRITE_RUN_CAP = 12 needs 25.
                           # ⚠ EXACTLY 64 since M7 P1.4 (asserted below): 64 ops x 64 bits = 16^3
                           # bits, so a block's address is its index's four nibbles placed at nibble
                           # 3 (frame.blk_addr), and every address inside a block agrees in nibbles
                           # >= 3 -- which is what lets a block's later reads re-arm three nibbles
                           # (frame.read3_and_inc). `pad 64` before `sprbank:` keeps the bank on it.
assert SPR_BLOCK_STRIDE == 64, "frame.blk_addr / frame.arm3 are built for 64-op sprite blocks"
SPR_SLOT_STRIDE = 16       # ... and bytes per column in `spslot`: two fragments, A and B (below) --
                           #     a power of 16 so the per-column byte offset is a whole-nibble shift.
SPR_THING_SLOTS = 256      # M7 P1.4: fragment slot ids are ONE byte, 1..255 (0 = no fragment) --
SPR_THING_SLOT_BYTES = 4   #     `gpslot` holds SPR_THING_SLOT_FIELDS per id -- byte 3 since M7 P1.6:
                           #     the thing's bucket, the rowmap's row (stream.frag_derive's)
# M7 P1.4 -- THE TWO SLOT LAYOUTS, each stated once here. The fj sides are literals: the record
# writes both (frame.thing_record_body), the emit reads a column's fragments (frame.lines_spr_load)
# and the derive reads a thing's slot (stream.frag_derive); tests/host/test_sprite_column.py holds
# every one of those literals -- offsets, field order, bias -- to these names.
# P10 G1: a fragment's 4th byte is the record's snapshot of the column's sfflag byte (frame.rec_clip_read) -- the nearer pieces'
# counts, from which the emit clips the fragment (stream.frag_clip)
SPR_FRAG_FIELDS = ("slot id", "block lo", "block hi", "clip counts")   # a fragment in `spslot`, byte by byte
SPR_FRAG_BYTES = len(SPR_FRAG_FIELDS)
SPR_SLOT_B_BYTE = 8        # fragment B's first byte in its column's slot; A's is byte 0
SPR_SLOT_C_BYTE = 4        # P10 G3: the THIRD fragment, C, between them (frame.thing_record_body, lines_spr_load)
SPR_THING_SLOT_FIELDS = ("y0 lo", "y0 hi", "light row", "bucket")   # `gpslot`, byte by byte
SPR_THING_Y0_BIAS = 1 << 15   # y0 is stored biased, in two bytes: a tall NEAR sprite's top sits far
                              # above row -128, and a one-byte bias WRAPPED (M13-15M)
assert SPR_FRAG_BYTES <= SPR_SLOT_B_BYTE <= SPR_SLOT_STRIDE - SPR_FRAG_BYTES
assert SPR_FRAG_BYTES <= SPR_SLOT_C_BYTE <= SPR_SLOT_B_BYTE - SPR_FRAG_BYTES     # A | C | B, no overlap
assert len(SPR_THING_SLOT_FIELDS) <= SPR_THING_SLOT_BYTES


def check_slot_ids(n_drawable, n_pools, n_drops, cfg):
    """M7 P1.4: a fragment names its thing by a ONE-BYTE slot id, 1..255 (0 = no fragment), one per
    thing the frame accepts -- and every drawable thing is visited at most once a frame (baked or
    listed, never both: the emitter's M14.5 control). A wrapped id would hand one thing's top row and
    light to another's columns: wrong pixels, no crash.
    M8 F1.4 (docs/f1-big-map-widths.md section 1): the things one frame can hold are the drawable
    things a game has (`n_drawable`: one skill's in the tier with skills), the runtime pools
    (`n_pools`: fireballs, puffs and blood) and the drops of the dead (`n_drops`). A map whose sum
    passes 255 takes a per-frame cap (`cfg.SPR_SLOT_CAP`, MAP_CONFIG; frame.thing_record_body and
    the oracle's `n_slots`), which bounds the ids by construction; a cap of 0 asks the sum to fit."""
    cap = cfg.SPR_SLOT_CAP
    assert 0 <= cap < SPR_THING_SLOTS, (
        "SPR_SLOT_CAP %d: the fragment's one-byte slot id holds %d" % (cap, SPR_THING_SLOTS - 1))
    n_things = n_drawable + n_pools + n_drops
    assert cap or n_things < SPR_THING_SLOTS, (
        "%d things a frame can hold (%d drawable + %d pool + %d drops): the fragment's one-byte slot id "
        "holds %d -- give the map a SPR_SLOT_CAP (config.MAP_CONFIG; docs/gp-sprite-column.md risk 5, "
        "docs/f1-big-map-widths.md section 1)" % (n_things, n_drawable, n_pools, n_drops, SPR_THING_SLOTS - 1))


def sprite_bank_header():
    """The lines that open the sprite bank: its comment, the `pad` that puts `sprbank` on a whole
    block -- 64 ops = 16^3 bits, what the bank's 3-nibble reads need (M7 P1.4; fj's `pad n` aligns
    the address absolutely) -- and the label. build.sprbank_misalignment checks the result."""
    return ["// sprite bank (M7 P1.6, doomfj.spritebank): [n_first][min_b][n_last][ (n_end, RAW texel) "
            f"x n ] per (sprite, tier, column), native rows normalized to 0..255, stride "
            f"{SPR_BLOCK_STRIDE} dw -- block-aligned (M7 P1.4)",
            f"pad {SPR_BLOCK_STRIDE}", "sprbank:"]


def sprite_bucket_heights(cfg) -> tuple:
    """the height of every bucket -- the rowmap's rows, and what the native lists are drawn at"""
    return tuple(sprite_bucket_height(b, cfg.VIEW_H) for b in range(SPRITE_HEIGHT_BUCKETS))


def sprite_hd_bucket(cfg) -> int:
    """the first bucket drawn from the FULL-resolution list (its height reaches SPRITE_HD_H)"""
    return next(b for b, h in enumerate(sprite_bucket_heights(cfg)) if h >= SPRITE_HD_H)


def sprite_tier_lists(art, cfg):
    """M7 P1.6 -- a kind's native lists, tier by tier in the bank's layout order: HD, MID and -- with
    SPR-NEAR -- LD. Each column's list is `reference_model.sprite_tier_list`, the ONE function the
    oracle's column loop draws from too (R6): what a tier reads (full- or half-resolution columns)
    and at which run cap is said there, not here."""
    heights = sprite_bucket_heights(cfg)
    tiers = SPRITE_TIERS if DEG_SPR_NEAR_TZ else SPRITE_TIERS[:2]     # LD exists only with SPR-NEAR
    return [[sprite_tier_list(art, t, u, heights) for u in range(art[2])] for t in tiers]


def sprite_block_body(bl, n_buckets: int) -> list:
    """one block's cells: `[n_first][min_b][n_last][(n_end, texel) x n]`, then the 0 that ends the
    walk. A transparent column is `[0][n_buckets][0]`: its min_b is past every bucket, so the record
    never takes it."""
    if bl is None:
        return [0, n_buckets, 0]
    return [bl[0], bl[1], bl[2]] + [v for pr in bl[3] for v in pr]


BARREL_TYPE = 2035                       # M7 P6: MT_BARREL's doomednum (a baked barrel draws its state's view)


# M7 P1.6 -- the actors whose every frame and rotation the bank holds, besides the map's monsters:
# the barrels (they explode) and what the monsters' attacks spawn (P3-P5 draw them)
ANIM_ACTORS = ("MT_BARREL", "MT_TROOPSHOT", "MT_PUFF", "MT_BLOOD",
               "MT_ROCKET")                                   # P9: the player's rocket (MISLA5, MISLB0 .. D0)
# M8 C6: the plasma ball (PLSSA0 / PLSSB0, PLSEA0 .. E0) -- on a map with the rifle alone (combat.plasma_on: G6, a map
# without a 2004 carries none of its words)
PLASMA_ACTORS = ("MT_PLASMA",)


def anim_frames(map_wad, mapname) -> dict:
    """{sprite: sorted frame indices} for every state the map's monster types and ANIM_ACTORS can
    reach from their entry states (gamedata's state chains, `next` followed to the end). M8: + MT_TFOG's on a map
    with a WR teleport line (the teleport fog: doomfj.teleport) -- none on E1M1. M8 C6: + MT_PLASMA's on a map with
    the plasma rifle (combat.plasma_on) -- none on E1M1 or E1M2"""
    from doomfj import gamedata as gd
    from doomfj.combat import plasma_on
    from doomfj.teleport import TELEPORT_SPECIALS
    types = {t.type for t in map_wad.things(mapname) if t.type in MONSTER_TYPES}
    actors = ANIM_ACTORS + (("MT_TFOG",) if any(ld.special in TELEPORT_SPECIALS
                                                  for ld in map_wad.linedefs(mapname)) else ())
    # M8 C8: the map's monster missiles -- the Baron's MT_BRUISERSHOT only on a map with a Baron; and the imp's
    # MT_TROOPSHOT (an ANIM_ACTOR) only on a map with an imp or without any other shooter (E1M8: no BAL1 frames in the
    # bank, gap G6; every map with an imp -- E1M1, E1M2 -- unchanged)
    missiles = {gd.MISSILE_OF[gd.MOBJINFO[n].name] for n in gd.MOBJINFO
                if gd.MOBJINFO[n].doomednum in types and gd.MOBJINFO[n].name in gd.MISSILE_OF}
    if missiles and "MT_TROOPSHOT" not in missiles:
        actors = tuple(a for a in actors if a != "MT_TROOPSHOT")
    actors += tuple(sorted(missiles - set(ANIM_ACTORS)))
    actors += PLASMA_ACTORS if plasma_on(map_wad.things(mapname)) else ()
    out: dict = {}
    for name, mi in sorted(gd.MOBJINFO.items()):
        if mi.doomednum not in types and name not in actors:
            continue
        seen, todo = set(), list(mi.entry_states())
        while todo:
            st_name = todo.pop()
            if st_name in seen or st_name == gd.S_NULL:
                continue
            seen.add(st_name)
            st = gd.STATES[st_name]
            out.setdefault(st.sprite, set()).add(st.frame_index)
            todo.append(st.next)
    return {k: sorted(v) for k, v in sorted(out.items())}


def anim_patches(sprite_wad, frames) -> dict:
    """{(sprite, frame letter, rotation): (lump, mirrored)} -- every view `frames` asks for, read
    off the wad's own lump names: `TROOA1` is rotation 1, `TROOA2A8` is rotation 2 and, MIRRORED,
    rotation 8; a `...A0` lump is every rotation (0). A frame with no lump at all is an error: P3
    would have nothing to draw."""
    # M8 C8: a sprite lump's rotation characters are digits -- BOSSBACK (Doom II's cast backdrop, in freedoom1.wad) has
    # the Baron's prefix and an 8-character name, and SKULFACE (the lost soul's prefix) 8 letters: neither is a sprite
    names = [n for n in sprite_wad.names() if len(n) in (6, 8) and n[5].isdigit() and (len(n) == 6 or n[7].isdigit())]
    out = {}
    for sprite, idxs in frames.items():
        for fi in idxs:
            letter = chr(ord("A") + fi)
            views = {}
            for n in names:
                if n[:4] != sprite:
                    continue
                if n[4] == letter:
                    views[int(n[5])] = (n, False)
                if len(n) == 8 and n[6] == letter:
                    views.setdefault(int(n[7]), (n, True))
            assert views, "no patch for %s frame %s" % (sprite, letter)
            assert 0 in views or set(views) == set(range(1, 9)), (sprite, letter, sorted(views))
            # P9: a MOBILE frame drawn at one fixed rotation (monsters.MOBILE_ROTATION: the rocket's MISLA5) needs only
            # that view in the bank -- the other seven are never drawn (~35K words of sprite blocks saved)
            from doomfj.monsters import MOBILE_ROTATION
            fixed = MOBILE_ROTATION.get((sprite, fi))
            if fixed is not None:
                views = {fixed: views[fixed]}
            for rot, v in views.items():
                out[(sprite, letter, rot)] = v
    return out


def _lines_sprite_bank(rm, sprite_wad, cfg, map_wad, mapname):
    """V4 / M7 P1.6 -- the sprite bank: one NATIVE run-list per (thing sprite, tier, downscaled
    texture column), drawn at the thing's height bucket through `rowmap` (docs/gp-sprite-bank.md).

    A kind's blocks are three REGIONS of `dw` blocks each -- HD (full rows, cap 24), MID (half rows,
    cap 12), LD (half rows, cap 4; SPR-NEAR only) -- so a column's block is `u + region base`: the
    record adds, where the per-bucket bank multiplied `u` by 32 (or by the LD bucket count). The
    record reads `min_b` (op 1) and takes the column only at a bucket >= it; the emit derives the
    fragment's rows from `n_first` / `n_last` (ops 0 and 2) through the rowmap, and each run's end
    the same way (stream.frag_derive / frag_runs). Texels are RAW; the light row is applied at emit
    time through `cm.emit`. `pad 64` puts `sprbank` on a 4096-bit boundary (M7 P1.4).

    After the kinds come the ANIMATION's patches -- every frame and rotation of the map's monsters,
    barrels, fireballs, puffs and blood (`anim_frames`, `anim_patches`), each distinct lump once,
    in the same three regions. Nothing draws them before P3; they are here so the image holds them.

    Returns `(bank_text, base_of_kind, dw_of_kind, ld_base_of_kind, anim_index)` -- each kind's HD
    region (its MID region is `dw` blocks on), its downscaled width, its LD region, and
    `{(sprite, frame letter, rotation): (HD region, dw, mirrored)}` for the animation. The lists
    come from `sprite_tier_lists` -> `reference_model.sprite_tier_list`, the function the oracle
    draws with (R6)."""
    cache: dict = {}
    # M7 P1.5 (rule 5): the kinds a single-player game DRAWS -- `things.drawable_things`, the one
    # definition -- not every kind with art: a multiplayer-only kind's blocks would never be read
    from doomfj.things import drawable_things
    kinds = sorted({t.type for t in drawable_things(rm, map_wad.things(mapname), sprite_wad,
                                                    cache)[0]})
    out = sprite_bank_header()
    base_of, dw_of, ld_base_of, blk = {}, {}, {}, 0
    for kind in kinds:
        art = rm.sprite_art(sprite_wad, kind, cache)
        base_of[kind], dw_of[kind] = blk, art[2]
        for t, lists in enumerate(sprite_tier_lists(art, cfg)):
            if t == 2:
                ld_base_of[kind] = blk
            for bl in lists:
                body = sprite_block_body(bl, SPRITE_HEIGHT_BUCKETS)
                assert len(body) < SPR_BLOCK_STRIDE, f"sprite block overflows: {len(body)}"   # STRICT: the
                # rel==0 sentinel in stream.frag_runs / frag_runs_win needs a 0 cell after the body
                out += [f";{v:#x} * dw" for v in body]
                out += [";0 * dw"] * (SPR_BLOCK_STRIDE - len(body))
                blk += 1
    # M7 P1.6: every frame and rotation the animation will draw, each distinct lump once
    anim_index, lump_base = {}, {}
    for key, (lump, mirrored) in sorted(anim_patches(sprite_wad, anim_frames(map_wad, mapname)).items()):
        if lump not in lump_base:
            art = rm.art_of_lump(sprite_wad, lump, cache)
            lump_base[lump] = (blk, art[2])
            for lists in sprite_tier_lists(art, cfg):
                for bl in lists:
                    body = sprite_block_body(bl, SPRITE_HEIGHT_BUCKETS)
                    assert len(body) < SPR_BLOCK_STRIDE, f"sprite block overflows: {len(body)}"
                    out += [f";{v:#x} * dw" for v in body]
                    out += [";0 * dw"] * (SPR_BLOCK_STRIDE - len(body))
                    blk += 1
        anim_index[key] = (*lump_base[lump], mirrored)
    assert blk < 0x10000, f"sprite bank blocks overflow sp_base's 4 nibbles: {blk}"
    return NLJ.join(out) + NLJ, base_of, dw_of, ld_base_of, anim_index


def sprite_rowmap_fj(cfg) -> str:
    """M7 P1.6 -- the rowmap as a D4 DISPATCH table, `rowmap.lookup dst, idx` with `idx` =
    bucket*256 + normalized row (4 nibbles) -> the screen row below the bucket top (2 nibbles). A
    dispatch, never a `hex.pointers` read: a pointer read arms another cluster, and the column's
    next list read could no longer take the narrow arm (docs/gp-sprite-column.md 5.5)."""
    table = rowmap_table(sprite_bucket_heights(cfg))
    return generate_dispatch_table_fj("rowmap", [v for row in table for v in row],
                                      index_nibbles=4, result_nibbles=2)


def seg_marks_in(lds, sds, seg, sv) -> bool:
    """Does this seg MARK -- i.e. attribute a plane -- with sectors in state `sv`?

    THE SSOT for that question. It was a closure inside `emit_wall_renderer`; it is module-level so
    that `marking_seg_count` below and any tool can ask it WITHOUT a second copy of the rule
    (CLAUDE.md rule 5: a definition that both sides re-derive is the bug).

    DOOM's R_AddLine markfloor/markceiling test: a two-sided seg is skipped only when BOTH band-bank
    keys (height, light, flat) are equal on the two sides, where attributing the plane to the back
    sector renders identically anyway. A one-sided seg always marks."""
    ld_ = lds[seg.linedef]
    if ld_.back == -1:
        return True
    fs_ = sv[sds[ld_.front if seg.side == 0 else ld_.back].sector]
    bs_ = sv[sds[ld_.back if seg.side == 0 else ld_.front].sector]
    lf, lb = plane_key_light(fs_.light), plane_key_light(bs_.light)
    return ((fs_.ceil_h, lf, fs_.ceil_tex.upper()) != (bs_.ceil_h, lb, bs_.ceil_tex.upper())
            or (fs_.floor_h, lf, fs_.floor_tex.upper()) != (bs_.floor_h, lb, bs_.floor_tex.upper()))


def plane_key_light(light: int) -> int:
    """The LIGHT field of a band-bank plane key (`_plane_keys`, `seg_marks_in`): the sector's light AS IT IS.

    M8 (E1M5's first binary): it was `light & 0xFF`, and E1M4 / E1M5 have sectors at light 256 (E1M5: 57 of 214,
    among them the spawn sector). The byte wrapped them to 0, so their band lists baked at light level 0 -- colour 0,
    a black floor and ceiling -- while the oracle (and DOOM: `lightlevel >> LIGHTSEGSHIFT`, clamped to 15) draws them
    at full light; and `seg_marks_in` called 256 and 0 the same key where R_StoreWallRange (the oracle's marking
    test) does not. The full value is exact against both: `_band_pair_lists` clamps `light >> 4` into 0..15 as the
    oracle does, and on every light in 0..255 (all of E1M1 / E1M2 / E1M3 / E1M6..E1M9) it is the byte, so their
    emission is unchanged. tests/fj/test_lines_render.py's light-256 room runs it in fj, with the byte as its control."""
    return light


def closed_lifts_lowered(secs, lds, sds, secs_open):
    """M8 C11 (E1M7): `secs_open` with every lift STORED CLOSED (floor >= ceiling: E1M7's 249, 274, 548, 595) at its
    lowest stop -- the "could a thing ever be here?" question (`thing_live_subsectors`) for a lift that is shut until
    it lowers: E1M7's secret lift 274 (SR 123, floor = ceiling = 128) carries an energy cell (2047 at (1528, 2112)),
    which the walk prune would drop with the leaf. Every tier asks (a tier without movers keeps the leaf: conservative,
    the prune only keeps more). A map without such a lift (E1M1, E1M2) gets `secs_open` itself: nothing it emits moves.
    The oracle has no prune, and its bbox gate (reference_model: `thing_live_subsectors` on the frame's sectors) is the
    same set of boxes on E1M1 / E1M2 / E1M7 with or without these leaves (tests/host/test_closed_lift_live.py)."""
    from doomfj.movers import lift_states
    from doomfj.reference_model import apply_sector_heights
    low = {si: (min(st), secs[si].ceil_h) for si, st in lift_states(secs, lds, sds).items()
           if secs[si].floor_h >= secs[si].ceil_h and min(st) < secs[si].ceil_h}
    return apply_sector_heights(secs_open, low) if low else secs_open


def marking_seg_count(cmap, lds, seg_marks) -> int:
    """How many segs can reach `seg_pass1_ts_leaf`, i.e. the real bound on the `n_tsv` counter.

    ⚠ THIS REPLACED `len(cmap.segs)`, WHICH WAS OVER-CONSERVATIVE BY 2-3x AND WOULD HAVE COST TWO
    LEVELS. The leaf is called only from a `ss<c>_seg<s>_mark` block, and those are emitted only for
    TWO-SIDED segs that survive the `_seg_marks` cull -- one-sided segs never reach it. Each seg
    belongs to exactly one subsector and the BSP walk visits a subsector at most once per frame, so
    the count below is a hard per-frame ceiling on the counter.

    MEASURED 2026-08-31 across E1: total segs rejects E1M6 (4,409) and E1M7 (6,947) against the
    3-nibble counter's 4,095, while the real marking counts are 2,550 and 4,183 -- so E1M6 fits with
    1,545 to spare and only E1M7 is genuinely over, by 88. `seg_marks` is passed in (not re-derived)
    because it closes over the DOOR STATE VARIANTS: a seg that marks in any door position counts."""
    return sum(1 for seg in cmap.segs if lds[seg.linedef].back != -1 and seg_marks(seg))


def _assert_gate_scales_fit(scales):
    """idea 19: hex.cmp 6 on the ts gates is only sound while every compared constant
    fits six nibbles. Returns an empty line so it can sit in an emitted-lines list."""
    for s in scales:
        assert 0 <= s < 16**6, f"gate scale {s:#x} does not fit cmp 6 -- widen the compare"
    return ""


def _assert_pnear_unbound(total_segs: int, budget: int = DEG_PNEAR) -> str:
    """The deg attribution budget's never-binds proof (see DEG_PNEAR): the MARKING seg count
    strictly below the baked cap, and the cap the fj counter's max (M8 C11: `budget` is the map's
    `Config.TSV_BUDGET`, 16^TSV_NIBBLES - 1 -- DEG_PNEAR = 4095 at E1M1's 3 nibbles; E1M7 needs 4).
    Returns an empty emitted line -- so tightening this bound moves not one byte of the emitted program.

    The `deg` flag that used to gate this is retired, so the proof is unconditional -- which is
    what it should always have been: a budget that can bind paints wrong columns, and the
    condition only ever said "do not check when the package is off"."""
    nib = (budget.bit_length() + 3) // 4          # the width frame.seg_pass1_leaf_body_ts derives: (#budget+3)/4
    assert budget == 16 ** nib - 1, (
        f"budget {budget} is not a whole counter's max (16^n - 1): the macro's width would not hold it")
    assert total_segs < budget, (
        f"budget {budget} can bind (map has {total_segs} MARKING segs) on the {nib}-nibble n_tsv counter -- "
        "a binding attribution budget paints wrong columns: raise the map's TSV_NIBBLES (config.MAP_CONFIG)")
    return ""


def _assert_pow2_ds(ds: int) -> str:
    """Guard project_thing's compile-time istep shift (`rep(#ds - 1, ...)` = /2^log2(ds)):
    exact only for power-of-two downscales. Returns an empty emitted line so the check can sit
    inline in the emit list right where the value is consumed."""
    assert ds >= 1 and (ds & (ds - 1)) == 0, (
        f"TEXTURE_DOWNSCALE={ds}: project_thing's istep shift needs a power of two")
    return ""


def _thing_sector(rm, cmap, lds, sds, secs, t):
    """The sector a thing stands in — its floor is the sprite's base and its light the sprite's."""
    ss = cmap.subsectors[rm.point_in_subsector(cmap, t.x, t.y)]
    return rm._seg_sector(lds, sds, secs, cmap.segs[ss.firstseg])


def _lines_sprite_light(rm, cfg, sprite_wad, map_wad, mapname, cmap, lds, sds, secs,
                        *, moving_things: bool = False, extra_heights=(), extra_lights=(), check: bool = True):
    """V4 — the sprite SHADE-ROW bank + the (lightnum, sprite world height) class each thing bakes.

    A billboard takes DOOM's scalelight row for its own on-screen height, exactly as a wall column
    and a V3 step face do, so the row is a function of (sector light, sprite height, BUCKETED screen
    height) and bakes out. Rows, not colours: sprite texels stay RAW in `sprbank` and go through
    `cm.emit` at emit time (V1's grain mechanism), which is what keeps ONE bank serving all 16 light
    levels instead of being multiplied by them.

    M14-e `moving_things`: the classes above are the pairs that occur AT SPAWN, which is all a
    static thing can ever see. A thing that walks into a differently-lit sector needs a pair that
    was never baked, so the bank widens to the CROSS PRODUCT of the sprite heights with the
    lightnums a thing can actually stand in.

    ⚠ "can actually stand in" is the whole cost argument, and it is sound: a thing is always in some
    sector, so only the lightnums the map's SECTORS have are reachable. On E1M1 that is 10 of the 32
    COLORMAP_LIGHTS, so the bank goes 67 -> 210 classes (**3.1x**; 75 -> 210, ~193k -> ~540k chars,
    before M7 P1.5 dropped the multiplayer-only things) instead of the 672 (9x, ~1.73M) a naive
    all-lights widening would cost."""
    cache: dict = {}
    cls_of: dict = {}
    # M7 P1.5 (rule 5): the things a single-player game draws (`things.drawable_things`) -- a
    # multiplayer-only thing's (light, height) pair would be a class nothing reads, and under
    # `moving_things` its height would widen the whole cross product
    from doomfj.things import drawable_things
    for t in drawable_things(rm, map_wad.things(mapname), sprite_wad, cache)[0]:
        art = rm.sprite_art(sprite_wad, t.type, cache)
        sec = _thing_sector(rm, cmap, lds, sds, secs, t)
        cls_of.setdefault((rm.wall_lightnum(sec.light, 0), max(1, art[4])), len(cls_of))
    if moving_things:
        # the spawn pairs keep their indices -- appending leaves every static thing's baked class
        # exactly where it was, so widening the bank cannot move a pixel by itself
        # M7 P3.1: + the monsters' view heights (a view row's light class, monstercode.p31_parts)
        heights = sorted({h for (_ln, h) in cls_of} | set(extra_heights))
        # M8 (doomfj.lights): + every light an ANIMATED sector can show (`extra_lights`) -- a thing stands in it at
        # each of them; none on E1M1 (the classes and their order unchanged)
        for ln in sorted({rm.wall_lightnum(s.light, 0) for s in secs}
                         | {rm.wall_lightnum(v, 0) for v in extra_lights}):
            for h in heights:
                cls_of.setdefault((ln, h), len(cls_of))
    # M7 P3.1: the monsters' views take the class to TWO bytes (`ltw`, the animated game tier only)
    _lim = 0x10000 if not extra_heights else 0x1000000
    assert not check or len(cls_of) * STEP_COL_STRIDE <= _lim, f"sprite light classes overflow: {len(cls_of)}"
    out = [f"// V4 sprite shade rows: {len(cls_of)} (light, sprite-height) classes x "
           f"{STEP_COL_STRIDE} dw, indexed class<<8 | bucket height", "sprlight:"]
    for (ln, units) in cls_of:
        row = [0] * STEP_COL_STRIDE
        for h in range(1, cfg.VIEW_H + 1):
            row[h] = rm.wall_light_row(ln, h, units)
        out += [f";{v:#x} * dw" for v in row]
    return NLJ.join(out) + NLJ, cls_of


SKY_BANK_MUL = 3


def _lines_sky_bank(rm, asset_wad, cfg):
    """V2 — the SKY bank: one `[y2_cumulative][colour]` band list per sky texture column, plus the
    compile-time per-column offset table.

    Sky is the one surface with NO perspective and NO distance lighting, so a sky column depends on
    the texture column `u` ALONE. That makes it bakeable outright: 128 lists of ~9 runs, ~1,150 pairs
    of static data — nothing beside the 8.9M-character wall bank — and it slots into the ceiling
    prefix walk that already exists, so V2 adds no emit path.

    At runtime: `u = skybase + skyoff[x]`, then the ceiling list address is `skybands + u*stride`.
    `skybase` is the shifted viewangle taken as a full UNMASKED byte once per frame
    (`lines_sky_base`'s 2-nibble mov); the oracle's `sky_base` folds in the `& (tw-1)` the fj
    never pays — same column either way, since the bank wraps at tw.

    ⚠ The bank holds **SKY_BANK_MUL*tw** lists, entry `u` carrying sky column `u % tw`. `skyoff`
    stays in [0, tw-1] but the unmasked skybase byte spans [0, 255], so their sum reaches at most
    255 + tw-1 = SKY_BANK_MUL*tw - 2 (tw=128) and **the wrap needs no mask at all** — which
    matters because fj has no cheap AND: masking would cost a dispatch or a compare-and-subtract
    per column, while the extra copies cost only static text (~350k of the bank's ~530k
    characters, against the 8.9M-character wall bank). Trading a little baked data for an omitted
    runtime op is the same bargain the wall bank already makes.

    Values come from `ReferenceModel.sky_texel_u`, so oracle and fj cannot drift (R6)."""
    H = cfg.VIEW_H
    tex = rm._wall_texture(asset_wad, "SKY1", {}, wall_mode="textured")
    if tex is None:
        return "", ""
    _texels, _th, tw = tex
    CY = cfg.CENTERY
    stride = 2 * LINES_HALF_SLOTS             # one pid-shaped CEILING PAIR: [asc half][desc half]
    out = [f"// V2 sky bank: {SKY_BANK_MUL * tw} lists (tw={tw}, x{SKY_BANK_MUL} so the UNMASKED "
           f"skybase+skyoff needs no mask), each an [asc][desc] half pair of {LINES_HALF_SLOTS} dw",
           "skybands:"]

    def half(u, y0, y1):
        """One half-window band list in the PLANE format: [n] then n x [absolute y2][colour].

        The ceiling is TWO halves split at CENTERY -- emit_col_lines walks cbufa and then, when
        ctake > CENTERY, continues into cbufd via cdesc2. The plane bank splits there because the
        zlight ordinals restart per half-window; sky has no perspective and needs no split at all,
        but THE WALKER'S LAYOUT IS NOT OPTIONAL, so the sky lists are shaped to match."""
        body, prev = [], None
        for y in range(y0, y1):
            c = rm.sky_texel_u(asset_wad, {}, u, y)
            if c != prev:
                if prev is not None:
                    body[-2] = y
                body += [y1, c]
                prev = c
        body = [len(body) // 2] + body
        assert len(body) <= LINES_HALF_SLOTS, f"sky half overflows: {len(body)}"
        return body + [0] * (LINES_HALF_SLOTS - len(body))

    for u in range(SKY_BANK_MUL * tw):
        body = half(u, 0, CY) + half(u, CY, H)
        out.extend([f";{v:#x} * dw" for v in body] + [";0 * dw"] * (stride - len(body)))
    offs = generate_dispatch_table_fj(
        "skyoff", [rm.sky_col_off(x, tw) for x in range(cfg.VIEW_W + 1)],
        index_nibbles=2, result_nibbles=2)
    return "\n".join(out), offs
