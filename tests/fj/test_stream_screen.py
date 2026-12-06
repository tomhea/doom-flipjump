"""tests/fj/stream_screen.StreamScreen -- the hosted tiers' device: flipjump's own screen plus the host channel
(doomfj.wireformat's state and bindings blocks, each one screen message) and a stdin feed. The screen half is the
API's decoder; these check that the harness reads exactly the host channel out of the screen's messages, and that it
does not weaken the device: a byte off the API is still refused, and so is a message that is not the host channel's
(R9)."""
import pytest
from flipjump import IODeviceException, IOReadOnEOF

from doomfj import screenwire as SW
from doomfj import wireformat as WF
from tests.fj.stream_screen import StreamScreen

STATE = bytes(range(WF.STATE_BYTES))
THINGS = bytes(range(10, 10 + WF.BINDING_OUT_BYTES * 2))
GRID = [3] * (160 * 100)


def _feed(dev, data: bytes):
    for byte in data:
        for i in range(8):
            dev.write_bit(bool((byte >> i) & 1))


def _state_message(block: bytes = STATE) -> bytes:
    return SW.message(bytes([WF.STATE_TAG]) + block)


def _bindings_message(block: bytes = THINGS) -> bytes:
    return SW.message(bytes([WF.THING_TAG]) + block)


def test_state_and_bindings_are_read_from_the_messages_and_the_frames_still_decode():
    dev = StreamScreen()
    _feed(dev, SW.init_screen(160, 100) + _state_message() + SW.frame(GRID, 160, 100)
          + _bindings_message() + SW.frame(GRID, 160, 100))
    assert dev.state == WF.decode_state(STATE)
    assert dev.bindings == WF.decode_bindings(THINGS)
    assert dev.flush_count == dev.frame_count == 2 and list(dev.pixel_indices) == GRID


def test_no_things_means_an_empty_bindings_block():
    dev = StreamScreen()
    _feed(dev, SW.init_screen(160, 100) + _bindings_message(b"") + SW.frame([1] * 16000, 160, 100))
    assert dev.bindings == [] and dev.frame_count == 1


def test_nothing_sent_reads_as_none():
    dev = StreamScreen()
    _feed(dev, SW.init_screen(160, 100) + SW.frame(GRID, 160, 100))
    assert dev.state is None and dev.bindings is None
    _feed(dev, _state_message())
    assert dev.state == WF.decode_state(STATE) and dev.bindings is None


def test_the_last_message_of_each_tag_is_the_one_read_and_none_piles_up():
    """a looping program sends its state and its bindings every frame: each read gives the newest, and the screen's
    list is empty after it"""
    dev = StreamScreen()
    _feed(dev, SW.init_screen(160, 100))
    for tic in range(3):
        state = bytes((tic + i) & 0xFF for i in range(WF.STATE_BYTES))
        things = bytes((7 * tic + i) & 0xFF for i in range(WF.BINDING_OUT_BYTES * 2))
        _feed(dev, _state_message(state) + _bindings_message(things) + SW.frame(GRID, 160, 100))
        assert len(dev.messages) == 2
        assert dev.state == WF.decode_state(state)
        assert dev.messages == []
        assert dev.bindings == WF.decode_bindings(things) and dev.state == WF.decode_state(state)
    _feed(dev, _state_message(STATE) + _state_message(bytes(WF.STATE_BYTES)))     # two before one read: the last
    assert dev.state == WF.decode_state(bytes(WF.STATE_BYTES))


def test_a_blocks_bytes_are_not_read_as_screen_commands():
    """the block is the program's own bytes: one made of present (0x1F) and draw (0x10, 0x11) opcodes shows no
    frame and paints nothing"""
    block = bytes([SW.OP_PRESENT, SW.OP_DRAW_RAW, SW.OP_DRAW_COLLINES, SW.OP_INIT_SCREEN] * 3)
    dev = StreamScreen()
    _feed(dev, SW.init_screen(160, 100) + SW.frame(GRID, 160, 100) + _state_message(block))
    assert dev.frame_count == 1 and list(dev.pixel_indices) == GRID
    assert dev.state == WF.decode_state(block)


def test_the_state_may_come_before_the_screen_is_set_up():
    dev = StreamScreen()
    _feed(dev, _state_message())
    assert dev.state == WF.decode_state(STATE) and dev.width == 0
    _feed(dev, SW.init_screen(160, 100) + SW.frame(GRID, 160, 100))
    assert dev.frame_count == 1


def test_the_stdin_feed_is_read_lsb_first_and_ends_in_eof():
    dev = StreamScreen(stdin=bytes([0b10110001]))
    assert [dev.read_bit() for _ in range(8)] == [True, False, False, False, True, True, False, True]
    with pytest.raises(IOReadOnEOF):
        dev.read_bit()


@pytest.mark.parametrize("opcode", [WF.STATE_TAG, WF.THING_TAG, 0x82, 0x0B])
def test_control_a_byte_off_the_api_is_still_refused(opcode):
    """the tags are not opcodes (a bare tag byte is refused like any other byte off the API), and the old frame
    command is gone"""
    dev = StreamScreen()
    with pytest.raises(IODeviceException):
        _feed(dev, SW.init_screen(160, 100) + bytes([opcode]))


@pytest.mark.parametrize("message", [b"", bytes([0x82]) + STATE, bytes([WF.STATE_TAG]) + STATE[:-1],
                                     bytes([WF.THING_TAG]) + THINGS[:-1]])
def test_control_a_message_that_is_not_the_host_channels_is_refused(message):
    """no tag, a tag that is neither block's, a block of the wrong size"""
    dev = StreamScreen()
    _feed(dev, SW.init_screen(160, 100) + SW.message(message))
    with pytest.raises(ValueError):
        _ = dev.state
