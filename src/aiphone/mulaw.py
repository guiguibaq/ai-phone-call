"""G.711 mu-law codec.

`audioop` was removed from the stdlib in Python 3.13 (PEP 594), so we carry our
own decode table. mu-law is 8-bit at 8 kHz, which makes the arithmetic trivial:
one byte per sample, eight bytes per millisecond.
"""

BYTES_PER_MS = 8
"""mu-law at 8 kHz: 8000 samples/sec, 1 byte/sample."""

SILENCE = 0xFF
"""mu-law encoding of zero amplitude."""

_SIGN_BIT = 0x80
_QUANT_MASK = 0x0F
_SEG_MASK = 0x70
_SEG_SHIFT = 4
_BIAS = 0x84


def _build_decode_table() -> tuple[int, ...]:
    """Classic Sun G.711 ulaw2linear, unrolled into a 256-entry lookup."""
    table = []
    for byte in range(256):
        u = ~byte & 0xFF
        t = ((u & _QUANT_MASK) << 3) + _BIAS
        t <<= (u & _SEG_MASK) >> _SEG_SHIFT
        table.append(_BIAS - t if u & _SIGN_BIT else t - _BIAS)
    return tuple(table)


DECODE_TABLE = _build_decode_table()


def decode(payload: bytes) -> bytes:
    """mu-law bytes -> little-endian signed 16-bit PCM."""
    out = bytearray(len(payload) * 2)
    table = DECODE_TABLE
    for i, byte in enumerate(payload):
        sample = table[byte]
        if sample < 0:
            sample += 0x10000
        out[2 * i] = sample & 0xFF
        out[2 * i + 1] = (sample >> 8) & 0xFF
    return bytes(out)


_CLIP = 8159
_SEG_ENDS = (0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF)


def encode(pcm: bytes) -> bytes:
    """Little-endian signed 16-bit PCM -> mu-law. Used by the offline harness to
    feed real recordings through the bridge; the live path never encodes."""
    out = bytearray(len(pcm) // 2)
    for i in range(len(out)):
        sample = int.from_bytes(pcm[2 * i : 2 * i + 2], "little", signed=True) >> 2
        if sample < 0:
            sample, mask = -sample, 0x7F
        else:
            mask = 0xFF
        sample = min(sample, _CLIP) + (_BIAS >> 2)
        for seg, end in enumerate(_SEG_ENDS):
            if sample <= end:
                out[i] = ((seg << 4) | ((sample >> (seg + 1)) & 0x0F)) ^ mask
                break
        else:
            out[i] = 0x7F ^ mask
    return bytes(out)


def duration_ms(payload: bytes) -> int:
    """Playback duration of a mu-law chunk, in milliseconds."""
    return len(payload) // BYTES_PER_MS
