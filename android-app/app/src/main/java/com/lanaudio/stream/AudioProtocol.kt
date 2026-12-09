package com.lanaudio.stream

import java.nio.ByteBuffer
import java.nio.ByteOrder

object AudioProtocol {
    const val DEFAULT_PORT = 55555
    const val DISCOVERY_PORT = 55556
    const val HEADER_SIZE = 12

    const val MIC_SAMPLE_RATE = 48000
    const val MIC_CHANNELS = 1
    const val MIC_BITS = 16

    private val MAGIC_PC_TO_PHONE = byteArrayOf('L'.code.toByte(), 'A'.code.toByte(), 'N'.code.toByte(), 'A'.code.toByte())
    private val MAGIC_PHONE_TO_PC = byteArrayOf('L'.code.toByte(), 'A'.code.toByte(), 'N'.code.toByte(), 'M'.code.toByte())

    data class PacketHeader(
        val sequence: Long,
        val sampleRate: Int,
        val channels: Int,
        val bitsPerSample: Int
    )

    fun parseSpeakerHeader(buffer: ByteArray, length: Int): PacketHeader? {
        if (length <= HEADER_SIZE) return null
        if (buffer[0] != MAGIC_PC_TO_PHONE[0] ||
            buffer[1] != MAGIC_PC_TO_PHONE[1] ||
            buffer[2] != MAGIC_PC_TO_PHONE[2] ||
            buffer[3] != MAGIC_PC_TO_PHONE[3]
        ) {
            return null
        }

        val bb = ByteBuffer.wrap(buffer, 4, 8).order(ByteOrder.BIG_ENDIAN)
        val seq = bb.int.toLong() and 0xFFFFFFFFL
        val rateDiv100 = bb.short.toInt() and 0xFFFF
        val channels = bb.get().toInt() and 0xFF
        val bits = bb.get().toInt() and 0xFF

        return PacketHeader(
            sequence = seq,
            sampleRate = rateDiv100 * 100,
            channels = channels,
            bitsPerSample = bits
        )
    }

    fun writeMicHeader(
        dest: ByteArray,
        sequence: Long,
        sampleRate: Int = MIC_SAMPLE_RATE,
        channels: Int = MIC_CHANNELS,
        bitsPerSample: Int = MIC_BITS
    ) {
        dest[0] = MAGIC_PHONE_TO_PC[0]
        dest[1] = MAGIC_PHONE_TO_PC[1]
        dest[2] = MAGIC_PHONE_TO_PC[2]
        dest[3] = MAGIC_PHONE_TO_PC[3]

        val bb = ByteBuffer.wrap(dest, 4, 8).order(ByteOrder.BIG_ENDIAN)
        bb.putInt((sequence and 0xFFFFFFFFL).toInt())
        bb.putShort((sampleRate / 100).toShort())
        bb.put(channels.toByte())
        bb.put(bitsPerSample.toByte())
    }
}
