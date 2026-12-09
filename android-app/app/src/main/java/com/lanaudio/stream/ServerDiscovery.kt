package com.lanaudio.stream

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.SocketTimeoutException

data class DiscoveredServer(
    val name: String,
    val ip: String,
    val port: Int,
    val sampleRate: Int,
    val channels: Int,
    val lastSeenMs: Long
)

class ServerDiscovery {
    private val _servers = MutableStateFlow<List<DiscoveredServer>>(emptyList())
    val servers: StateFlow<List<DiscoveredServer>> = _servers.asStateFlow()

    private val discoveredMap = LinkedHashMap<String, DiscoveredServer>()

    suspend fun sendDiscoverProbe() = withContext(Dispatchers.IO) {
        try {
            DatagramSocket().use { socket ->
                socket.broadcast = true
                val data = "DISCOVER".toByteArray(Charsets.UTF_8)
                val packet = DatagramPacket(
                    data,
                    data.size,
                    InetAddress.getByName("255.255.255.255"),
                    AudioProtocol.DISCOVERY_PORT
                )
                socket.send(packet)
            }
        } catch (_: Exception) {
        }
    }

    suspend fun listenLoop() = withContext(Dispatchers.IO) {
        var socket: DatagramSocket? = null
        try {
            socket = DatagramSocket(null).apply {
                reuseAddress = true
                broadcast = true
                soTimeout = 1000
                bind(InetSocketAddress(AudioProtocol.DISCOVERY_PORT))
            }

            sendDiscoverProbe()
            val buf = ByteArray(1024)

            while (currentCoroutineContext().isActive) {
                try {
                    val packet = DatagramPacket(buf, buf.size)
                    socket.receive(packet)
                    val text = String(packet.data, 0, packet.length, Charsets.UTF_8).trim()
                    if (text.startsWith("{")) {
                        val json = JSONObject(text)
                        if (json.optString("app") == "lan-audio-stream") {
                            val ip = packet.address.hostAddress ?: continue
                            val server = DiscoveredServer(
                                name = json.optString("name", ip),
                                ip = ip,
                                port = json.optInt("port", AudioProtocol.DEFAULT_PORT),
                                sampleRate = json.optInt("sample_rate", 48000),
                                channels = json.optInt("channels", 2),
                                lastSeenMs = System.currentTimeMillis()
                            )
                            discoveredMap[ip] = server
                            publishActiveServers()
                        }
                    }
                } catch (_: SocketTimeoutException) {
                    publishActiveServers()
                } catch (_: Exception) {
                }
            }
        } catch (_: Exception) {
        } finally {
            socket?.close()
        }
    }

    private fun publishActiveServers() {
        val now = System.currentTimeMillis()
        val iterator = discoveredMap.entries.iterator()
        while (iterator.hasNext()) {
            if (now - iterator.next().value.lastSeenMs > 10_000L) {
                iterator.remove()
            }
        }
        _servers.value = discoveredMap.values.toList()
    }
}
