"""
LAN Audio Stream - Servidor bidireccional de audio para Windows (WASAPI <-> UDP).

Funciones:
1. PC -> Telefono: Captura el audio del sistema de Windows (WASAPI loopback) y lo
   envia por UDP (paquetes LANA) a los clientes suscritos a RX o DUPLEX.
2. Telefono -> PC: Recibe audio del microfono del telefono por UDP (paquetes LANM)
   y lo reproduce en un dispositivo de salida de Windows (idealmente un cable de
   audio virtual como VB-Cable para usarlo como microfono en otras apps).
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

MAGIC_PC_TO_PHONE = b"LANA"
MAGIC_PHONE_TO_PC = b"LANM"
HEADER_FMT = "!4sIHBB"  # magic(4), seq(4), rate/100(2), channels(1), bits(1)
HEADER_SIZE = struct.calcsize(HEADER_FMT)

DEFAULT_PORT = 55555
DISCOVERY_PORT = 55556
CLIENT_TIMEOUT_SEC = 8.0
CHUNK_MS = 5  # 5 ms por paquete en PC -> Telefono


def get_local_ips() -> List[str]:
    """Obtiene las direcciones IP locales de la PC para mostrarlas al usuario."""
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
    """Selecciona el dispositivo de salida donde se reproducira el microfono del telefono.

    Si no se especifica --mic-output, prioriza un cable virtual (como VB-Cable 'CABLE Input')
    para evitar acoples con los parlantes; si no existe, usa la salida predeterminada.
    """
    if requested_index is not None:
        return p.get_device_info_by_index(requested_index)

    _, outputs = list_audio_devices(p)
    for dev in outputs:
        name_lower = dev["name"].lower()
        if "cable input" in name_lower or "vb-audio" in name_lower or "virtual mic" in name_lower:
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


class MicOutputPlayer:
    """Reproduce en un dispositivo de salida de Windows el audio recibido desde el telefono."""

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
        self.stream: Optional[pyaudio.Stream] = None
        self.current_rate = 0
        self.queue: collections.deque[bytes] = collections.deque(maxlen=25)
        self.lock = threading.Lock()
        self.active = False

    def feed(self, pcm: bytes, sample_rate: int, channels: int) -> None:
        with self.lock:
            if self.stream is None or self.current_rate != sample_rate:
                self._open_stream(sample_rate)
            converted = convert_channels_pcm16(pcm, channels, self.out_channels)
            self.queue.append(converted)

    def _open_stream(self, sample_rate: int) -> None:
        self._close_stream_unlocked()
        self.current_rate = sample_rate
        frames_per_buffer = max(240, int(sample_rate * 0.010))

        def callback(in_data, frame_count, time_info, status):
            bytes_needed = frame_count * self.out_channels * 2
            buf = bytearray()
            while len(buf) < bytes_needed and self.queue:
                chunk = self.queue.popleft()
                if len(buf) + len(chunk) <= bytes_needed:
                    buf.extend(chunk)
                else:
                    take = bytes_needed - len(buf)
                    buf.extend(chunk[:take])
                    self.queue.appendleft(chunk[take:])
                    break
            if len(buf) < bytes_needed:
                buf.extend(b"\x00" * (bytes_needed - len(buf)))
            return (bytes(buf), pyaudio.paContinue)

        try:
            self.stream = self.pa.open(
                format=pyaudio.paInt16,
                channels=self.out_channels,
                rate=sample_rate,
                output=True,
                output_device_index=self.device["index"],
                frames_per_buffer=frames_per_buffer,
                stream_callback=callback,
            )
            self.stream.start_stream()
            self.active = True
            self.log(
                f"[MIC] Reproduciendo microfono del telefono en: "
                f"[{self.device['index']}] {self.device['name']} ({sample_rate} Hz, {self.out_channels} ch)"
            )
        except Exception as exc:
            self.log(f"[!] Error al abrir salida para microfono ({sample_rate} Hz): {exc}")
            self.stream = None
            self.active = False

    def _close_stream_unlocked(self) -> None:
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
            self.active = False
        self.queue.clear()

    def close(self) -> None:
        with self.lock:
            self._close_stream_unlocked()


class BidirectionalAudioServer:
    def __init__(
        self,
        port: int,
        loopback_index: Optional[int],
        mic_output_index: Optional[int],
        name: str,
        bind_ip: str = "0.0.0.0",
        on_log: Optional[Callable[[str], None]] = None,
        on_clients_changed: Optional[Callable[[List[dict]], None]] = None,
        on_stopped: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        self.port = port
        self.loopback_index = loopback_index
        self.mic_output_index = mic_output_index
        self.name = name
        self.bind_ip = bind_ip or "0.0.0.0"
        self.on_log = on_log or print
        self.on_clients_changed = on_clients_changed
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
        self._main_thread: Optional[threading.Thread] = None

    def _emit_clients(self) -> None:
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

    def _udp_receive_loop(self) -> None:
        """Recibe mensajes de control (HELLO/BYE) y paquetes de microfono (LANM)."""
        assert self.sock is not None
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
                _, _, rate_div_100, channels, bits = struct.unpack(HEADER_FMT, data[:HEADER_SIZE])
                if bits == 16 and self.mic_player is not None:
                    self.mic_player.feed(data[HEADER_SIZE:], rate_div_100 * 100, channels)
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
                mode = parts[2].upper() if len(parts) >= 3 else "DUPLEX"
                wants_rx = mode in ("RX", "DUPLEX")

                changed = False
                with self.clients_lock:
                    prev = self.clients.get(addr)
                    self.clients[addr] = (time.monotonic(), client_name, mode, wants_rx)
                    changed = prev is None or prev[2] != mode

                if changed:
                    self.on_log(
                        f"[+] Cliente conectado: {client_name} ({addr[0]}:{addr[1]}) [modo: {mode}]"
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
        """Inicia el servidor en un hilo secundario (usado por la interfaz grafica)."""
        self._main_thread = threading.Thread(target=self.run, daemon=True)
        self._main_thread.start()

    def stop(self) -> None:
        """Detiene el servidor de forma segura."""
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
                if self.loopback_index is not None:
                    loopback_dev = p.get_device_info_by_index(self.loopback_index)
                else:
                    loopback_dev = get_default_loopback(p)

                mic_out_dev = get_default_mic_output(p, self.mic_output_index)
                self.mic_player = MicOutputPlayer(p, mic_out_dev, log_fn=self.on_log)

                in_channels = int(loopback_dev["maxInputChannels"])
                self.out_channels = min(in_channels, 2)
                self.sample_rate = int(loopback_dev["defaultSampleRate"])
                frames_per_buffer = max(128, int(self.sample_rate * CHUNK_MS / 1000))

                display_ip = (
                    ", ".join(get_local_ips()) if self.bind_ip == "0.0.0.0" else self.bind_ip
                )
                self.on_log(
                    f"Servidor iniciado en {display_ip}:{self.port} ({self.name})"
                )
                self.on_log(
                    f"PC -> Telefono: [{loopback_dev['index']}] {loopback_dev['name']} "
                    f"({self.sample_rate} Hz, {self.out_channels} ch)"
                )
                self.on_log(
                    f"Telefono -> PC: [{mic_out_dev['index']}] {mic_out_dev['name']}"
                )

                recv_thread = threading.Thread(target=self._udp_receive_loop, daemon=True)
                discovery_thread = threading.Thread(target=self._discovery_loop, daemon=True)
                recv_thread.start()
                discovery_thread.start()

                def audio_callback(in_data, frame_count, time_info, status):
                    with self.clients_lock:
                        targets = [
                            addr for addr, (_, _, _, wants_rx) in self.clients.items() if wants_rx
                        ]

                    if targets and in_data and self.sock is not None:
                        pcm = extract_stereo(in_data, in_channels)
                        header = struct.pack(
                            HEADER_FMT,
                            MAGIC_PC_TO_PHONE,
                            self.seq,
                            self.sample_rate // 100,
                            self.out_channels,
                            16,
                        )
                        packet = header + pcm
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
                while self.running.is_set() and stream.is_active():
                    time.sleep(0.2)
        except KeyboardInterrupt:
            self.on_log("Deteniendo servidor...")
        except Exception as exc:
            error_msg = str(exc)
            self.on_log(f"[!] Error del servidor: {error_msg}")
        finally:
            self.running.clear()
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
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Puerto UDP para audio y control (por defecto: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--device",
        type=int,
        default=None,
        help="Indice del dispositivo WASAPI loopback a enviar al telefono (PC -> Telefono)",
    )
    parser.add_argument(
        "--mic-output",
        type=int,
        default=None,
        help="Indice del dispositivo de salida donde reproducir el microfono del telefono (Telefono -> PC)",
    )
    parser.add_argument(
        "--name",
        type=str,
        default=socket.gethostname(),
        help="Nombre visible del servidor en la red local",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="Muestra los dispositivos de captura loopback y de salida disponibles",
    )
    args = parser.parse_args()

    if args.list_devices:
        with pyaudio.PyAudio() as p:
            loopbacks, outputs = list_audio_devices(p)
            print("Dispositivos WASAPI Loopback (PC -> Telefono, usar con --device):")
            for dev in loopbacks:
                print(
                    f"  [{dev['index']}] {dev['name']} "
                    f"({int(dev['defaultSampleRate'])} Hz, {dev['maxInputChannels']} ch)"
                )
            print("\nDispositivos de salida WASAPI (Telefono -> PC, usar con --mic-output):")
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
    )
    server.run()


if __name__ == "__main__":
    main()
