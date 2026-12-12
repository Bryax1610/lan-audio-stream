package com.lanaudio.stream

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.View
import android.widget.LinearLayout
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
import androidx.core.content.ContextCompat
import androidx.core.widget.doAfterTextChanged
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
    private var manualPanelExpanded = false

    private val colorGold = Color.parseColor("#C8A252")
    private val colorGoldBright = Color.parseColor("#E4C47A")
    private val colorCrimson = Color.parseColor("#9E1B24")
    private val colorDarkText = Color.parseColor("#120D0E")
    private val colorBoneText = Color.parseColor("#EAE0D0")
    private val colorMutedText = Color.parseColor("#9A8C7B")
    private val colorCardSelected = Color.parseColor("#221619")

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
                "Se necesita permiso de micrófono para enviar tu voz a la PC",
                Toast.LENGTH_LONG
            ).show()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        AppCompatDelegate.setDefaultNightMode(AppCompatDelegate.MODE_NIGHT_YES)

        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        binding.tvTitle.text = "❖  LAN AUDIO STREAM  ·  v${BuildConfig.VERSION_NAME}"

        requestNotificationPermissionIfNeeded()

        val savedIp = prefs.getString("last_ip", "").orEmpty()
        binding.etIp.setText(savedIp)
        binding.etPort.setText(prefs.getInt("last_port", AudioProtocol.DEFAULT_PORT).toString())
        binding.sliderVolume.value = AudioStreamService.currentVolume

        // Restaurar modo (por defecto Microfono para el caso de uso de Discord + FreeBuds)
        val savedSpeaker = prefs.getBoolean("enable_speaker", false)
        val savedMic = prefs.getBoolean("enable_mic", true)
        val initialModeId = when {
            savedSpeaker && savedMic -> R.id.btnModeDuplex
            savedSpeaker -> R.id.btnModeSpeaker
            else -> R.id.btnModeMic
        }
        binding.toggleMode.check(initialModeId)
        updateModeContextUi(initialModeId)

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
        updateConnectButtonCaption()

        binding.etIp.doAfterTextChanged {
            if (AudioStreamService.state.value.status == ConnectionStatus.DISCONNECTED) {
                updateConnectButtonCaption()
            }
        }

        binding.toggleMode.addOnButtonCheckedListener { _, checkedId, isChecked ->
            if (!isChecked) return@addOnButtonCheckedListener
            updateModeContextUi(checkedId)
            val (spk, mic) = getSelectedDirections()
            prefs.edit()
                .putBoolean("enable_speaker", spk)
                .putBoolean("enable_mic", mic)
                .apply()
        }

        binding.btnToggleManual.setOnClickListener {
            manualPanelExpanded = !manualPanelExpanded
            binding.layoutManualIp.visibility = if (manualPanelExpanded) View.VISIBLE else View.GONE
            binding.btnToggleManual.text = if (manualPanelExpanded) {
                "▾  Ocultar opciones de Cable USB e IP manual"
            } else {
                "▸  Conectar por Cable USB o escribir IP manual"
            }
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

    private fun getSelectedDirections(): Pair<Boolean, Boolean> {
        return when (binding.toggleMode.checkedButtonId) {
            R.id.btnModeSpeaker -> Pair(true, false)
            R.id.btnModeDuplex -> Pair(true, true)
            else -> Pair(false, true)
        }
    }

    private fun updateModeContextUi(checkedId: Int) {
        when (checkedId) {
            R.id.btnModeMic -> {
                binding.tvModeHint.text =
                    "Envía tu voz a la PC (48 kHz sin pérdida). Ideal para Discord mientras escuchas por tus audífonos."
                binding.sectionPlaybackControls.visibility = View.GONE
            }
            R.id.btnModeSpeaker -> {
                binding.tvModeHint.text =
                    "Recibe todo el sonido de tu computadora en el teléfono en tiempo real."
                binding.sectionPlaybackControls.visibility = View.VISIBLE
            }
            R.id.btnModeDuplex -> {
                binding.tvModeHint.text =
                    "Escucha el sonido de la PC y usa el micrófono del teléfono simultáneamente."
                binding.sectionPlaybackControls.visibility = View.VISIBLE
            }
        }
    }

    private fun updateConnectButtonCaption() {
        val ip = binding.etIp.text?.toString()?.trim().orEmpty()
        binding.btnToggleConnect.text = if (ip.isNotEmpty()) {
            "VINCULAR CON $ip"
        } else {
            getString(R.string.btn_connect)
        }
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
        binding.tvLoudness.text = "Amplificador extra: +$db dB"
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
            Toast.makeText(this, "La app ya está sin restricciones de batería", Toast.LENGTH_SHORT).show()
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
                binding.tvUpdateText.text = "✦ Nueva versión disponible: v${update.latestVersion}"
                binding.cardUpdate.visibility = View.VISIBLE
            } else if (manual) {
                Toast.makeText(
                    this@MainActivity,
                    "Ya tienes la última versión (v${BuildConfig.VERSION_NAME})",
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
        val (enableSpeaker, enableMic) = getSelectedDirections()

        if (ip.isEmpty()) {
            if (!manualPanelExpanded) {
                manualPanelExpanded = true
                binding.layoutManualIp.visibility = View.VISIBLE
                binding.btnToggleManual.text = "▾  Ocultar opciones de Cable USB e IP manual"
            }
            Toast.makeText(this, "Toca tu PC detectada arriba o escribe su IP", Toast.LENGTH_SHORT).show()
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
        val (enableSpeaker, enableMic) = getSelectedDirections()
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
        binding.btnModeMic.isEnabled = isIdle
        binding.btnModeSpeaker.isEnabled = isIdle
        binding.btnModeDuplex.isEnabled = isIdle
        binding.btnBufLow.isEnabled = isIdle
        binding.btnBufNormal.isEnabled = isIdle
        binding.btnBufStable.isEnabled = isIdle

        when (state.status) {
            ConnectionStatus.DISCONNECTED -> {
                binding.tvStatus.text = getString(R.string.status_disconnected)
                binding.tvStatus.setTextColor(colorMutedText)
                binding.btnToggleConnect.backgroundTintList = ColorStateList.valueOf(colorGold)
                binding.btnToggleConnect.setTextColor(colorDarkText)
                updateConnectButtonCaption()
                binding.tvStats.visibility = View.GONE
                binding.vuMeter.visibility = View.GONE
                binding.vuMeter.progress = 0
            }
            ConnectionStatus.CONNECTING -> {
                binding.tvStatus.text = "${getString(R.string.status_connecting)} (${state.host})"
                binding.tvStatus.setTextColor(colorGoldBright)
                binding.btnToggleConnect.backgroundTintList = ColorStateList.valueOf(colorCrimson)
                binding.btnToggleConnect.setTextColor(colorBoneText)
                binding.btnToggleConnect.text = getString(R.string.btn_disconnect)
                binding.tvStats.visibility = View.GONE
                binding.vuMeter.visibility = View.GONE
            }
            ConnectionStatus.CONNECTED -> {
                val modeText = when {
                    state.enableSpeaker && state.enableMic -> "Ambos"
                    state.enableMic -> "Micrófono"
                    else -> "Altavoz"
                }
                binding.tvStatus.text = "✦  Vínculo activo con ${state.host} ($modeText)"
                binding.tvStatus.setTextColor(colorGoldBright)
                binding.btnToggleConnect.backgroundTintList = ColorStateList.valueOf(colorCrimson)
                binding.btnToggleConnect.setTextColor(colorBoneText)
                binding.btnToggleConnect.text = getString(R.string.btn_disconnect)
                binding.tvStats.visibility = View.VISIBLE

                if (state.enableSpeaker) {
                    binding.vuMeter.visibility = View.VISIBLE
                    binding.vuMeter.setProgressCompat(state.audioLevel, true)
                } else {
                    binding.vuMeter.visibility = View.GONE
                }

                val lines = mutableListOf<String>()
                if (state.enableMic) {
                    lines.add("🎙 Enviando voz (48 kHz) · Paquetes: ${state.micPacketsSent}")
                }
                if (state.enableSpeaker) {
                    lines.add("🔊 Recibiendo ${state.sampleRate} Hz (${state.codecLabel}) · Perdidos: ${state.packetsLost}")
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

        // Si aun no hay IP escrita y aparece una PC en la red, la pre-llenamos para conectar en 1 toque
        if (servers.isNotEmpty() && binding.etIp.text.isNullOrBlank()) {
            binding.etIp.setText(servers[0].ip)
            binding.etPort.setText(servers[0].port.toString())
            updateConnectButtonCaption()
        }

        for (server in servers) {
            val btn = MaterialButton(
                this,
                null,
                com.google.android.material.R.attr.materialButtonOutlinedStyle
            ).apply {
                text = "✦  ${server.name}   (${server.ip})   ·   Conectar"
                isAllCaps = false
                setTextColor(colorGoldBright)
                backgroundTintList = ColorStateList.valueOf(colorCardSelected)
                strokeColor = ColorStateList.valueOf(colorGold)
                strokeWidth = 2
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply {
                    bottomMargin = 12
                }
                setOnClickListener {
                    binding.etIp.setText(server.ip)
                    binding.etPort.setText(server.port.toString())
                    updateConnectButtonCaption()
                    if (AudioStreamService.state.value.status == ConnectionStatus.DISCONNECTED) {
                        connectToServer()
                    }
                }
            }
            binding.containerServers.addView(btn)
        }
    }
}
