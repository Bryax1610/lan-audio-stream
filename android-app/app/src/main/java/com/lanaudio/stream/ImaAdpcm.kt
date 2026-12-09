package com.lanaudio.stream

import kotlin.math.abs

object ImaAdpcm {
    private val INDEX_TABLE = intArrayOf(
        -1, -1, -1, -1, 2, 4, 6, 8,
        -1, -1, -1, -1, 2, 4, 6, 8
    )

    private val STEP_TABLE = intArrayOf(
        7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
        19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
        50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
        130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
        337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
        876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
        2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
        5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
        15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767
    )

    private inline fun decodeNibble(code: Int, state: IntArray, offset: Int): Int {
        var predictor = state[offset]
        var index = state[offset + 1]
        val step = STEP_TABLE[index]

        var diff = step shr 3
        if ((code and 4) != 0) diff += step
        if ((code and 2) != 0) diff += step shr 1
        if ((code and 1) != 0) diff += step shr 2

        predictor = if ((code and 8) != 0) predictor - diff else predictor + diff
        if (predictor > 32767) predictor = 32767
        else if (predictor < -32768) predictor = -32768

        index += INDEX_TABLE[code and 0x0F]
        if (index < 0) index = 0
        else if (index > 88) index = 88

        state[offset] = predictor
        state[offset + 1] = index
        return predictor
    }

    /**
     * Decodifica un paquete IMA ADPCM de 4 bits (generado por pc-server/codec.py) a PCM16 LE.
     * Devuelve el numero de bytes escritos en [outPcm].
     */
    fun decode(src: ByteArray, srcOffset: Int, srcLen: Int, channels: Int, outPcm: ByteArray): Int {
        if (channels == 2) {
            if (srcLen < 8) return 0
            val predL = (src[srcOffset].toInt() and 0xFF) or (src[srcOffset + 1].toInt() shl 8)
            val idxL = (src[srcOffset + 2].toInt() and 0xFF).coerceIn(0, 88)
            val predR = (src[srcOffset + 4].toInt() and 0xFF) or (src[srcOffset + 5].toInt() shl 8)
            val idxR = (src[srcOffset + 6].toInt() and 0xFF).coerceIn(0, 88)

            val state = intArrayOf(predL, idxL, predR, idxR)
            var outPos = 0

            // Frame 0 (predictores iniciales)
            outPcm[outPos++] = (predL and 0xFF).toByte()
            outPcm[outPos++] = ((predL shr 8) and 0xFF).toByte()
            outPcm[outPos++] = (predR and 0xFF).toByte()
            outPcm[outPos++] = ((predR shr 8) and 0xFF).toByte()

            for (i in 8 until srcLen) {
                if (outPos + 4 > outPcm.size) break
                val packed = src[srcOffset + i].toInt() and 0xFF
                val sL = decodeNibble(packed and 0x0F, state, 0)
                val sR = decodeNibble((packed shr 4) and 0x0F, state, 2)
                outPcm[outPos++] = (sL and 0xFF).toByte()
                outPcm[outPos++] = ((sL shr 8) and 0xFF).toByte()
                outPcm[outPos++] = (sR and 0xFF).toByte()
                outPcm[outPos++] = ((sR shr 8) and 0xFF).toByte()
            }
            return outPos
        }

        // Mono
        if (srcLen < 4) return 0
        val pred = (src[srcOffset].toInt() and 0xFF) or (src[srcOffset + 1].toInt() shl 8)
        val idx = (src[srcOffset + 2].toInt() and 0xFF).coerceIn(0, 88)
        val state = intArrayOf(pred, idx)
        var outPos = 0

        outPcm[outPos++] = (pred and 0xFF).toByte()
        outPcm[outPos++] = ((pred shr 8) and 0xFF).toByte()

        for (i in 4 until srcLen) {
            val packed = src[srcOffset + i].toInt() and 0xFF
            if (outPos + 2 <= outPcm.size) {
                val s1 = decodeNibble(packed and 0x0F, state, 0)
                outPcm[outPos++] = (s1 and 0xFF).toByte()
                outPcm[outPos++] = ((s1 shr 8) and 0xFF).toByte()
            }
            if (outPos + 2 <= outPcm.size) {
                val s2 = decodeNibble((packed shr 4) and 0x0F, state, 0)
                outPcm[outPos++] = (s2 and 0xFF).toByte()
                outPcm[outPos++] = ((s2 shr 8) and 0xFF).toByte()
            }
        }
        return outPos
    }

    fun computePeakPercent(pcm: ByteArray, offset: Int, length: Int): Int {
        if (length < 2) return 0
        var peak = 0
        val step = ((length / 2) / 48).coerceAtLeast(1) * 2
        var i = offset
        val end = offset + length - 1
        while (i < end) {
            val sample = (pcm[i].toInt() and 0xFF) or (pcm[i + 1].toInt() shl 8)
            val a = abs(sample)
            if (a > peak) peak = a
            i += step
        }
        return ((peak * 100) / 32768).coerceIn(0, 100)
    }
}
