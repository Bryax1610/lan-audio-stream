"""
Codec ligero IMA ADPCM (4-bit) y utilidades PCM16 en Python puro.

Cada paquete lleva su propio predictor inicial por canal, lo que lo hace
inmune a desincronizaciones si se pierde un paquete UDP en Wi-Fi.
Reduce el ancho de banda casi 4x (de ~1.5 Mbps a ~395 kbps en 48 kHz estereo).
"""

import array
import struct
from typing import Tuple

INDEX_TABLE = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)

STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)


def compute_peak_level_pcm16(pcm: bytes) -> float:
    """Calcula el nivel de pico normalizado (0.0 a 1.0) muestreando rapido PCM16."""
    n = len(pcm)
    if n < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[: n - (n % 2)])
    peak = 0
    step = max(1, len(samples) // 64)
    for i in range(0, len(samples), step):
        v = abs(samples[i])
        if v > peak:
            peak = v
    return min(1.0, peak / 32768.0)


def apply_gain_pcm16(pcm: bytes, gain: float) -> bytes:
    """Aplica ganancia a muestras PCM16 con recorte seguro (-32768..32767)."""
    if abs(gain - 1.0) < 0.01 or len(pcm) < 2:
        return pcm
    n = len(pcm) - (len(pcm) % 2)
    samples = array.array("h")
    samples.frombytes(pcm[:n])
    if gain <= 0.0:
        return b"\x00" * n
    for i in range(len(samples)):
        val = int(samples[i] * gain)
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        samples[i] = val
    return samples.tobytes()


def _encode_sample(sample: int, predictor: int, index: int) -> Tuple[int, int, int]:
    step = STEP_TABLE[index]
    diff = sample - predictor
    code = 0
    if diff < 0:
        code = 8
        diff = -diff

    vpdiff = step >> 3
    if diff >= step:
        code |= 4
        diff -= step
        vpdiff += step
    step >>= 1
    if diff >= step:
        code |= 2
        diff -= step
        vpdiff += step
    step >>= 1
    if diff >= step:
        code |= 1
        vpdiff += step

    if code & 8:
        predictor -= vpdiff
    else:
        predictor += vpdiff

    if predictor > 32767:
        predictor = 32767
    elif predictor < -32768:
        predictor = -32768

    index += INDEX_TABLE[code]
    if index < 0:
        index = 0
    elif index > 88:
        index = 88

    return code, predictor, index


def encode_ima_adpcm(pcm: bytes, channels: int) -> bytes:
    """Codifica un bloque PCM16 (1 o 2 canales) a IMA ADPCM de 4 bits."""
    n_bytes = len(pcm) - (len(pcm) % (2 * channels))
    if n_bytes < 2 * channels:
        return b""

    samples = array.array("h")
    samples.frombytes(pcm[:n_bytes])
    total_frames = len(samples) // channels

    if channels == 2:
        pred_l = samples[0]
        pred_r = samples[1]
        idx_l = 0
        idx_r = 0
        out = bytearray(8 + max(0, total_frames - 1))
        struct.pack_into("<hBBhBB", out, 0, pred_l, idx_l, 0, pred_r, idx_r, 0)
        pos = 8
        for f in range(1, total_frames):
            s_l = samples[f * 2]
            s_r = samples[f * 2 + 1]
            c_l, pred_l, idx_l = _encode_sample(s_l, pred_l, idx_l)
            c_r, pred_r, idx_r = _encode_sample(s_r, pred_r, idx_r)
            out[pos] = (c_l & 0x0F) | ((c_r & 0x0F) << 4)
            pos += 1
        return bytes(out)

    # Mono (1 canal)
    pred = samples[0]
    idx = 0
    rem = max(0, total_frames - 1)
    out = bytearray(4 + (rem + 1) // 2)
    struct.pack_into("<hBB", out, 0, pred, idx, 0)
    pos = 4
    i = 1
    while i < total_frames:
        c1, pred, idx = _encode_sample(samples[i], pred, idx)
        i += 1
        if i < total_frames:
            c2, pred, idx = _encode_sample(samples[i], pred, idx)
            i += 1
        else:
            c2 = 0
        out[pos] = (c1 & 0x0F) | ((c2 & 0x0F) << 4)
        pos += 1
    return bytes(out)
