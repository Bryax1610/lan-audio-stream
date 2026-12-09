package com.lanaudio.stream

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.Process
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference

enum class ConnectionStatus {
    DISCONNECTED,
    CONNECTING,
    CONNECTED
}

data class StreamState(
    val status: ConnectionStatus = ConnectionStatus.DISCONNECTED,
    val host: String = "",
    val port: Int = AudioProtocol.DEFAULT_PORT,
    val enableSpeaker: Boolean = true,
    val enableMic: Boolean = false,
    val sampleRate: Int = 0,
    val channels: Int = 0,
    val packetsReceived: Long = 0,
    val packetsLost: Long = 0,
    val micPacketsSent: Long = 0,
    val errorMessage: String? = null
)

class AudioStreamService : Service() {

    companion object {
        const val ACTION_START = "com.lanaudio.stream.ACTION_START"
        const val ACTION_STOP = "com.lanaudio.stream.ACTION_STOP"
        const val ACTION_SET_VOLUME = "com.lanaudio.stream.ACTION_SET_VOLUME"
        const val EXTRA_HOST = "extra_host"
        const val EXTRA_PORT = "extra_port"
        const val EXTRA_ENABLE_SPEAKER = "extra_enable_speaker"
        const val EXTRA_ENABLE_MIC = "extra_enable_mic"
        const val EXTRA_VOLUME = "extra_volume"

        private const val CHANNEL_ID = "lan_audio_playback"
        private const val NOTIFICATION_ID = 1001

        private val _state = MutableStateFlow(StreamState())
        val state: StateFlow<StreamState> = _state.asStateFlow()

        @Volatile
        var currentVolume: Float = 1.0f
            private set
    }

