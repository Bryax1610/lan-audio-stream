package com.lanaudio.stream

import android.content.Context
import android.content.Intent
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import androidx.core.content.ContextCompat

class QsTileService : TileService() {

    override fun onStartListening() {
        super.onStartListening()
        updateTileState()
    }

    override fun onClick() {
        super.onClick()
        val state = AudioStreamService.state.value
        if (state.status == ConnectionStatus.DISCONNECTED) {
            val prefs = getSharedPreferences("lan_audio_prefs", Context.MODE_PRIVATE)
            val ip = prefs.getString("last_ip", "").orEmpty().trim()
            val port = prefs.getInt("last_port", AudioProtocol.DEFAULT_PORT)
            val enableSpeaker = prefs.getBoolean("enable_speaker", true)
            val enableMic = prefs.getBoolean("enable_mic", false)
            val bufferMult = prefs.getInt("buffer_multiplier", 2)

            if (ip.isEmpty()) {
                val openApp = Intent(this, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivityAndCollapse(openApp)
                return
            }

            val startIntent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_START
                putExtra(AudioStreamService.EXTRA_HOST, ip)
                putExtra(AudioStreamService.EXTRA_PORT, port)
                putExtra(AudioStreamService.EXTRA_ENABLE_SPEAKER, enableSpeaker)
                putExtra(AudioStreamService.EXTRA_ENABLE_MIC, enableMic)
                putExtra(AudioStreamService.EXTRA_BUFFER_MULTIPLIER, bufferMult)
            }
            try {
                ContextCompat.startForegroundService(this, startIntent)
            } catch (_: Exception) {
                val openApp = Intent(this, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivityAndCollapse(openApp)
            }
        } else {
            val stopIntent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_STOP
            }
            startService(stopIntent)
        }
        updateTileState()
    }

    private fun updateTileState() {
        val tile = qsTile ?: return
        val state = AudioStreamService.state.value
        when (state.status) {
            ConnectionStatus.CONNECTED -> {
                tile.state = Tile.STATE_ACTIVE
                tile.label = getString(R.string.app_name)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    tile.subtitle = state.host
                }
            }
            ConnectionStatus.CONNECTING -> {
                tile.state = Tile.STATE_ACTIVE
                tile.label = getString(R.string.app_name)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    tile.subtitle = "Conectando…"
                }
            }
            ConnectionStatus.DISCONNECTED -> {
                tile.state = Tile.STATE_INACTIVE
                tile.label = getString(R.string.app_name)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    tile.subtitle = "Desconectado"
                }
            }
        }
        tile.updateTile()
    }
}
