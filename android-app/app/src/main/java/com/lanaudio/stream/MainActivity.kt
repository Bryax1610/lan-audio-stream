package com.lanaudio.stream

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.View
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.google.android.material.button.MaterialButton
import com.lanaudio.stream.databinding.ActivityMainBinding
import kotlinx.coroutines.launch

class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private val discovery = ServerDiscovery()

    private val prefs by lazy {
        getSharedPreferences("lan_audio_prefs", Context.MODE_PRIVATE)
    }

    private var pendingConnectAfterMicPermission = false

    private val notificationPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { /* Continuamos independientemente del resultado */ }

    private val micPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted && pendingConnectAfterMicPermission) {
            pendingConnectAfterMicPermission = false
            launchStreamService()
        } else if (!granted) {
            pendingConnectAfterMicPermission = false
            Toast.makeText(
                this,
                "Se necesita permiso de microfono para enviar audio a la PC",
                Toast.LENGTH_LONG
            ).show()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        requestNotificationPermissionIfNeeded()

        binding.etIp.setText(prefs.getString("last_ip", ""))
        binding.etPort.setText(prefs.getInt("last_port", AudioProtocol.DEFAULT_PORT).toString())
        binding.switchSpeaker.isChecked = prefs.getBoolean("enable_speaker", true)
        binding.switchMic.isChecked = prefs.getBoolean("enable_mic", true)
        binding.sliderVolume.value = AudioStreamService.currentVolume

        binding.btnToggleConnect.setOnClickListener {
            val current = AudioStreamService.state.value.status
            if (current == ConnectionStatus.DISCONNECTED) {
                connectToServer()
            } else {
                disconnectFromServer()
            }
        }

        binding.btnRefresh.setOnClickListener {
            lifecycleScope.launch {
                discovery.sendDiscoverProbe()
            }
        }

        binding.sliderVolume.addOnChangeListener { _, value, _ ->
            val intent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_SET_VOLUME
                putExtra(AudioStreamService.EXTRA_VOLUME, value)
            }
            if (AudioStreamService.state.value.status != ConnectionStatus.DISCONNECTED) {
                startService(intent)
            }
        }

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch {
                    discovery.listenLoop()
                }
                launch {
                    discovery.servers.collect { servers ->
                        renderDiscoveredServers(servers)
                    }
                }
                launch {
                    AudioStreamService.state.collect { state ->
                        renderStreamState(state)
                    }
                }
            }
        }
    }

    private fun requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) {
                notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }

    private fun connectToServer() {
        val ip = binding.etIp.text?.toString()?.trim().orEmpty()
        val enableSpeaker = binding.switchSpeaker.isChecked
        val enableMic = binding.switchMic.isChecked

        if (ip.isEmpty()) {
            Toast.makeText(this, "Ingresa la IP de la PC o selecciona una de la lista", Toast.LENGTH_SHORT).show()
            return
        }

        if (!enableSpeaker && !enableMic) {
            Toast.makeText(this, "Activa al menos una direccion de audio", Toast.LENGTH_SHORT).show()
            return
        }

        if (enableMic) {
            val hasMic = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.RECORD_AUDIO
            ) == PackageManager.PERMISSION_GRANTED
            if (!hasMic) {
                pendingConnectAfterMicPermission = true
                micPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
                return
            }
        }

        launchStreamService()
    }

    private fun launchStreamService() {
        val ip = binding.etIp.text?.toString()?.trim().orEmpty()
        val port = binding.etPort.text?.toString()?.trim()?.toIntOrNull() ?: AudioProtocol.DEFAULT_PORT
        val enableSpeaker = binding.switchSpeaker.isChecked
        val enableMic = binding.switchMic.isChecked

        prefs.edit()
            .putString("last_ip", ip)
            .putInt("last_port", port)
            .putBoolean("enable_speaker", enableSpeaker)
            .putBoolean("enable_mic", enableMic)
            .apply()

        val intent = Intent(this, AudioStreamService::class.java).apply {
            action = AudioStreamService.ACTION_START
            putExtra(AudioStreamService.EXTRA_HOST, ip)
            putExtra(AudioStreamService.EXTRA_PORT, port)
            putExtra(AudioStreamService.EXTRA_ENABLE_SPEAKER, enableSpeaker)
            putExtra(AudioStreamService.EXTRA_ENABLE_MIC, enableMic)
        }
        ContextCompat.startForegroundService(this, intent)
    }

    private fun disconnectFromServer() {
        val intent = Intent(this, AudioStreamService::class.java).apply {
            action = AudioStreamService.ACTION_STOP
        }
        startService(intent)
    }

    private fun renderStreamState(state: StreamState) {
        val isIdle = state.status == ConnectionStatus.DISCONNECTED
        binding.etIp.isEnabled = isIdle
        binding.etPort.isEnabled = isIdle
        binding.switchSpeaker.isEnabled = isIdle
        binding.switchMic.isEnabled = isIdle

        when (state.status) {
            ConnectionStatus.DISCONNECTED -> {
                binding.tvStatus.text = getString(R.string.status_disconnected)
                binding.btnToggleConnect.text = getString(R.string.btn_connect)
                binding.tvStats.visibility = View.GONE
            }
            ConnectionStatus.CONNECTING -> {
                binding.tvStatus.text = "${getString(R.string.status_connecting)} (${state.host}:${state.port})"
                binding.btnToggleConnect.text = getString(R.string.btn_disconnect)
                binding.tvStats.visibility = View.GONE
            }
            ConnectionStatus.CONNECTED -> {
                val modeText = when {
                    state.enableSpeaker && state.enableMic -> "Bidireccional"
                    state.enableMic -> "Microfono -> PC"
                    else -> "PC -> Telefono"
                }
                binding.tvStatus.text = "${getString(R.string.status_connected)} a ${state.host}:${state.port} ($modeText)"
                binding.btnToggleConnect.text = getString(R.string.btn_disconnect)
                binding.tvStats.visibility = View.VISIBLE

                val lines = mutableListOf<String>()
                if (state.enableSpeaker) {
                    lines.add("PC -> Tel: ${state.sampleRate} Hz, ${state.channels} ch | Recibidos: ${state.packetsReceived} | Perdidos: ${state.packetsLost}")
                }
                if (state.enableMic) {
                    lines.add("Tel -> PC: ${AudioProtocol.MIC_SAMPLE_RATE} Hz, mono | Enviados: ${state.micPacketsSent}")
                }
                binding.tvStats.text = lines.joinToString("\n")
            }
        }

        state.errorMessage?.let { msg ->
            Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
        }
    }

    private fun renderDiscoveredServers(servers: List<DiscoveredServer>) {
        binding.containerServers.removeAllViews()
        binding.tvNoServers.visibility = if (servers.isEmpty()) View.VISIBLE else View.GONE

        for (server in servers) {
            val btn = MaterialButton(this, null, com.google.android.material.R.attr.materialButtonOutlinedStyle).apply {
                text = "${server.name}  (${server.ip}:${server.port})"
                isAllCaps = false
                setOnClickListener {
                    binding.etIp.setText(server.ip)
                    binding.etPort.setText(server.port.toString())
                    if (AudioStreamService.state.value.status == ConnectionStatus.DISCONNECTED) {
                        connectToServer()
                    }
                }
            }
            binding.containerServers.addView(btn)
        }
    }
}
