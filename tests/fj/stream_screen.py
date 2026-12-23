"""The HOSTED tiers' device: flipjump's own screen plus the host channel.

A hosted program (wall_renderer's `hosted*` tiers: what deg_gate, the M2 / M14 gates and the probes drive) reads its
world state from stdin and writes, on ONE output stream, the screen's commands -- and, among them, the host channel:
the round-tripped state and the thing bindings, each one screen MESSAGE (`doomfj.wireformat`: a tag byte, then the
block). The screen does not parse a message, it keeps its bytes (`messages`), so `StreamScreen` is flipjump's
`InMemoryScreen` -- the API's own decoder, which refuses anything off it -- with the messages decoded through the
wire's one definition, and an optional stdin feed.

There is no second decoder here any more: every picture a test or gate reads went through the real device.
"""
from flipjump import InMemoryScreen, IOReadOnEOF

# the state block and the bindings are decoded through the wire's SSOT -- the device must not open-code a byte order
# the emitter could change under it
from doomfj.wireformat import STATE_TAG, THING_TAG, decode_message


class StreamScreen(InMemoryScreen):
    def __init__(self, *, frames_dir=None, stdin: bytes = b""):
        super().__init__(frames_dir=frames_dir)
        self._inp = stdin                          # optional stdin feed: the hosted program's world state
        self._in_byte = 0
        self._in_bits = 0
        self._host_blocks = {}                     # tag -> the last block of that tag, decoded

    @property
    def flush_count(self) -> int:
        """how many frames were presented (the name the gates have always read)"""
        return self.frame_count

    # ---------------------------------------------------------------- input stream (optional)

    def read_bit(self) -> bool:
        if self._in_bits == 0:
            if not self._inp:
                raise IOReadOnEOF("EOF on StreamScreen")
            self._in_byte, self._inp = self._inp[0], self._inp[1:]
            self._in_bits = 8
        bit = (self._in_byte & 1) == 1
        self._in_byte >>= 1
        self._in_bits -= 1
        return bit

    # ---------------------------------------------------------------- the host channel

    @property
    def state(self):
        """the round-tripped world state, as (x16, y16, angle), of the program's last state message; None until it
        sends one"""
        return self._host_block(STATE_TAG)

    @property
    def bindings(self):
        """the thing->subsector bindings of the program's last bindings message (the host relays them, so fj
        re-locates only what moved); None until it sends one"""
        return self._host_block(THING_TAG)

    def _host_block(self, tag: int):
        """decode the messages the screen has kept since the last read, and take them out of `messages` (a looping
        program sends two a frame: they must not pile up)"""
        for message in self.messages:
            message_tag, block = decode_message(message)
            self._host_blocks[message_tag] = block
        self.messages.clear()
        return self._host_blocks.get(tag)
