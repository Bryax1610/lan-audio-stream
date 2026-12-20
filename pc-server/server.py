"""
LAN Audio Stream v3.0 - Servidor bidireccional de audio para Windows (WASAPI <-> UDP).

Funciones:
- PC -> Telefono (LANA): WASAPI loopback en PCM16 sin perdida o IMA ADPCM 4:1.
- Telefono -> PC (LANM): Recibe microfono del telefono, aplica ganancia y reproduce en Windows.
- Modos reales: duplex, playback (solo PC -> Tel), mic (solo Tel -> PC).
- Medidores VU en vivo (pc_level, mic_level) y Auto-Mute de parlantes fisicos via pycaw.
"""

import argparse
import collections
import json
import socket
import struct
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

import pyaudiowpatch as pyaudio

from codec import apply_gain_pcm16, compute_peak_level_pcm16, encode_ima_adpcm

MAGIC_PC_TO_PHONE = b"LANA"
MAGIC_PHONE_TO_PC = b"LANM"
HEADER_FMT = "!4sIHBB"  # magic(4), seq(4), rate/100(2), channels(1), bits(1)
HEADER_SIZE = struct.calcsize(HEADER_FMT)

DEFAULT_PORT = 55555
DISCOVERY_PORT = 55556
CLIENT_TIMEOUT_SEC = 8.0
CHUNK_MS = 5  # 5 ms por paquete en PC -> Telefono


def get_local_ips() -> List[str]:
    """Obtiene las direcciones IP locales de la PC (priorizando la principal y USB)."""
    ips: List[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                ips.append(primary)
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass

    return ips or ["127.0.0.1"]


def detect_usb_tethering_ip() -> Optional[str]:
    """Detecta si hay una interfaz de red tipica de anclaje USB de Android (RNDIS)."""
    for ip in get_local_ips():
        if ip.startswith("192.168.42.") or ip.startswith("192.168.43.") or ip.startswith("192.168.137."):
            return ip
    return None


def list_audio_devices(p: pyaudio.PyAudio) -> Tuple[List[dict], List[dict]]:
    """Lista dispositivos WASAPI loopback (captura PC) y salidas de audio (destino microfono)."""
    loopbacks = list(p.get_loopback_device_info_generator())
    outputs: List[dict] = []
    wasapi_idx = p.get_host_api_info_by_type(pyaudio.paWASAPI)["index"]
    for i in range(p.get_device_count()):
        dev = p.get_device_info_by_index(i)
        if (
            dev["hostApi"] == wasapi_idx
            and dev["maxOutputChannels"] > 0
            and not dev.get("isLoopbackDevice", False)
        ):
            outputs.append(dev)
    return loopbacks, outputs


def query_devices_snapshot() -> Tuple[List[dict], List[dict], Optional[int], Optional[int]]:
    """Devuelve listas de dispositivos loopback/salida y los indices recomendados por defecto."""
    with pyaudio.PyAudio() as p:
        loopbacks, outputs = list_audio_devices(p)
        default_lb_idx: Optional[int] = None
        default_out_idx: Optional[int] = None
        try:
            default_lb_idx = int(get_default_loopback(p)["index"])
        except Exception:
            if loopbacks:
                default_lb_idx = int(loopbacks[0]["index"])
        try:
            default_out_idx = int(get_default_mic_output(p, None)["index"])
        except Exception:
            if outputs:
                default_out_idx = int(outputs[0]["index"])
        return loopbacks, outputs, default_lb_idx, default_out_idx


def get_default_loopback(p: pyaudio.PyAudio) -> dict:
    """Obtiene el dispositivo loopback correspondiente a la salida predeterminada."""
    wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])

    if not default_speakers.get("isLoopbackDevice", False):
        for loopback in p.get_loopback_device_info_generator():
            if default_speakers["name"] in loopback["name"]:
                return loopback
        raise RuntimeError(
            "No se encontro un dispositivo WASAPI loopback para la salida predeterminada."
        )
    return default_speakers


def get_default_mic_output(p: pyaudio.PyAudio, requested_index: Optional[int]) -> dict:
    """Selecciona el dispositivo de salida donde se reproducira el microfono del telefono."""
    if requested_index is not None:
        return p.get_device_info_by_index(requested_index)

    _, outputs = list_audio_devices(p)
    # 1. Priorizar explicitamente 'CABLE Input' estandar (evitando 'CABLE In 16ch')
    for dev in outputs:
        name_lower = dev["name"].lower()
        if "cable input" in name_lower and "16ch" not in name_lower:
            return dev
    for dev in outputs:
        name_lower = dev["name"].lower()
        if ("vb-audio" in name_lower or "virtual mic" in name_lower) and "16ch" not in name_lower:
            return dev

    wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    return p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])


