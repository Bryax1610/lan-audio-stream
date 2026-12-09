package com.lanaudio.stream

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.View
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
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
    private var latestReleaseUrl: String? = null

    private val notificationPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { }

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
        val savedDark = getSharedPreferences("lan_audio_prefs", Context.MODE_PRIVATE)
            .getBoolean("dark_mode", false)
        AppCompatDelegate.setDefaultNightMode(
            if (savedDark) AppCompatDelegate.MODE_NIGHT_YES else AppCompatDelegate.MODE_NIGHT_NO
        )

        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        binding.tvTitle.text = "${getString(R.string.app_name)} v${BuildConfig.VERSION_NAME}"
        binding.btnThemeToggle.text = if (savedDark) "Claro" else "Oscuro"

        requestNotificationPermissionIfNeeded()

        binding.etIp.setText(prefs.getString("last_ip", ""))
        binding.etPort.setText(prefs.getInt("last_port", AudioProtocol.DEFAULT_PORT).toString())
        binding.switchSpeaker.isChecked = prefs.getBoolean("enable_speaker", true)
        binding.switchMic.isChecked = prefs.getBoolean("enable_mic", true)
        binding.sliderVolume.value = AudioStreamService.currentVolume

        val savedLoudness = prefs.getInt("loudness_mb", AudioStreamService.currentLoudnessMb)
        binding.sliderLoudness.value = savedLoudness.toFloat().coerceIn(0f, 3000f)
        updateLoudnessLabel(savedLoudness)

        val savedBuf = prefs.getInt("buffer_multiplier", 2)
        val checkedBufId = when (savedBuf) {
            1 -> R.id.btnBufLow
            4 -> R.id.btnBufStable
            else -> R.id.btnBufNormal
        }
        binding.toggleBuffer.check(checkedBufId)

        binding.btnThemeToggle.setOnClickListener {
            val nextDark = !prefs.getBoolean("dark_mode", false)
            prefs.edit().putBoolean("dark_mode", nextDark).apply()
            AppCompatDelegate.setDefaultNightMode(
                if (nextDark) AppCompatDelegate.MODE_NIGHT_YES else AppCompatDelegate.MODE_NIGHT_NO
            )
        }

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

        binding.sliderLoudness.addOnChangeListener { _, value, _ ->
            val mb = value.toInt()
            updateLoudnessLabel(mb)
            prefs.edit().putInt("loudness_mb", mb).apply()
            val intent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_SET_LOUDNESS
                putExtra(AudioStreamService.EXTRA_LOUDNESS_MB, mb)
            }
            if (AudioStreamService.state.value.status != ConnectionStatus.DISCONNECTED) {
                startService(intent)
            }
        }

        binding.toggleBuffer.addOnButtonCheckedListener { _, checkedId, isChecked ->
            if (!isChecked) return@addOnButtonCheckedListener
            val mult = when (checkedId) {
                R.id.btnBufLow -> 1
                R.id.btnBufStable -> 4
                else -> 2
            }
            prefs.edit().putInt("buffer_multiplier", mult).apply()
        }

        binding.btnUsbTether.setOnClickListener {
            openUsbTetheringSettings()
        }

        binding.btnBattery.setOnClickListener {
            openBatteryOptimizationSettings()
        }

        binding.btnCheckUpdate.setOnClickListener {
            checkForUpdates(manual = true)
        }

        binding.btnDownloadUpdate.setOnClickListener {
            latestReleaseUrl?.let { url ->
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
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

        checkForUpdates(manual = false)
    }

    private fun openUsbTetheringSettings() {
        try {
            val intent = Intent().apply {
                setClassName("com.android.settings", "com.android.settings.TetherSettings")
            }
            startActivity(intent)
        } catch (_: Exception) {
            try {
                startActivity(Intent(Settings.ACTION_WIRELESS_SETTINGS))
            } catch (_: Exception) {
                startActivity(Intent(Settings.ACTION_SETTINGS))
            }
        }
    }

    private fun updateLoudnessLabel(mb: Int) {
        val db = mb / 100
        binding.tvLoudness.text = "Amplificador de volumen (Loudness Enhancer): +$db dB"
    }

    private fun getSelectedBufferMultiplier(): Int {
        return when (binding.toggleBuffer.checkedButtonId) {
            R.id.btnBufLow -> 1
            R.id.btnBufStable -> 4
            else -> 2
        }
    }

    @SuppressLint("BatteryLife")
    private fun openBatteryOptimizationSettings() {
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        if (pm.isIgnoringBatteryOptimizations(packageName)) {
            Toast.makeText(this, "La app ya esta excluida del ahorro de bateria", Toast.LENGTH_SHORT).show()
            return
        }
        try {
            val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                data = Uri.parse("package:$packageName")
            }
            startActivity(intent)
        } catch (_: Exception) {
            startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
        }
    }

    private fun checkForUpdates(manual: Boolean) {
        lifecycleScope.launch {
            val update = UpdateChecker.checkForUpdate(BuildConfig.VERSION_NAME)
            if (update != null) {
                latestReleaseUrl = update.releaseUrl
                binding.tvUpdateText.text = "Nueva version disponible: v${update.latestVersion}"
                binding.cardUpdate.visibility = View.VISIBLE
            } else if (manual) {
                Toast.makeText(
                    this@MainActivity,
                    "Ya tienes la ultima version (v${BuildConfig.VERSION_NAME})",
                    Toast.LENGTH_SHORT
                ).show()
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
        val bufferMult = getSelectedBufferMultiplier()

        prefs.edit()
            .putString("last_ip", ip)
            .putInt("last_port", port)
            .putBoolean("enable_speaker", enableSpeaker)
            .putBoolean("enable_mic", enableMic)
            .putInt("buffer_multiplier", bufferMult)
            .apply()

        val intent = Intent(this, AudioStreamService::class.java).apply {
            action = AudioStreamService.ACTION_START
            putExtra(AudioStreamService.EXTRA_HOST, ip)
            putExtra(AudioStreamService.EXTRA_PORT, port)
            putExtra(AudioStreamService.EXTRA_ENABLE_SPEAKER, enableSpeaker)
            putExtra(AudioStreamService.EXTRA_ENABLE_MIC, enableMic)
            putExtra(AudioStreamService.EXTRA_BUFFER_MULTIPLIER, bufferMult)
        }
        ContextCompat.startForegroundService(this, intent)

        val savedLoudness = binding.sliderLoudness.value.toInt()
        if (savedLoudness > 0) {
            startService(
                Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_SET_LOUDNESS
                    putExtra(AudioStreamService.EXTRA_LOUDNESS_MB, savedLoudness)
                }
            )
        }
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
        binding.btnBufLow.isEnabled = isIdle
        binding.btnBufNormal.isEnabled = isIdle
        binding.btnBufStable.isEnabled = isIdle

        when (state.status) {
            ConnectionStatus.DISCONNECTED -> {
                binding.tvStatus.text = getString(R.string.status_disconnected)
                binding.btnToggleConnect.text = getString(R.string.btn_connect)
                binding.tvStats.visibility = View.GONE
                binding.vuMeter.visibility = View.GONE
                binding.vuMeter.progress = 0
            }
            ConnectionStatus.CONNECTING -> {
                binding.tvStatus.text = "${getString(R.string.status_connecting)} (${state.host}:${state.port})"
                binding.btnToggleConnect.text = getString(R.string.btn_disconnect)
                binding.tvStats.visibility = View.GONE
                binding.vuMeter.visibility = View.GONE
            }
            ConnectionStatus.CONNECTED -> {
                val modeText = when {
                    state.enableSpeaker && state.enableMic -> "Bidireccional"
                    state.enableMic -> "Microfono -> PC"
                    else -> "PC -> Telefono"
                }
                binding.tvStatus.text = "${getString(R.string.status_connected)} a ${state.host} ($modeText)"
                binding.btnToggleConnect.text = getString(R.string.btn_disconnect)
                binding.tvStats.visibility = View.VISIBLE

                if (state.enableSpeaker) {
                    binding.vuMeter.visibility = View.VISIBLE
                    binding.vuMeter.setProgressCompat(state.audioLevel, true)
                } else {
                    binding.vuMeter.visibility = View.GONE
                }

                val lines = mutableListOf<String>()
                if (state.enableSpeaker) {
                    lines.add("PC -> Tel: ${state.sampleRate} Hz, ${state.channels} ch (${state.codecLabel}) | Rx: ${state.packetsReceived} | Perdidos: ${state.packetsLost}")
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