    private val running = AtomicBoolean(false)
    private var receiverThread: Thread? = null
    private var micThread: Thread? = null
    private var heartbeatThread: Thread? = null
    private var udpSocket: DatagramSocket? = null
    private val audioTrackRef = AtomicReference<AudioTrack?>(null)
    private val audioRecordRef = AtomicReference<AudioRecord?>(null)
    private val micSentCounter = AtomicLong(0L)
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                val host = intent.getStringExtra(EXTRA_HOST)?.trim().orEmpty()
                val port = intent.getIntExtra(EXTRA_PORT, AudioProtocol.DEFAULT_PORT)
                val enableSpeaker = intent.getBooleanExtra(EXTRA_ENABLE_SPEAKER, true)
                val enableMic = intent.getBooleanExtra(EXTRA_ENABLE_MIC, false)
                if (host.isNotEmpty() && (enableSpeaker || enableMic)) {
                    startStreaming(host, port, enableSpeaker, enableMic)
                }
            }
            ACTION_SET_VOLUME -> {
                val vol = intent.getFloatExtra(EXTRA_VOLUME, 1.0f).coerceIn(0f, 1f)
                currentVolume = vol
                audioTrackRef.get()?.setVolume(vol)
            }
            ACTION_STOP -> {
                stopStreaming()
                stopSelf()
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        stopStreaming()
        super.onDestroy()
    }

    private fun startStreaming(host: String, port: Int, enableSpeaker: Boolean, enableMic: Boolean) {
        stopStreaming()

        running.set(true)
        micSentCounter.set(0L)
        _state.value = StreamState(
            status = ConnectionStatus.CONNECTING,
            host = host,
            port = port,
            enableSpeaker = enableSpeaker,
            enableMic = enableMic
        )

        val fgType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            var type = 0
            if (enableSpeaker) type = type or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
            if (enableMic && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                type = type or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            }
            if (type == 0) ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK else type
        } else {
            0
        }

        val modeLabel = when {
            enableSpeaker && enableMic -> "Bidireccional"
            enableMic -> "Microfono -> PC"
            else -> "PC -> Telefono"
        }

        ServiceCompat.startForeground(
            this,
            NOTIFICATION_ID,
            buildNotification("Conectando a $host:$port ($modeLabel)…"),
            fgType
        )
        acquireLocks()

        receiverThread = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
            runSession(host, port, enableSpeaker, enableMic, modeLabel)
        }, "LanAudioSession").apply { start() }
    }

    private fun stopStreaming() {
        running.set(false)

        val currentState = _state.value
        val sock = udpSocket
        if (sock != null && !sock.isClosed && currentState.host.isNotEmpty()) {
            Thread {
                try {
                    val bye = "BYE".toByteArray(Charsets.UTF_8)
                    val addr = InetAddress.getByName(currentState.host)
                    sock.send(DatagramPacket(bye, bye.size, addr, currentState.port))
                } catch (_: Exception) {
                } finally {
                    try {
                        sock.close()
                    } catch (_: Exception) {
                    }
                }
            }.start()
        } else {
            try {
                sock?.close()
            } catch (_: Exception) {
            }
        }
        udpSocket = null

        heartbeatThread?.interrupt()
        heartbeatThread = null
        micThread?.interrupt()
        micThread = null
        receiverThread?.interrupt()
        receiverThread = null

        releaseAudioRecord()
        releaseAudioTrack()
        releaseLocks()

        _state.value = StreamState(status = ConnectionStatus.DISCONNECTED)
    }

    private fun runSession(
        host: String,
        port: Int,
        enableSpeaker: Boolean,
        enableMic: Boolean,
        modeLabel: String
    ) {
        try {
            val serverAddress = InetAddress.getByName(host)
            val socket = DatagramSocket().apply {
                soTimeout = 500
                receiveBufferSize = 256 * 1024
            }
            udpSocket = socket

            val modeCode = when {
                enableSpeaker && enableMic -> "DUPLEX"
                enableMic -> "TX"
                else -> "RX"
            }

            // Hilo de heartbeat: envia HELLO:<modelo>:<modo> cada 2 segundos
            heartbeatThread = Thread({
                val helloBytes = "HELLO:${Build.MODEL}:$modeCode".toByteArray(Charsets.UTF_8)
                while (running.get() && !socket.isClosed) {
                    try {
                        socket.send(DatagramPacket(helloBytes, helloBytes.size, serverAddress, port))
                        Thread.sleep(2000)
                    } catch (_: InterruptedException) {
                        break
                    } catch (_: Exception) {
                    }
                }
            }, "LanAudioHeartbeat").apply { start() }

            // Hilo de captura del microfono (Telefono -> PC)
            if (enableMic) {
                micThread = Thread({
                    Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
                    runMicCaptureLoop(socket, serverAddress, port)
                }, "LanAudioMicTx").apply { start() }
            }

            // Bucle de recepcion (ACK de control y paquetes LANA de PC -> Telefono)
            val buffer = ByteArray(4096)
            var currentRate = 0
            var currentChannels = 0
            var expectedSeq = -1L
            var packetsReceived = 0L
            var packetsLost = 0L
            var lastUiUpdate = 0L
            var isConnected = false

            while (running.get() && !socket.isClosed) {
                try {
                    val packet = DatagramPacket(buffer, buffer.size)
                    socket.receive(packet)

                    // Verificar si es respuesta ACK del servidor
                    if (packet.length >= 3 &&
                        packet.data[0] == 'A'.code.toByte() &&
                        packet.data[1] == 'C'.code.toByte() &&
                        packet.data[2] == 'K'.code.toByte()
                    ) {
                        if (!isConnected) {
                            isConnected = true
                            updateNotification("Conectado a $host ($modeLabel)")
                        }
                    } else if (enableSpeaker) {
                        val header = AudioProtocol.parseSpeakerHeader(packet.data, packet.length)
                        if (header != null) {
                            if (!isConnected) {
                                isConnected = true
                                updateNotification("Conectado a $host ($modeLabel)")
                            }
                            if (header.sampleRate != currentRate || header.channels != currentChannels) {
                                currentRate = header.sampleRate
                                currentChannels = header.channels
                                initAudioTrack(currentRate, currentChannels)
                            }
                            if (expectedSeq >= 0 && header.sequence > expectedSeq) {
                                val gap = header.sequence - expectedSeq
                                if (gap < 1000) packetsLost += gap
                            }
                            expectedSeq = (header.sequence + 1) and 0xFFFFFFFFL
                            packetsReceived++

                            val pcmLength = packet.length - AudioProtocol.HEADER_SIZE
                            if (pcmLength > 0) {
                                audioTrackRef.get()?.write(
                                    packet.data,
                                    AudioProtocol.HEADER_SIZE,
                                    pcmLength,
                                    AudioTrack.WRITE_NON_BLOCKING
                                )
                            }
                        }
                    }
                } catch (_: SocketTimeoutException) {
                    // Timeout normal para refrescar estadisticas aunque solo este activo el microfono
                }

                val now = System.currentTimeMillis()
                if (now - lastUiUpdate >= 400L) {
                    lastUiUpdate = now
                    val sent = micSentCounter.get()
                    if (isConnected || sent > 0) {
                        _state.value = StreamState(
                            status = if (isConnected) ConnectionStatus.CONNECTED else ConnectionStatus.CONNECTING,
                            host = host,
                            port = port,
                            enableSpeaker = enableSpeaker,
                            enableMic = enableMic,
                            sampleRate = if (currentRate > 0) currentRate else AudioProtocol.MIC_SAMPLE_RATE,
                            channels = if (currentChannels > 0) currentChannels else AudioProtocol.MIC_CHANNELS,
                            packetsReceived = packetsReceived,
                            packetsLost = packetsLost,
                            micPacketsSent = sent
                        )
                    }
                }
            }
        } catch (e: Exception) {
            if (running.get()) {
                _state.value = StreamState(
                    status = ConnectionStatus.DISCONNECTED,
                    errorMessage = "Error de red: ${e.localizedMessage ?: e.javaClass.simpleName}"
                )
                stopSelf()
            }
        } finally {
            releaseAudioRecord()
            releaseAudioTrack()
        }
    }

    @SuppressLint("MissingPermission")
    private fun runMicCaptureLoop(socket: DatagramSocket, serverAddress: InetAddress, port: Int) {
        val sampleRate = AudioProtocol.MIC_SAMPLE_RATE
        val channelConfig = AudioFormat.CHANNEL_IN_MONO
        val encoding = AudioFormat.ENCODING_PCM_16BIT

        // 10 ms por paquete a 48 kHz mono 16-bit = 480 muestras = 960 bytes
        val chunkBytes = (sampleRate / 100) * 2
        val minBuf = AudioRecord.getMinBufferSize(sampleRate, channelConfig, encoding)
            .coerceAtLeast(chunkBytes * 4)

        val recorder = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                sampleRate,
                channelConfig,
                encoding,
                minBuf
            )
        } catch (e: Exception) {
            _state.value = _state.value.copy(
                errorMessage = "No se pudo abrir el microfono: ${e.localizedMessage}"
            )
            return
        }

        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            _state.value = _state.value.copy(errorMessage = "Microfono no inicializado (revisa permisos)")
            return
        }

        audioRecordRef.set(recorder)
        val packetBuf = ByteArray(AudioProtocol.HEADER_SIZE + chunkBytes)
        var seq = 0L

        try {
            recorder.startRecording()
            while (running.get() && !socket.isClosed) {
                val bytesRead = recorder.read(packetBuf, AudioProtocol.HEADER_SIZE, chunkBytes)
                if (bytesRead > 0) {
                    AudioProtocol.writeMicHeader(
                        dest = packetBuf,
                        sequence = seq,
                        sampleRate = sampleRate,
                        channels = AudioProtocol.MIC_CHANNELS,
                        bitsPerSample = AudioProtocol.MIC_BITS
                    )
                    seq = (seq + 1) and 0xFFFFFFFFL
                    val udpPacket = DatagramPacket(
                        packetBuf,
                        AudioProtocol.HEADER_SIZE + bytesRead,
                        serverAddress,
                        port
                    )
                    socket.send(udpPacket)
                    micSentCounter.incrementAndGet()
                }
            }
        } catch (_: Exception) {
        } finally {
            releaseAudioRecord()
        }
    }

    private fun initAudioTrack(sampleRate: Int, channels: Int) {
        releaseAudioTrack()

        val channelMask = if (channels <= 1) {
            AudioFormat.CHANNEL_OUT_MONO
        } else {
            AudioFormat.CHANNEL_OUT_STEREO
        }

        val minBuf = AudioTrack.getMinBufferSize(
            sampleRate,
            channelMask,
            AudioFormat.ENCODING_PCM_16BIT
        ).coerceAtLeast(4096)

        val audioAttributes = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
            .build()

        val audioFormat = AudioFormat.Builder()
            .setSampleRate(sampleRate)
            .setChannelMask(channelMask)
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .build()

        val track = AudioTrack.Builder()
            .setAudioAttributes(audioAttributes)
            .setAudioFormat(audioFormat)
            .setBufferSizeInBytes(minBuf * 2)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY)
            .build()

        track.setVolume(currentVolume)
        track.play()
        audioTrackRef.set(track)
    }

    private fun releaseAudioTrack() {
        audioTrackRef.getAndSet(null)?.let { track ->
            try {
                track.pause()
                track.flush()
                track.stop()
            } catch (_: Exception) {
            } finally {
                track.release()
            }
        }
    }

    private fun releaseAudioRecord() {
        audioRecordRef.getAndSet(null)?.let { recorder ->
            try {
                if (recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING) {
                    recorder.stop()
                }
            } catch (_: Exception) {
            } finally {
                recorder.release()
            }
        }
    }

    private fun acquireLocks() {
        try {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "LanAudioStream::AudioWakeLock")
            wakeLock?.acquire(6 * 60 * 60 * 1000L)

            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            val lockMode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                WifiManager.WIFI_MODE_FULL_LOW_LATENCY
            } else {
                @Suppress("DEPRECATION")
                WifiManager.WIFI_MODE_FULL_HIGH_PERF
            }
            wifiLock = wm.createWifiLock(lockMode, "LanAudioStream::WifiLock")
            wifiLock?.acquire()
        } catch (_: Exception) {
        }
    }

    private fun releaseLocks() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Exception) {
        }
        wakeLock = null

        try {
            if (wifiLock?.isHeld == true) wifiLock?.release()
        } catch (_: Exception) {
        }
        wifiLock = null
    }

    private fun createNotificationChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Audio bidireccional LAN",
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = "Mantiene activa la transmision de audio entre tu PC y el telefono"
        }
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(channel)
    }

    private fun buildNotification(contentText: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        val stopIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, AudioStreamService::class.java).apply { action = ACTION_STOP },
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_lock_silent_mode_off)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(contentText)
            .setContentIntent(openIntent)
            .setOngoing(true)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Desconectar", stopIntent)
            .build()
    }

    private fun updateNotification(contentText: String) {
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(NOTIFICATION_ID, buildNotification(contentText))
    }
}
