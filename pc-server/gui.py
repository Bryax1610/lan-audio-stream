"""
LAN Audio Stream v2.0 - Interfaz grafica moderna para Windows.

Incluye:
- Modo oscuro con CustomTkinter
- Bandeja del sistema (System Tray) con menu rapido
- Guardado automatico de configuracion en %APPDATA%\LanAudioStream\config.json
- Inicio automatico con Windows (registro HKCU)
- Selector de interfaz de red (Host IP) y dispositivos WASAPI
"""

import json
import os
import socket
import sys
import threading
import time
import winreg
from pathlib import Path
from typing import Dict, List, Optional

import customtkinter as ctk
import pystray
from PIL import Image, ImageDraw

from server import (
    DEFAULT_PORT,
    BidirectionalAudioServer,
    get_local_ips,
    query_devices_snapshot,
)

APP_NAME = "LanAudioStream"
APP_VERSION = "2.0.0"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


def get_resource_path(filename: str) -> Path:
    """Obtiene la ruta de un recurso empaquetado con PyInstaller o local."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / filename


def get_config_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home())
    cfg_dir = Path(appdata) / APP_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "config.json"


def load_config() -> dict:
    path = get_config_path()
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_config(data: dict) -> None:
    try:
        get_config_path().write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


def get_autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    py_exe = Path(sys.executable)
    pyw = py_exe.with_name("pythonw.exe")
    runner = str(pyw if pyw.exists() else py_exe)
    script = str(Path(__file__).resolve())
    return f'"{runner}" "{script}"'


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart_enabled(enabled: bool) -> bool:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, get_autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def load_tray_image() -> Image.Image:
    png_path = get_resource_path("icon.png")
    if png_path.exists():
        try:
            return Image.open(png_path)
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(21, 101, 192, 255))
    for x1, y1, x2, y2 in [(16, 24, 22, 40), (26, 16, 32, 48), (36, 20, 42, 44), (46, 26, 52, 38)]:
        d.rounded_rectangle((x1, y1, x2, y2), radius=3, fill=(255, 255, 255, 255))
    return img


class LanAudioApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()

        self.title(f"LAN Audio Stream v{APP_VERSION}")
        self.geometry("660x760")
        self.minsize(600, 660)

        ico_path = get_resource_path("icon.ico")
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self.config_data = load_config()
        self.server: Optional[BidirectionalAudioServer] = None
        self.is_running = False
        self.tray_icon: Optional[pystray.Icon] = None
        self.exiting = False

        self.loopback_map: Dict[str, int] = {}
        self.output_map: Dict[str, int] = {}
        self.ip_map: Dict[str, str] = {}
        self.primary_ip = get_local_ips()[0]

        self._build_ui()
        self._refresh_devices()
        self._start_tray_icon()

        self.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self.after(300, self._start_server)

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(5, weight=1)

        # --- Encabezado ---
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 6))
        header.grid_columnconfigure(0, weight=1)

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            title_box,
            text=f"LAN Audio Stream v{APP_VERSION}",
            font=ctk.CTkFont(size=23, weight="bold"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_box,
            text="Audio bidireccional PC ↔ Android por red local",
            font=ctk.CTkFont(size=12),
            text_color="#9CA3AF",
        ).pack(anchor="w")

        self.status_badge = ctk.CTkLabel(
            header,
            text="● Detenido",
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color="#374151",
            text_color="#E5E7EB",
            corner_radius=14,
            padx=14,
            pady=6,
        )
        self.status_badge.grid(row=0, column=1, sticky="e")

        # --- Tarjeta de Red ---
        net_card = ctk.CTkFrame(self, corner_radius=14)
        net_card.grid(row=1, column=0, sticky="ew", padx=20, pady=6)
        net_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            net_card,
            text="Red local",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(10, 6))

        ctk.CTkLabel(net_card, text="Interfaz (IP):", text_color="#9CA3AF").grid(
            row=1, column=0, sticky="w", padx=(16, 8), pady=4
        )
        self.combo_ip = ctk.CTkComboBox(net_card, state="readonly", height=32, values=[""])
        self.combo_ip.grid(row=1, column=1, sticky="ew", padx=4, pady=4)

        self.btn_copy_ip = ctk.CTkButton(
            net_card,
            text="Copiar IP",
            width=96,
            height=30,
            fg_color="#374151",
            hover_color="#4B5563",
            command=self._copy_ip,
        )
        self.btn_copy_ip.grid(row=1, column=2, sticky="e", padx=16, pady=4)

        fields_row = ctk.CTkFrame(net_card, fg_color="transparent")
        fields_row.grid(row=2, column=0, columnspan=3, sticky="ew", padx=16, pady=(6, 12))
        fields_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(fields_row, text="Nombre PC:", text_color="#9CA3AF").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.entry_name = ctk.CTkEntry(fields_row, height=32)
        self.entry_name.insert(0, self.config_data.get("pc_name") or socket.gethostname())
        self.entry_name.grid(row=0, column=1, sticky="ew", padx=(0, 14))

        ctk.CTkLabel(fields_row, text="Puerto UDP:", text_color="#9CA3AF").grid(
            row=0, column=2, sticky="w", padx=(0, 8)
        )
        self.entry_port = ctk.CTkEntry(fields_row, width=90, height=32)
        self.entry_port.insert(0, str(self.config_data.get("port", DEFAULT_PORT)))
        self.entry_port.grid(row=0, column=3, sticky="e")

        # --- Tarjeta de Dispositivos de Audio ---
        dev_card = ctk.CTkFrame(self, corner_radius=14)
        dev_card.grid(row=2, column=0, sticky="ew", padx=20, pady=6)
        dev_card.grid_columnconfigure(0, weight=1)

        dev_hdr = ctk.CTkFrame(dev_card, fg_color="transparent")
        dev_hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 4))
        dev_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            dev_hdr,
            text="Dispositivos de audio (WASAPI)",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        self.btn_refresh = ctk.CTkButton(
            dev_hdr,
            text="↻ Actualizar",
            width=100,
            height=28,
            fg_color="#374151",
            hover_color="#4B5563",
            command=self._refresh_devices,
        )
        self.btn_refresh.grid(row=0, column=1, sticky="e")

        ctk.CTkLabel(
            dev_card,
            text="PC → Teléfono (audio del sistema a enviar):",
            text_color="#9CA3AF",
            font=ctk.CTkFont(size=12),
        ).grid(row=1, column=0, sticky="w", padx=16, pady=(4, 2))

        self.combo_loopback = ctk.CTkComboBox(dev_card, state="readonly", height=32, values=[""])
        self.combo_loopback.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 8))

        ctk.CTkLabel(
            dev_card,
            text="Teléfono → PC (salida para el micrófono del teléfono, ej. VB-Cable):",
            text_color="#9CA3AF",
            font=ctk.CTkFont(size=12),
        ).grid(row=3, column=0, sticky="w", padx=16, pady=(2, 2))

        self.combo_mic_out = ctk.CTkComboBox(dev_card, state="readonly", height=32, values=[""])
        self.combo_mic_out.grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 12))

        # --- Tarjeta de Opciones del Sistema ---
        opts_card = ctk.CTkFrame(self, corner_radius=14)
        opts_card.grid(row=3, column=0, sticky="ew", padx=20, pady=6)
        opts_card.grid_columnconfigure((0, 1), weight=1)

        self.var_tray = ctk.BooleanVar(value=self.config_data.get("minimize_to_tray", True))
        self.switch_tray = ctk.CTkSwitch(
            opts_card,
            text="Minimizar a la bandeja al cerrar",
            variable=self.var_tray,
            command=self._persist_current_config,
        )
        self.switch_tray.grid(row=0, column=0, sticky="w", padx=16, pady=10)

        self.var_autostart = ctk.BooleanVar(value=is_autostart_enabled())
        self.switch_autostart = ctk.CTkSwitch(
            opts_card,
            text="Iniciar con Windows",
            variable=self.var_autostart,
            command=self._on_autostart_toggled,
        )
        self.switch_autostart.grid(row=0, column=1, sticky="e", padx=16, pady=10)

        # --- Boton principal ---
        ctrl_frame = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_frame.grid(row=4, column=0, sticky="ew", padx=20, pady=6)
        ctrl_frame.grid_columnconfigure(0, weight=1)

        self.btn_toggle = ctk.CTkButton(
            ctrl_frame,
            text="Iniciar servidor",
            height=42,
            font=ctk.CTkFont(size=15, weight="bold"),
            corner_radius=12,
            command=self._toggle_server,
        )
        self.btn_toggle.grid(row=0, column=0, sticky="ew")

        # --- Clientes conectados + Registro ---
        log_card = ctk.CTkFrame(self, corner_radius=14)
        log_card.grid(row=5, column=0, sticky="nsew", padx=20, pady=(6, 16))
        log_card.grid_columnconfigure(0, weight=1)
        log_card.grid_rowconfigure(2, weight=1)

        self.lbl_clients = ctk.CTkLabel(
            log_card,
            text="Teléfonos conectados: ninguno",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#9CA3AF",
        )
        self.lbl_clients.grid(row=0, column=0, sticky="w", padx=16, pady=(10, 2))

        ctk.CTkLabel(
            log_card,
            text="Registro de actividad",
            font=ctk.CTkFont(size=12),
            text_color="#6B7280",
        ).grid(row=1, column=0, sticky="w", padx=16, pady=(0, 4))

        self.txt_log = ctk.CTkTextbox(
            log_card,
            font=ctk.CTkFont(family="Consolas", size=12),
            corner_radius=10,
            activate_scrollbars=True,
        )
        self.txt_log.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 12))
        self.txt_log.configure(state="disabled")

    def _start_tray_icon(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Mostrar ventana", self._tray_show_window, default=True),
            pystray.MenuItem("Iniciar / Detener servidor", self._tray_toggle_server),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salir", self._tray_quit),
        )
        self.tray_icon = pystray.Icon(
            APP_NAME,
            load_tray_image(),
            "LAN Audio Stream",
            menu,
        )
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def _tray_show_window(self, icon=None, item=None) -> None:
        self.after(0, self._restore_window)

    def _restore_window(self) -> None:
        self.deiconify()
        self.lift()
        self.focus_force()

    def _tray_toggle_server(self, icon=None, item=None) -> None:
        self.after(0, self._toggle_server)

    def _tray_quit(self, icon=None, item=None) -> None:
        self.after(0, self._quit_completely)

    def _on_window_close(self) -> None:
        if self.var_tray.get() and self.tray_icon is not None:
            self.withdraw()
            self._append_log("Ventana minimizada a la bandeja del sistema.")
        else:
            self._quit_completely()

    def _quit_completely(self) -> None:
        if self.exiting:
            return
        self.exiting = True
        self._persist_current_config()
        self._stop_server()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
            self.tray_icon = None
        self.destroy()

    def _on_autostart_toggled(self) -> None:
        enabled = bool(self.var_autostart.get())
        ok = set_autostart_enabled(enabled)
        if ok:
            state_txt = "activado" if enabled else "desactivado"
            self._append_log(f"Inicio automatico con Windows {state_txt}.")
        else:
            self.var_autostart.set(not enabled)
            self._append_log("[!] No se pudo actualizar el inicio automatico en Windows.")
        self._persist_current_config()

    def _persist_current_config(self) -> None:
        bind_ip = self.ip_map.get(self.combo_ip.get(), "0.0.0.0")
        try:
            port = int(self.entry_port.get().strip())
        except ValueError:
            port = DEFAULT_PORT

        data = {
            "pc_name": self.entry_name.get().strip() or socket.gethostname(),
            "port": port,
            "bind_ip": bind_ip,
            "loopback_label": self.combo_loopback.get(),
            "mic_output_label": self.combo_mic_out.get(),
            "minimize_to_tray": bool(self.var_tray.get()),
            "autostart_windows": bool(self.var_autostart.get()),
        }
        self.config_data = data
        save_config(data)

    def _selected_display_ip(self) -> str:
        chosen = self.ip_map.get(self.combo_ip.get(), "0.0.0.0")
        return self.primary_ip if chosen == "0.0.0.0" else chosen

    def _copy_ip(self) -> None:
        ip_to_copy = self._selected_display_ip()
        self.clipboard_clear()
        self.clipboard_append(ip_to_copy)
        self.btn_copy_ip.configure(text="¡Copiada!")
        self.after(1500, lambda: self.btn_copy_ip.configure(text="Copiar IP"))

    def _append_log(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {message}\n"
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", line)
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _refresh_devices(self) -> None:
        ips = get_local_ips()
        self.primary_ip = ips[0]
        self.ip_map.clear()
        ip_labels = [f"Todas las redes (IP principal: {self.primary_ip})"]
        self.ip_map[ip_labels[0]] = "0.0.0.0"
        for ip in ips:
            lbl = f"Solo {ip}"
            ip_labels.append(lbl)
            self.ip_map[lbl] = ip

        saved_ip = self.config_data.get("bind_ip", "0.0.0.0")
        selected_ip_lbl = ip_labels[0]
        for lbl, val in self.ip_map.items():
            if val == saved_ip:
                selected_ip_lbl = lbl
                break
        self.combo_ip.configure(values=ip_labels)
        self.combo_ip.set(selected_ip_lbl)

        try:
            loopbacks, outputs, default_lb, default_out = query_devices_snapshot()
        except Exception as exc:
            self._append_log(f"[!] Error al leer dispositivos de audio: {exc}")
            return

        saved_lb_label = self.config_data.get("loopback_label", "")
        saved_out_label = self.config_data.get("mic_output_label", "")

        self.loopback_map.clear()
        lb_labels: List[str] = []
        selected_lb: Optional[str] = None
        for dev in loopbacks:
            label = f"[{dev['index']}] {dev['name']} ({int(dev['defaultSampleRate'])} Hz)"
            self.loopback_map[label] = int(dev["index"])
            lb_labels.append(label)
            if saved_lb_label and dev["name"] in saved_lb_label:
                selected_lb = label
            elif selected_lb is None and default_lb is not None and int(dev["index"]) == default_lb:
                selected_lb = label

        self.output_map.clear()
        out_labels: List[str] = []
        selected_out: Optional[str] = None
        for dev in outputs:
            label = f"[{dev['index']}] {dev['name']} ({int(dev['defaultSampleRate'])} Hz)"
            self.output_map[label] = int(dev["index"])
            out_labels.append(label)
            if saved_out_label and dev["name"] in saved_out_label:
                selected_out = label
            elif selected_out is None and default_out is not None and int(dev["index"]) == default_out:
                selected_out = label

        self.combo_loopback.configure(values=lb_labels or ["Sin dispositivos loopback"])
        if selected_lb:
            self.combo_loopback.set(selected_lb)
        elif lb_labels:
            self.combo_loopback.set(lb_labels[0])

        self.combo_mic_out.configure(values=out_labels or ["Sin dispositivos de salida"])
        if selected_out:
            self.combo_mic_out.set(selected_out)
        elif out_labels:
            self.combo_mic_out.set(out_labels[0])

        self._append_log(
            f"Dispositivos actualizados: {len(lb_labels)} loopback, {len(out_labels)} salidas."
        )

    def _set_inputs_enabled(self, enabled: bool) -> None:
        state_entry = "normal" if enabled else "disabled"
        state_combo = "readonly" if enabled else "disabled"
        self.combo_ip.configure(state=state_combo)
        self.entry_name.configure(state=state_entry)
        self.entry_port.configure(state=state_entry)
        self.combo_loopback.configure(state=state_combo)
        self.combo_mic_out.configure(state=state_combo)
        self.btn_refresh.configure(state=state_entry)

    def _toggle_server(self) -> None:
        if self.is_running:
            self._stop_server()
        else:
            self._start_server()

    def _start_server(self) -> None:
        if self.is_running:
            return

        name = self.entry_name.get().strip() or socket.gethostname()
        try:
            port = int(self.entry_port.get().strip())
            if not (1024 <= port <= 65535):
                raise ValueError()
        except ValueError:
            self._append_log("[!] Puerto invalido. Usa un numero entre 1024 y 65535.")
            return

        bind_ip = self.ip_map.get(self.combo_ip.get(), "0.0.0.0")
        lb_idx = self.loopback_map.get(self.combo_loopback.get())
        out_idx = self.output_map.get(self.combo_mic_out.get())

        self._persist_current_config()

        self.is_running = True
        self._set_inputs_enabled(False)
        self.btn_toggle.configure(
            text="Detener servidor",
            fg_color="#DC2626",
            hover_color="#B91C1C",
        )
        self.status_badge.configure(
            text="● Escuchando",
            fg_color="#1D4ED8",
            text_color="#FFFFFF",
        )

        self.server = BidirectionalAudioServer(
            port=port,
            loopback_index=lb_idx,
            mic_output_index=out_idx,
            name=name,
            bind_ip=bind_ip,
            on_log=lambda msg: self.after(0, self._append_log, msg),
            on_clients_changed=lambda clients: self.after(0, self._on_clients_changed, clients),
            on_stopped=lambda err: self.after(0, self._on_server_stopped, err),
        )
        self.server.start_background()

    def _stop_server(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def _on_clients_changed(self, clients: List[dict]) -> None:
        if not self.is_running:
            return
        if not clients:
            self.lbl_clients.configure(
                text="Teléfonos conectados: ninguno",
                text_color="#9CA3AF",
            )
            self.status_badge.configure(
                text="● Escuchando",
                fg_color="#1D4ED8",
                text_color="#FFFFFF",
            )
        else:
            summary = "  |  ".join(f"{c['name']} ({c['ip']} · {c['mode']})" for c in clients)
            self.lbl_clients.configure(
                text=f"Conectados ({len(clients)}): {summary}",
                text_color="#4ADE80",
            )
            self.status_badge.configure(
                text=f"● Conectado ({len(clients)})",
                fg_color="#15803D",
                text_color="#FFFFFF",
            )

    def _on_server_stopped(self, error_msg: Optional[str]) -> None:
        self.is_running = False
        self.server = None
        if self.exiting:
            return
        self._set_inputs_enabled(True)
        self.btn_toggle.configure(
            text="Iniciar servidor",
            fg_color="#2563EB",
            hover_color="#1D4ED8",
        )
        self.status_badge.configure(
            text="● Detenido",
            fg_color="#374151",
            text_color="#E5E7EB",
        )
        self.lbl_clients.configure(
            text="Teléfonos conectados: ninguno",
            text_color="#9CA3AF",
        )
        if error_msg:
            self._append_log(f"[!] El servidor se detuvo por error: {error_msg}")
        else:
            self._append_log("Servidor detenido.")


if __name__ == "__main__":
    app = LanAudioApp()
    app.mainloop()