def extract_stereo(raw_bytes: bytes, total_channels: int) -> bytes:
    """Si el dispositivo tiene mas de 2 canales (ej. 5.1), extrae los 2 canales frontales."""
    if total_channels <= 2:
        return raw_bytes
    frame_size = total_channels * 2
    out = bytearray((len(raw_bytes) // frame_size) * 4)
    out_idx = 0
    for i in range(0, len(raw_bytes), frame_size):
        out[out_idx : out_idx + 4] = raw_bytes[i : i + 4]
        out_idx += 4
    return bytes(out)


def convert_channels_pcm16(pcm: bytes, src_channels: int, dst_channels: int) -> bytes:
    """Convierte PCM 16-bit entre mono (1 ch) y estereo (2 ch) sin dependencias externas."""
    if src_channels == dst_channels:
        return pcm
    if src_channels == 1 and dst_channels == 2:
        out = bytearray(len(pcm) * 2)
        j = 0
        for i in range(0, len(pcm), 2):
            sample = pcm[i : i + 2]
            out[j : j + 2] = sample
            out[j + 2 : j + 4] = sample
            j += 4
        return bytes(out)
    if src_channels == 2 and dst_channels == 1:
        out = bytearray(len(pcm) // 2)
        j = 0
        for i in range(0, len(pcm), 4):
            out[j : j + 2] = pcm[i : i + 2]
            j += 2
        return bytes(out)
    return pcm


class PcSpeakerAutoMuter:
    """Silencia y restaura de forma segura el altavoz predeterminado de Windows via pycaw."""

    def __init__(self, log_fn: Callable[[str], None]) -> None:
        self.log = log_fn
        self.muted_by_us = False
        self._lock = threading.Lock()

    def set_muted(self, mute: bool) -> None:
        with self._lock:
            if mute and self.muted_by_us:
                return
            if not mute and not self.muted_by_us:
                return
            try:
                import comtypes
                from pycaw.pycaw import AudioUtilities

                comtypes.CoInitialize()
                try:
                    speakers = AudioUtilities.GetSpeakers()
                    if speakers is None:
                        return
                    vol = speakers.EndpointVolume
                    if mute:
                        already_muted = bool(vol.GetMute())
                        if not already_muted:
                            vol.SetMute(1, None)
                            self.muted_by_us = True
                            self.log("[AUTO-MUTE] Parlantes de la PC silenciados automaticamente.")
                    else:
                        vol.SetMute(0, None)
                        self.muted_by_us = False
                        self.log("[AUTO-MUTE] Sonido de la PC restaurado.")
                finally:
                    comtypes.CoUninitialize()
            except Exception as exc:
                self.log(f"[!] Auto-Mute no disponible: {exc}")
                self.muted_by_us = False


def resample_mono_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Remuestreo lineal ligero para PCM 16-bit mono cuando difieren las frecuencias."""
    if src_rate == dst_rate or src_rate <= 0 or dst_rate <= 0 or len(pcm) < 4:
        return pcm
    import array

    src = array.array("h")
    src.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    n_src = len(src)
    n_dst = max(1, int(round(n_src * dst_rate / src_rate)))
    dst = array.array("h", [0]) * n_dst
    ratio = (n_src - 1) / max(1, n_dst - 1)
    for i in range(n_dst):
        pos = i * ratio
        idx = int(pos)
        if idx >= n_src - 1:
            dst[i] = src[n_src - 1]
        else:
            frac = pos - idx
            dst[i] = int(src[idx] * (1.0 - frac) + src[idx + 1] * frac)
    return dst.tobytes()


class MicOutputPlayer:
    """Reproduce en un dispositivo de salida de Windows el audio recibido desde el telefono.

    IMPORTANTE: Abre el stream WASAPI en el mismo hilo donde se inicializo PyAudio (COM),
    evitando el error [Errno -9999] CO_E_NOTINITIALIZED al recibir paquetes desde otro hilo.
    """

    def __init__(
        self,
        pa: pyaudio.PyAudio,
        device: dict,
        log_fn: Callable[[str], None] = print,
    ) -> None:
        self.pa = pa
        self.device = device
        self.log = log_fn
        self.out_channels = min(int(device["maxOutputChannels"]), 2)
        self.target_rate = int(device["defaultSampleRate"]) or 48000
        self.stream: Optional[pyaudio.Stream] = None
        self.byte_buf = bytearray()
        self.lock = threading.Lock()
        self.active = False
        self.buffering = True

        bytes_per_sec = self.target_rate * self.out_channels * 2
        self.prebuffer_bytes = int(bytes_per_sec * 0.030)  # 30 ms anti-jitter
        self.max_buffer_bytes = int(bytes_per_sec * 0.180)  # tope 180 ms baja latencia

        self._open_stream_on_init_thread()

    def _open_stream_on_init_thread(self) -> None:
        frames_per_buffer = max(240, int(self.target_rate * 0.010))

        def callback(in_data, frame_count, time_info, status):
            bytes_needed = frame_count * self.out_channels * 2
            with self.lock:
                if self.buffering:
                    if len(self.byte_buf) >= self.prebuffer_bytes:
                        self.buffering = False
                    else:
                        return (b"\x00" * bytes_needed, pyaudio.paContinue)

                avail = len(self.byte_buf)
                if avail >= bytes_needed:
                    out = bytes(self.byte_buf[:bytes_needed])
                    del self.byte_buf[:bytes_needed]
                    return (out, pyaudio.paContinue)

                if avail > 0:
                    out = bytes(self.byte_buf) + (b"\x00" * (bytes_needed - avail))
                    self.byte_buf.clear()
                else:
                    out = b"\x00" * bytes_needed
                self.buffering = True
                return (out, pyaudio.paContinue)

        try:
            self.stream = self.pa.open(
                format=pyaudio.paInt16,
                channels=self.out_channels,
                rate=self.target_rate,
                output=True,
                output_device_index=self.device["index"],
                frames_per_buffer=frames_per_buffer,
                stream_callback=callback,
            )
            self.stream.start_stream()
            self.active = True
            self.log(
                f"[MIC] Salida de microfono lista en: "
                f"[{self.device['index']}] {self.device['name']} ({self.target_rate} Hz, {self.out_channels} ch)"
            )
        except Exception as exc:
            self.log(f"[!] Error al abrir salida para microfono ({self.target_rate} Hz): {exc}")
            self.stream = None
            self.active = False

    def feed(self, pcm: bytes, sample_rate: int, channels: int, gain: float = 1.0) -> float:
        gained = apply_gain_pcm16(pcm, gain)
        level = compute_peak_level_pcm16(gained)
        if not self.active:
            return level

        mono_or_src = (
            convert_channels_pcm16(gained, channels, 1)
            if sample_rate != self.target_rate and channels != 1
            else gained
        )
        if sample_rate != self.target_rate:
            resampled = resample_mono_pcm16(mono_or_src, sample_rate, self.target_rate)
            converted = convert_channels_pcm16(resampled, 1, self.out_channels)
        else:
            converted = convert_channels_pcm16(gained, channels, self.out_channels)

        with self.lock:
            if len(self.byte_buf) + len(converted) > self.max_buffer_bytes:
                drop = (len(self.byte_buf) + len(converted)) - self.max_buffer_bytes
                del self.byte_buf[:drop]
            self.byte_buf.extend(converted)
        return level

    def close(self) -> None:
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
            self.active = False
        with self.lock:
            self.byte_buf.clear()


class BidirectionalAudioServer:
    def __init__(
        self,
        port: int,
        loopback_index: Optional[int],
        mic_output_index: Optional[int],
        name: str,
        bind_ip: str = "0.0.0.0",
        mode: str = "duplex",  # "duplex", "playback", "mic"
        compress: bool = False,
        mic_gain: float = 1.0,
        auto_mute: bool = False,
        on_log: Optional[Callable[[str], None]] = None,
        on_clients_changed: Optional[Callable[[List[dict]], None]] = None,
        on_levels: Optional[Callable[[float, float], None]] = None,
        on_stopped: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        self.port = port
        self.loopback_index = loopback_index
        self.mic_output_index = mic_output_index
        self.name = name
        self.bind_ip = bind_ip or "0.0.0.0"
        self.mode = mode if mode in ("duplex", "playback", "mic") else "duplex"
        self.compress = compress
        self.mic_gain = max(0.0, min(3.0, mic_gain))
        self.auto_mute = auto_mute

        self.on_log = on_log or print
        self.on_clients_changed = on_clients_changed
        self.on_levels = on_levels
        self.on_stopped = on_stopped

        self.running = threading.Event()
        self.running.set()

        # Clientes: (ip, port) -> (last_seen, client_name, mode, wants_pc_audio)
        self.clients_lock = threading.Lock()
        self.clients: Dict[Tuple[str, int], Tuple[float, str, str, bool]] = {}

        self.sock: Optional[socket.socket] = None
        self.sample_rate = 48000
        self.out_channels = 2
        self.seq = 0
        self.mic_player: Optional[MicOutputPlayer] = None
        self.auto_muter = PcSpeakerAutoMuter(self.on_log)
        self._main_thread: Optional[threading.Thread] = None

        self._pc_level = 0.0
        self._mic_level = 0.0
        self._last_mic_rx = 0.0

    def set_compress(self, enabled: bool) -> None:
        self.compress = enabled

    def set_mic_gain(self, gain: float) -> None:
        self.mic_gain = max(0.0, min(3.0, gain))

    def set_auto_mute(self, enabled: bool) -> None:
        self.auto_mute = enabled
        self._sync_auto_mute()

    def _sync_auto_mute(self) -> None:
        with self.clients_lock:
            has_rx_clients = any(wants_rx for _, _, _, wants_rx in self.clients.values())
        should_mute = self.auto_mute and has_rx_clients and self.mode in ("duplex", "playback")
        self.auto_muter.set_muted(should_mute)

    def _emit_clients(self) -> None:
        self._sync_auto_mute()
        if self.on_clients_changed is None:
            return
        with self.clients_lock:
            snapshot = [
                {
                    "name": cname,
                    "ip": addr[0],
                    "port": addr[1],
                    "mode": mode,
                }
                for addr, (_, cname, mode, _) in self.clients.items()
            ]
        try:
            self.on_clients_changed(snapshot)
        except Exception:
            pass

    def _level_reporter_loop(self) -> None:
        """Reporta niveles VU suaves (~18 FPS) hacia la interfaz grafica."""
        while self.running.is_set():
            now = time.monotonic()
            if now - self._last_mic_rx > 0.25:
                self._mic_level *= 0.5
                if self._mic_level < 0.01:
                    self._mic_level = 0.0
            if self.mode == "mic":
                self._pc_level = 0.0
            if self.on_levels is not None:
                try:
                    self.on_levels(self._pc_level, self._mic_level)
                except Exception:
                    pass
            time.sleep(0.055)

    def _udp_receive_loop(self) -> None:
        """Recibe mensajes de control (HELLO/BYE) y paquetes de microfono (LANM)."""
        assert self.sock is not None
        allow_mic = self.mode in ("duplex", "mic")

        while self.running.is_set():
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                self._prune_clients()
                continue
            except OSError:
                break

            # 1. Paquete de audio del microfono del telefono (LANM)
            if len(data) > HEADER_SIZE and data[:4] == MAGIC_PHONE_TO_PC:
                if allow_mic and self.mic_player is not None:
                    _, _, rate_div_100, channels, bits = struct.unpack(
                        HEADER_FMT, data[:HEADER_SIZE]
                    )
                    if bits == 16:
                        lvl = self.mic_player.feed(
                            data[HEADER_SIZE:], rate_div_100 * 100, channels, self.mic_gain
                        )
                        self._mic_level = lvl
                        self._last_mic_rx = time.monotonic()
                with self.clients_lock:
                    if addr in self.clients:
                        _, cname, mode, wants_rx = self.clients[addr]
                        self.clients[addr] = (time.monotonic(), cname, mode, wants_rx)
                continue

            # 2. Mensajes de control (HELLO / BYE)
            msg = data.decode("utf-8", errors="ignore").strip()
            if msg.startswith("HELLO"):
                parts = msg.split(":")
                client_name = parts[1] if len(parts) >= 2 and parts[1] else addr[0]
                client_mode = parts[2].upper() if len(parts) >= 3 else "DUPLEX"
                wants_rx = client_mode in ("RX", "DUPLEX") and self.mode in ("duplex", "playback")

                with self.clients_lock:
                    prev = self.clients.get(addr)
                    self.clients[addr] = (time.monotonic(), client_name, client_mode, wants_rx)
                    changed = prev is None or prev[2] != client_mode

                if changed:
                    self.on_log(
                        f"[+] Cliente conectado: {client_name} ({addr[0]}:{addr[1]}) [modo: {client_mode}]"
                    )
                    self._emit_clients()

                ack = f"ACK:{self.sample_rate}:{self.out_channels}".encode("utf-8")
                try:
                    self.sock.sendto(ack, addr)
                except OSError:
                    pass
            elif msg.startswith("BYE"):
                with self.clients_lock:
                    removed = self.clients.pop(addr, None)
                if removed:
                    self.on_log(
                        f"[-] Cliente desconectado: {removed[1]} ({addr[0]}:{addr[1]})"
                    )
                    self._emit_clients()

            self._prune_clients()

    def _prune_clients(self) -> None:
        now = time.monotonic()
        removed_any = False
        with self.clients_lock:
            expired = [
                addr
                for addr, (last_seen, _, _, _) in self.clients.items()
                if now - last_seen > CLIENT_TIMEOUT_SEC
            ]
            for addr in expired:
                _, cname, _, _ = self.clients.pop(addr)
                self.on_log(f"[!] Cliente sin respuesta (timeout): {cname} ({addr[0]}:{addr[1]})")
                removed_any = True
        if removed_any:
            self._emit_clients()

    def _discovery_loop(self) -> None:
        """Anuncia el servidor en la red local por UDP broadcast (puerto 55556)."""
        disc_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        disc_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        disc_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        disc_sock.settimeout(1.0)
        try:
            disc_sock.bind(("0.0.0.0", DISCOVERY_PORT))
        except OSError:
            pass

        payload = json.dumps(
            {
                "app": "lan-audio-stream",
                "name": self.name,
                "port": self.port,
                "sample_rate": self.sample_rate,
                "channels": self.out_channels,
                "bidirectional": True,
                "mode": self.mode,
            }
        ).encode("utf-8")

        last_broadcast = 0.0
        while self.running.is_set():
            now = time.monotonic()
            if now - last_broadcast >= 2.0:
                try:
                    disc_sock.sendto(payload, ("255.255.255.255", DISCOVERY_PORT))
                except OSError:
                    pass
                last_broadcast = now

            try:
                data, addr = disc_sock.recvfrom(256)
                if data.strip() == b"DISCOVER":
                    disc_sock.sendto(payload, addr)
            except socket.timeout:
                continue
            except OSError:
                time.sleep(0.5)

        disc_sock.close()

    def start_background(self) -> None:
        self._main_thread = threading.Thread(target=self.run, daemon=True)
        self._main_thread.start()

    def stop(self) -> None:
        self.running.clear()
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass

    def run(self) -> None:
        error_msg: Optional[str] = None
        stream: Optional[pyaudio.Stream] = None
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.sock.bind((self.bind_ip, self.port))
            self.sock.settimeout(0.5)

            with pyaudio.PyAudio() as p:
                allow_playback = self.mode in ("duplex", "playback")
                allow_mic = self.mode in ("duplex", "mic")

                if allow_mic:
                    mic_out_dev = get_default_mic_output(p, self.mic_output_index)
                    self.mic_player = MicOutputPlayer(p, mic_out_dev, log_fn=self.on_log)
                else:
                    mic_out_dev = None

                display_ip = (
                    ", ".join(get_local_ips()) if self.bind_ip == "0.0.0.0" else self.bind_ip
                )
                quality_txt = "IMA ADPCM 4:1" if self.compress else "PCM 16-bit sin perdida"
                self.on_log(
                    f"Servidor iniciado ({self.mode}) en {display_ip}:{self.port} [{quality_txt}]"
                )

                if allow_playback:
                    if self.loopback_index is not None:
                        loopback_dev = p.get_device_info_by_index(self.loopback_index)
                    else:
                        loopback_dev = get_default_loopback(p)

                    in_channels = int(loopback_dev["maxInputChannels"])
                    self.out_channels = min(in_channels, 2)
                    self.sample_rate = int(loopback_dev["defaultSampleRate"])
                    frames_per_buffer = max(128, int(self.sample_rate * CHUNK_MS / 1000))
                    self.on_log(
                        f"PC -> Telefono: [{loopback_dev['index']}] {loopback_dev['name']} "
                        f"({self.sample_rate} Hz, {self.out_channels} ch)"
                    )

                    def audio_callback(in_data, frame_count, time_info, status):
                        if not in_data:
                            return (None, pyaudio.paContinue)

                        pcm = extract_stereo(in_data, in_channels)
                        self._pc_level = compute_peak_level_pcm16(pcm)

                        with self.clients_lock:
                            targets = [
                                addr
                                for addr, (_, _, _, wants_rx) in self.clients.items()
                                if wants_rx
                            ]

                        if targets and self.sock is not None:
                            if self.compress:
                                payload = encode_ima_adpcm(pcm, self.out_channels)
                                bits = 4
                            else:
                                payload = pcm
                                bits = 16

                            header = struct.pack(
                                HEADER_FMT,
                                MAGIC_PC_TO_PHONE,
                                self.seq,
                                self.sample_rate // 100,
                                self.out_channels,
                                bits,
                            )
                            packet = header + payload
                            self.seq = (self.seq + 1) & 0xFFFFFFFF

                            for addr in targets:
                                try:
                                    self.sock.sendto(packet, addr)
                                except OSError:
                                    pass
                        return (None, pyaudio.paContinue)

                    stream = p.open(
                        format=pyaudio.paInt16,
                        channels=in_channels,
                        rate=self.sample_rate,
                        frames_per_buffer=frames_per_buffer,
                        input=True,
                        input_device_index=loopback_dev["index"],
                        stream_callback=audio_callback,
                    )
                    stream.start_stream()

                if mic_out_dev is not None:
                    self.on_log(
                        f"Telefono -> PC: [{mic_out_dev['index']}] {mic_out_dev['name']}"
                    )

                recv_thread = threading.Thread(target=self._udp_receive_loop, daemon=True)
                discovery_thread = threading.Thread(target=self._discovery_loop, daemon=True)
                level_thread = threading.Thread(target=self._level_reporter_loop, daemon=True)
                recv_thread.start()
                discovery_thread.start()
                level_thread.start()

                while self.running.is_set():
                    if stream is not None and not stream.is_active():
                        break
                    time.sleep(0.2)
        except KeyboardInterrupt:
            self.on_log("Deteniendo servidor...")
        except Exception as exc:
            error_msg = str(exc)
            self.on_log(f"[!] Error del servidor: {error_msg}")
        finally:
            self.running.clear()
            self.auto_muter.set_muted(False)
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            if self.mic_player is not None:
                self.mic_player.close()
                self.mic_player = None
            if self.sock is not None:
                try:
                    self.sock.close()
                except OSError:
                    pass
                self.sock = None
            with self.clients_lock:
                self.clients.clear()
            if self.on_levels is not None:
                try:
                    self.on_levels(0.0, 0.0)
                except Exception:
                    pass
            self._emit_clients()
            if self.on_stopped is not None:
                try:
                    self.on_stopped(error_msg)
                except Exception:
                    pass


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Servidor bidireccional de audio entre Windows y Android por red local."
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--device", type=int, default=None)
    parser.add_argument("--mic-output", type=int, default=None)
    parser.add_argument("--name", type=str, default=socket.gethostname())
    parser.add_argument("--mode", choices=["duplex", "playback", "mic"], default="duplex")
    parser.add_argument("--compress", action="store_true")
    parser.add_argument("--list-devices", action="store_true")
    args = parser.parse_args()

    if args.list_devices:
        with pyaudio.PyAudio() as p:
            loopbacks, outputs = list_audio_devices(p)
            print("Dispositivos WASAPI Loopback (PC -> Telefono):")
            for dev in loopbacks:
                print(
                    f"  [{dev['index']}] {dev['name']} "
                    f"({int(dev['defaultSampleRate'])} Hz, {dev['maxInputChannels']} ch)"
                )
            print("\nDispositivos de salida WASAPI (Telefono -> PC):")
            for dev in outputs:
                print(
                    f"  [{dev['index']}] {dev['name']} "
                    f"({int(dev['defaultSampleRate'])} Hz, {dev['maxOutputChannels']} ch)"
                )
        sys.exit(0)

    server = BidirectionalAudioServer(
        port=args.port,
        loopback_index=args.device,
        mic_output_index=args.mic_output,
        name=args.name,
        mode=args.mode,
        compress=args.compress,
    )
    server.run()


if __name__ == "__main__":
    main()
