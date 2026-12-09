"""
LAN Audio Stream v3.0 - Interfaz grafica moderna de dos columnas para Windows.

Novedades v3.0:
- Medidores de nivel de audio en vivo (VU Meter) para PC -> Telefono y Telefono -> PC
- Control de ganancia del microfono (0% a 300%) en tiempo real
- Cambio en caliente de dispositivos WASAPI y Modo sin detener manualmente
- Compresion opcional IMA ADPCM 4:1 (para Wi-Fi lento/saturado) en vivo
- Auto-Mute de parlantes fisicos de la PC al conectarse un telefono
- Boton rapido de Modo USB (anclaje USB de latencia minima)
"""

import json
import os
import socket
import sys
import threading
import time
import webbrowser
import winreg
from pathlib import Path
from typing import Dict, List, Optional

import customtkinter as ctk
import pystray
from PIL import Image, ImageDraw

from server import (
    DEFAULT_PORT,
    BidirectionalAudioServer,
    detect_usb_tethering_ip,
    get_local_ips,
    query_devices_snapshot,
)

APP_NAME = "LanAudioStream"
APP_VERSION = "3.0.0"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

# Paleta adaptable (Claro, Oscuro)
C_BG = ("#ECEFF3", "#11141B")
C_CARD = ("#FFFFFF", "#1B202B")
C_CARD_INNER = ("#F6F8FA", "#232937")
C_BORDER = ("#DCE2EA", "#2D3545")
C_TEXT = ("#1F2937", "#F3F4F6")
C_MUTED = ("#6B7280", "#9CA3AF")
C_ACCENT = ("#0284C7", "#0EA5E9")
C_ACCENT_HOVER = ("#0369A1", "#0284C7")
C_DANGER = ("#DC2626", "#EF4444")
C_DANGER_HOVER = ("#B91C1C", "#DC2626")
C_SUCCESS_BG = ("#DCFCE7", "#14532D")
C_SUCCESS_TXT = ("#166534", "#86EFAC")
C_IDLE_BG = ("#E5E7EB", "#374151")
C_IDLE_TXT = ("#374151", "#E5E7EB")
C_LISTEN_BG = ("#E0F2FE", "#0C4A6E")
C_LISTEN_TXT = ("#0369A1", "#7DD3FC")
C_VU_PC = ("#0284C7", "#38BDF8")
C_VU_MIC = ("#16A34A", "#4ADE80")


def get_resource_path(filename: str) -> Path:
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
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(2, 132, 199, 255))
    for x1, y1, x2, y2 in [(16, 24, 22, 40), (26, 16, 32, 48), (36, 20, 42, 44), (46, 26, 52, 38)]:
        d.rounded_rectangle((x1, y1, x2, y2), radius=3, fill=(255, 255, 255, 255))
    return img


class LanAudioApp(ctk.CTk):
    def __init__(self) -> None:
        self.config_data = load_config()
        saved_theme = self.config_data.get("theme", "light")
        ctk.set_appearance_mode(saved_theme)
        ctk.set_default_color_theme("blue")

        super().__init__()

        self.title(f"LAN Audio Stream v{APP_VERSION}")
        self.geometry("960x720")
        self.minsize(850, 640)
        self.configure(fg_color=C_BG)

        ico_path = get_resource_path("icon.ico")
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self.server: Optional[BidirectionalAudioServer] = None
        self.is_running = False
        self._pending_hot_restart = False
        self.tray_icon: Optional[pystray.Icon] = None
        self.exiting = False
        self.log_visible = False

        self.loopback_map: Dict[str, int] = {}
        self.output_map: Dict[str, int] = {}
        self.ip_map: Dict[str, str] = {}
        self.primary_ip = get_local_ips()[0]

        self._build_ui()
        self._refresh_devices()
        self._start_tray_icon()

        self.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self.after(300, self._start_server)

    def _make_card(self, parent) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=C_CARD,
            border_color=C_BORDER,
            border_width=1,
            corner_radius=12,
        )

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # --- Barra superior ---
        top_bar = ctk.CTkFrame(self, fg_color=C_ACCENT, height=54, corner_radius=0)
        top_bar.grid(row=0, column=0, sticky="ew")
        top_bar.grid_columnconfigure(0, weight=1)
        top_bar.grid_propagate(False)

        left_hdr = ctk.CTkFrame(top_bar, fg_color="transparent")
        left_hdr.grid(row=0, column=0, sticky="w", padx=22)

        ctk.CTkLabel(
            left_hdr,
            text="LAN Audio Stream",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color="#FFFFFF",
        ).pack(side="left")

        ctk.CTkLabel(
            left_hdr,
            text=f"  v{APP_VERSION}",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color="#E0F2FE",
        ).pack(side="left", pady=(3, 0))

        right_hdr = ctk.CTkFrame(top_bar, fg_color="transparent")
        right_hdr.grid(row=0, column=1, sticky="e", padx=20)

        self.status_badge = ctk.CTkLabel(
            right_hdr,
            text="● Detenido",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            fg_color=C_IDLE_BG,
            text_color=C_IDLE_TXT,
            corner_radius=12,
            padx=12,
            pady=4,
        )
        self.status_badge.pack(side="left", padx=(0, 12))

        current_theme = self.config_data.get("theme", "light")
        self.btn_theme = ctk.CTkButton(
            right_hdr,
            text="Modo oscuro" if current_theme == "light" else "Modo claro",
            width=102,
            height=28,
            corner_radius=8,
            fg_color="#FFFFFF" if current_theme == "light" else "#1E293B",
            text_color="#0369A1" if current_theme == "light" else "#E2E8F0",
            hover_color="#E0F2FE" if current_theme == "light" else "#334155",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._toggle_theme,
        )
        self.btn_theme.pack(side="left")

        # --- Cuerpo en 2 columnas ---
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=20, pady=16)
        body.grid_columnconfigure(0, weight=3)
        body.grid_columnconfigure(1, weight=1, minsize=270)
        body.grid_rowconfigure(0, weight=1)

        # ==================== COLUMNA IZQUIERDA ====================
        left_col = ctk.CTkScrollableFrame(body, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left_col.grid_columnconfigure(0, weight=1)

        # --- Card 1: Audio y VU Meters ---
        audio_card = self._make_card(left_col)
        audio_card.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        audio_card.grid_columnconfigure(0, weight=1)

        ac_hdr = ctk.CTkFrame(audio_card, fg_color="transparent")
        ac_hdr.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 4))
        ac_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            ac_hdr,
            text="Audio de la computadora",
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w")

        self.btn_refresh = ctk.CTkButton(
            ac_hdr,
            text="↻ Actualizar",
            width=96,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_ACCENT,
            hover_color=C_CARD_INNER,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._refresh_devices,
        )
        self.btn_refresh.grid(row=0, column=1, sticky="e")

        ctk.CTkLabel(
            audio_card,
            text="Puedes cambiar de dispositivo en caliente sin detener el servidor.",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_MUTED,
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 10))

        ctk.CTkFrame(audio_card, height=1, fg_color=C_BORDER).grid(
            row=2, column=0, sticky="ew", padx=18, pady=(0, 12)
        )

        # PC -> Telefono + VU Meter
        self.lbl_loopback_title = ctk.CTkLabel(
            audio_card,
            text="🔊  Enviar audio al teléfono (PC → Teléfono)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=C_TEXT,
        )
        self.lbl_loopback_title.grid(row=3, column=0, sticky="w", padx=18, pady=(0, 4))

        self.combo_loopback = ctk.CTkComboBox(
            audio_card,
            state="readonly",
            height=34,
            corner_radius=8,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            text_color=C_TEXT,
            values=[""],
            command=self._on_device_changed,
        )
        self.combo_loopback.grid(row=4, column=0, sticky="ew", padx=18, pady=(0, 6))

        self.vu_pc = ctk.CTkProgressBar(
            audio_card,
            height=6,
            corner_radius=3,
            fg_color=C_CARD_INNER,
            progress_color=C_VU_PC,
        )
        self.vu_pc.set(0)
        self.vu_pc.grid(row=5, column=0, sticky="ew", padx=18, pady=(0, 14))

        # Telefono -> PC + VU Meter + Ganancia
        self.lbl_mic_title = ctk.CTkLabel(
            audio_card,
            text="🎙  Recibir entrada de micrófono (Teléfono → PC)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=C_TEXT,
        )
        self.lbl_mic_title.grid(row=6, column=0, sticky="w", padx=18, pady=(0, 4))

        self.combo_mic_out = ctk.CTkComboBox(
            audio_card,
            state="readonly",
            height=34,
            corner_radius=8,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            text_color=C_TEXT,
            values=[""],
            command=self._on_device_changed,
        )
        self.combo_mic_out.grid(row=7, column=0, sticky="ew", padx=18, pady=(0, 6))

        self.vu_mic = ctk.CTkProgressBar(
            audio_card,
            height=6,
            corner_radius=3,
            fg_color=C_CARD_INNER,
            progress_color=C_VU_MIC,
        )
        self.vu_mic.set(0)
        self.vu_mic.grid(row=8, column=0, sticky="ew", padx=18, pady=(0, 8))

        gain_row = ctk.CTkFrame(audio_card, fg_color="transparent")
        gain_row.grid(row=9, column=0, sticky="ew", padx=18, pady=(0, 8))
        gain_row.grid_columnconfigure(1, weight=1)

        saved_gain = float(self.config_data.get("mic_gain", 1.0))
        self.lbl_mic_gain = ctk.CTkLabel(
            gain_row,
            text=f"Ganancia micrófono: {int(saved_gain * 100)}%",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
        )
        self.lbl_mic_gain.grid(row=0, column=0, sticky="w", padx=(0, 10))

        self.slider_mic_gain = ctk.CTkSlider(
            gain_row,
            from_=0.0,
            to=3.0,
            number_of_steps=30,
            progress_color=C_ACCENT,
            command=self._on_mic_gain_changed,
        )
        self.slider_mic_gain.set(saved_gain)
        self.slider_mic_gain.grid(row=0, column=1, sticky="ew")

        mic_hint_row = ctk.CTkFrame(audio_card, fg_color="transparent")
        mic_hint_row.grid(row=10, column=0, sticky="ew", padx=18, pady=(2, 14))
        mic_hint_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            mic_hint_row,
            text="Usa VB-Cable (CABLE Input) para detectar el teléfono como micrófono en Discord/Zoom.",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            mic_hint_row,
            text="INSTRUCCIONES ↗",
            width=128,
            height=28,
            corner_radius=6,
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_ACCENT,
            hover_color=C_CARD_INNER,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            command=self._show_vbcable_help,
        ).grid(row=0, column=1, sticky="e", padx=(10, 0))

        # --- Card 2: Conexion y Modo USB ---
        net_card = self._make_card(left_col)
        net_card.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        net_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            net_card,
            text="Conexión por Wi-Fi o USB",
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 2))

        ctk.CTkLabel(
            net_card,
            text="El teléfono encuentra esta PC por Wi-Fi automáticamente, o usa USB para latencia mínima.",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_MUTED,
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 10))

        ip_row = ctk.CTkFrame(net_card, fg_color="transparent")
        ip_row.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 10))
        ip_row.grid_columnconfigure(0, weight=1)

        self.combo_ip = ctk.CTkComboBox(
            ip_row,
            state="readonly",
            height=36,
            corner_radius=8,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            text_color=C_TEXT,
            values=[""],
            command=self._on_device_changed,
        )
        self.combo_ip.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.btn_copy_ip = ctk.CTkButton(
            ip_row,
            text="COPIAR IP",
            width=96,
            height=36,
            corner_radius=8,
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_ACCENT,
            hover_color=C_CARD_INNER,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._copy_ip,
        )
        self.btn_copy_ip.grid(row=0, column=1, sticky="e", padx=(0, 8))

        self.btn_usb = ctk.CTkButton(
            ip_row,
            text="MODO USB",
            width=96,
            height=36,
            corner_radius=8,
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_TEXT,
            hover_color=C_CARD_INNER,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._activate_usb_mode,
        )
        self.btn_usb.grid(row=0, column=2, sticky="e")

        btn_row = ctk.CTkFrame(net_card, fg_color="transparent")
        btn_row.grid(row=3, column=0, sticky="ew", padx=18, pady=(2, 16))
        btn_row.grid_columnconfigure(0, weight=1)

        self.btn_toggle = ctk.CTkButton(
            btn_row,
            text="INICIAR SERVIDOR",
            height=40,
            corner_radius=8,
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            command=self._toggle_server,
        )
        self.btn_toggle.grid(row=0, column=0, sticky="ew")

        # --- Seccion 3: Dispositivos conectados ---
        cli_hdr = ctk.CTkFrame(left_col, fg_color="transparent")
        cli_hdr.grid(row=2, column=0, sticky="ew", pady=(4, 6))
        cli_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            cli_hdr,
            text="Dispositivos conectados",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w")

        self.btn_toggle_log = ctk.CTkButton(
            cli_hdr,
            text="Ver registro",
            width=94,
            height=26,
            corner_radius=6,
            fg_color="transparent",
            text_color=C_MUTED,
            hover_color=C_CARD_INNER,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._toggle_log_panel,
        )
        self.btn_toggle_log.grid(row=0, column=1, sticky="e")

        self.clients_container = ctk.CTkFrame(left_col, fg_color="transparent")
        self.clients_container.grid(row=3, column=0, sticky="ew")
        self.clients_container.grid_columnconfigure(0, weight=1)
        self._render_clients([])

        self.log_card = self._make_card(left_col)
        self.log_card.grid_columnconfigure(0, weight=1)
        self.txt_log = ctk.CTkTextbox(
            self.log_card,
            height=130,
            fg_color=C_CARD_INNER,
            text_color=C_TEXT,
            font=ctk.CTkFont(family="Consolas", size=11),
            corner_radius=8,
        )
        self.txt_log.grid(row=0, column=0, sticky="ew", padx=12, pady=12)
        self.txt_log.configure(state="disabled")

        # ==================== COLUMNA DERECHA (SIDEBAR) ====================
        right_col = ctk.CTkScrollableFrame(body, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew")
        right_col.grid_columnconfigure(0, weight=1)

        # --- Card Modo ---
        mode_card = self._make_card(right_col)
        mode_card.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        mode_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            mode_card,
            text="Modo",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 10))

        self.var_mode = ctk.StringVar(value=self.config_data.get("mode", "duplex"))
        self._add_mode_option(mode_card, 1, "duplex", "Bidireccional", "Escuchar PC y usar micrófono")
        self._add_mode_option(mode_card, 2, "playback", "Reproducción", "Solo enviar PC → Teléfono")
        self._add_mode_option(mode_card, 3, "mic", "Micrófono", "Solo recibir Teléfono → PC")

        # --- Card Calidad y Audio ---
        qual_card = self._make_card(right_col)
        qual_card.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        qual_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            qual_card,
            text="Audio y red",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 10))

        self.var_compress = ctk.BooleanVar(value=self.config_data.get("compress", False))
        self.switch_compress = ctk.CTkSwitch(
            qual_card,
            text="Compresión 4:1 (Wi-Fi lento)",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_TEXT,
            progress_color=C_ACCENT,
            variable=self.var_compress,
            command=self._on_compress_toggled,
        )
        self.switch_compress.grid(row=1, column=0, sticky="w", padx=16, pady=(0, 8))

        self.var_automute = ctk.BooleanVar(value=self.config_data.get("auto_mute", False))
        self.switch_automute = ctk.CTkSwitch(
            qual_card,
            text="Silenciar PC al conectar",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_TEXT,
            progress_color=C_ACCENT,
            variable=self.var_automute,
            command=self._on_automute_toggled,
        )
        self.switch_automute.grid(row=2, column=0, sticky="w", padx=16, pady=(0, 14))

        # --- Card Ajustes ---
        cfg_card = self._make_card(right_col)
        cfg_card.grid(row=2, column=0, sticky="ew")
        cfg_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            cfg_card,
            text="Ajustes",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 8))

        ctk.CTkLabel(
            cfg_card,
            text="Nombre de esta PC",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
        ).grid(row=1, column=0, sticky="w", padx=16, pady=(2, 2))

        self.entry_name = ctk.CTkEntry(
            cfg_card,
            height=32,
            corner_radius=8,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            text_color=C_TEXT,
        )
        self.entry_name.insert(0, self.config_data.get("pc_name") or socket.gethostname())
        self.entry_name.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 8))

        ctk.CTkLabel(
            cfg_card,
            text="Puerto UDP",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
        ).grid(row=3, column=0, sticky="w", padx=16, pady=(2, 2))

        self.entry_port = ctk.CTkEntry(
            cfg_card,
            height=32,
            corner_radius=8,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            text_color=C_TEXT,
        )
        self.entry_port.insert(0, str(self.config_data.get("port", DEFAULT_PORT)))
        self.entry_port.grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 12))

        ctk.CTkFrame(cfg_card, height=1, fg_color=C_BORDER).grid(
            row=5, column=0, sticky="ew", padx=16, pady=(0, 10)
        )

        self.var_tray = ctk.BooleanVar(value=self.config_data.get("minimize_to_tray", True))
        self.switch_tray = ctk.CTkSwitch(
            cfg_card,
            text="Minimizar a bandeja",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_TEXT,
            progress_color=C_ACCENT,
            variable=self.var_tray,
            command=self._persist_current_config,
        )
        self.switch_tray.grid(row=6, column=0, sticky="w", padx=16, pady=(0, 8))

        self.var_autostart = ctk.BooleanVar(value=is_autostart_enabled())
        self.switch_autostart = ctk.CTkSwitch(
            cfg_card,
            text="Iniciar con Windows",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_TEXT,
            progress_color=C_ACCENT,
            variable=self.var_autostart,
            command=self._on_autostart_toggled,
        )
        self.switch_autostart.grid(row=7, column=0, sticky="w", padx=16, pady=(0, 16))

        self._apply_mode_visuals()

    def _add_mode_option(self, parent, row: int, value: str, title: str, subtitle: str) -> None:
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.grid(row=row, column=0, sticky="ew", padx=16, pady=(0, 12))
        box.grid_columnconfigure(1, weight=1)

        rb = ctk.CTkRadioButton(
            box,
            text="",
            value=value,
            variable=self.var_mode,
            width=22,
            radiobutton_width=18,
            radiobutton_height=18,
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
            command=self._on_mode_changed,
        )
        rb.grid(row=0, column=0, rowspan=2, sticky="nw", pady=(2, 0))

        lbl_t = ctk.CTkLabel(
            box,
            text=title,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=C_TEXT,
        )
        lbl_t.grid(row=0, column=1, sticky="w")

        lbl_s = ctk.CTkLabel(
            box,
            text=subtitle,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
            wraplength=180,
            justify="left",
        )
        lbl_s.grid(row=1, column=1, sticky="w")

        for widget in (lbl_t, lbl_s):
            widget.bind("<Button-1>", lambda _e, v=value: self._select_mode(v))

    def _select_mode(self, value: str) -> None:
        self.var_mode.set(value)
        self._on_mode_changed()

    def _on_mode_changed(self) -> None:
        self._apply_mode_visuals()
        self._persist_current_config()
        if self.is_running:
            self._hot_restart_server()

    def _on_device_changed(self, _value: str = "") -> None:
        self._persist_current_config()
        if self.is_running:
            self._hot_restart_server()

    def _on_compress_toggled(self) -> None:
        enabled = bool(self.var_compress.get())
        self._persist_current_config()
        if self.server is not None:
            self.server.set_compress(enabled)
        txt = "IMA ADPCM 4:1 (Wi-Fi lento)" if enabled else "PCM 16-bit sin perdida"
        self._append_log(f"Calidad cambiada en vivo a: {txt}")

    def _on_automute_toggled(self) -> None:
        enabled = bool(self.var_automute.get())
        self._persist_current_config()
        if self.server is not None:
            self.server.set_auto_mute(enabled)
        self._append_log(
            f"Auto-Mute de PC {'activado' if enabled else 'desactivado'}."
        )

    def _on_mic_gain_changed(self, value: float) -> None:
        self.lbl_mic_gain.configure(text=f"Ganancia micrófono: {int(value * 100)}%")
        if self.server is not None:
            self.server.set_mic_gain(float(value))
        self.config_data["mic_gain"] = round(float(value), 2)
        save_config(self.config_data)

    def _on_levels(self, pc_level: float, mic_level: float) -> None:
        if self.exiting:
            return
        self.vu_pc.set(max(0.0, min(1.0, pc_level)))
        self.vu_mic.set(max(0.0, min(1.0, mic_level)))

    def _apply_mode_visuals(self) -> None:
        mode = self.var_mode.get()
        show_lb = mode in ("duplex", "playback")
        show_mic = mode in ("duplex", "mic")
        self.lbl_loopback_title.configure(text_color=C_TEXT if show_lb else C_MUTED)
        self.lbl_mic_title.configure(text_color=C_TEXT if show_mic else C_MUTED)

    def _hot_restart_server(self) -> None:
        if not self.is_running:
            return
        self._pending_hot_restart = True
        self._append_log("Aplicando cambios en caliente…")
        self._stop_server()

    def _activate_usb_mode(self) -> None:
        self._refresh_devices()
        usb_ip = detect_usb_tethering_ip()
        if usb_ip:
            for lbl, val in self.ip_map.items():
                if val == usb_ip:
                    self.combo_ip.set(lbl)
                    break
            self.clipboard_clear()
            self.clipboard_append(usb_ip)
            self._append_log(f"[USB] Interfaz USB detectada ({usb_ip}) y copiada al portapapeles.")
            self.btn_usb.configure(text="USB OK ✓")
            self.after(2000, lambda: self.btn_usb.configure(text="MODO USB"))
            if self.is_running:
                self._hot_restart_server()
            else:
                self._start_server()
            return

        # Si no detecto anclaje USB activo, muestra guia rapida
        win = ctk.CTkToplevel(self)
        win.title("Activar Modo USB (Latencia mínima)")
        win.geometry("470x260")
        win.resizable(False, False)
        win.configure(fg_color=C_CARD)
        win.transient(self)
        win.grab_set()

        ctk.CTkLabel(
            win,
            text="Conectar por cable USB sin depender del Wi-Fi",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            text_color=C_TEXT,
        ).pack(anchor="w", padx=20, pady=(18, 10))

        msg = (
            "1. Conecta tu teléfono Android a la PC con cable USB.\n"
            "2. En el teléfono, abre Ajustes > Conexiones > Anclaje a red\n"
            "   (o toca el botón 'Anclaje USB' dentro de la app Android)\n"
            "   y activa 'Anclaje de red por USB'.\n"
            "3. Pulsa 'Reintentar' aquí para usar automáticamente la IP USB."
        )
        ctk.CTkLabel(
            win,
            text=msg,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_MUTED,
            justify="left",
        ).pack(anchor="w", padx=20, pady=(0, 18))

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(0, 14))

        ctk.CTkButton(
            row,
            text="↻ Reintentar detección USB",
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
            command=lambda: (win.destroy(), self._activate_usb_mode()),
        ).pack(side="left")

        ctk.CTkButton(
            row,
            text="Cerrar",
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_TEXT,
            hover_color=C_CARD_INNER,
            command=win.destroy,
        ).pack(side="right")

    def _toggle_theme(self) -> None:
        new_mode = "dark" if ctk.get_appearance_mode().lower() == "light" else "light"
        ctk.set_appearance_mode(new_mode)
        self.config_data["theme"] = new_mode
        self._persist_current_config()

        if new_mode == "light":
            self.btn_theme.configure(
                text="Modo oscuro",
                fg_color="#FFFFFF",
                text_color="#0369A1",
                hover_color="#E0F2FE",
            )
        else:
            self.btn_theme.configure(
                text="Modo claro",
                fg_color="#1E293B",
                text_color="#E2E8F0",
                hover_color="#334155",
            )

    def _toggle_log_panel(self) -> None:
        self.log_visible = not self.log_visible
        if self.log_visible:
            self.log_card.grid(row=4, column=0, sticky="ew", pady=(10, 6))
            self.btn_toggle_log.configure(text="Ocultar registro")
        else:
            self.log_card.grid_forget()
            self.btn_toggle_log.configure(text="Ver registro")

    def _show_vbcable_help(self) -> None:
        win = ctk.CTkToplevel(self)
        win.title("Configurar micrófono virtual (VB-Cable)")
        win.geometry("460x270")
        win.resizable(False, False)
        win.configure(fg_color=C_CARD)
        win.transient(self)
        win.grab_set()

        ctk.CTkLabel(
            win,
            text="Usar tu teléfono como micrófono en Discord, Zoom u OBS",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            text_color=C_TEXT,
            wraplength=420,
            justify="left",
        ).pack(anchor="w", padx=20, pady=(18, 10))

        steps = (
            "1. Instala VB-Cable (driver gratuito de audio virtual para Windows).\n"
            "2. Pulsa '↻ Actualizar' y selecciona 'CABLE Input' en el menú\n"
            "   'Recibir entrada de micrófono'.\n"
            "3. En Discord, Zoom, OBS o Windows, elige 'CABLE Output' como\n"
            "   tu dispositivo de entrada (micrófono)."
        )
        ctk.CTkLabel(
            win,
            text=steps,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_MUTED,
            justify="left",
        ).pack(anchor="w", padx=20, pady=(0, 18))

        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=(0, 16))

        ctk.CTkButton(
            btns,
            text="Abrir web de VB-Cable ↗",
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
            command=lambda: webbrowser.open("https://vb-audio.com/Cable/"),
        ).pack(side="left")

        ctk.CTkButton(
            btns,
            text="Cerrar",
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_TEXT,
            hover_color=C_CARD_INNER,
            command=win.destroy,
        ).pack(side="right")

    def _render_clients(self, clients: List[dict]) -> None:
        for child in self.clients_container.winfo_children():
            child.destroy()

        if not clients:
            empty = self._make_card(self.clients_container)
            empty.grid(row=0, column=0, sticky="ew")
            ctk.CTkLabel(
                empty,
                text="No hay ningún teléfono conectado todavía",
                font=ctk.CTkFont(family="Segoe UI", size=12),
                text_color=C_MUTED,
            ).pack(anchor="w", padx=16, pady=14)
            return

        for idx, c in enumerate(clients):
            card = self._make_card(self.clients_container)
            card.grid(row=idx, column=0, sticky="ew", pady=(0, 8))
            card.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                card,
                text=f"📱  {c['name']}",
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                text_color=C_TEXT,
            ).grid(row=0, column=0, sticky="w", padx=16, pady=(10, 0))

            ctk.CTkLabel(
                card,
                text=f"{c['ip']}:{c['port']}",
                font=ctk.CTkFont(family="Consolas", size=11),
                text_color=C_MUTED,
            ).grid(row=1, column=0, sticky="w", padx=16, pady=(0, 10))

            ctk.CTkLabel(
                card,
                text=c["mode"],
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                fg_color=C_SUCCESS_BG,
                text_color=C_SUCCESS_TXT,
                corner_radius=8,
                padx=10,
                pady=3,
            ).grid(row=0, column=1, rowspan=2, sticky="e", padx=16)

    def _start_tray_icon(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Mostrar ventana", self._tray_show_window, default=True),
            pystray.MenuItem("Iniciar / Detener servidor", self._tray_toggle_server),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salir", self._tray_quit),
        )
        self.tray_icon = pystray.Icon(APP_NAME, load_tray_image(), "LAN Audio Stream", menu)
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
        self._pending_hot_restart = False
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
            self._append_log(
                f"Inicio automatico con Windows {'activado' if enabled else 'desactivado'}."
            )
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
            "theme": self.config_data.get("theme", ctk.get_appearance_mode().lower()),
            "mode": self.var_mode.get(),
            "compress": bool(self.var_compress.get()),
            "auto_mute": bool(self.var_automute.get()),
            "mic_gain": round(float(self.slider_mic_gain.get()), 2),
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
        self.btn_copy_ip.configure(text="¡COPIADA!")
        self.after(1500, lambda: self.btn_copy_ip.configure(text="COPIAR IP"))

    def _append_log(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", f"[{ts}] {message}\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _refresh_devices(self) -> None:
        ips = get_local_ips()
        self.primary_ip = ips[0]
        usb_ip = detect_usb_tethering_ip()
        self.ip_map.clear()
        ip_labels = [f"{self.primary_ip}  (Todas las interfaces)"]
        self.ip_map[ip_labels[0]] = "0.0.0.0"
        for ip in ips:
            tag = "USB" if ip == usb_ip else "Solo esta interfaz"
            lbl = f"{ip}  ({tag})"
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

    def _toggle_server(self) -> None:
        if self.is_running:
            self._pending_hot_restart = False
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
        self.entry_name.configure(state="disabled")
        self.entry_port.configure(state="disabled")
        self.btn_toggle.configure(
            text="DETENER SERVIDOR",
            fg_color=C_DANGER,
            hover_color=C_DANGER_HOVER,
        )
        self.status_badge.configure(
            text="● Escuchando",
            fg_color=C_LISTEN_BG,
            text_color=C_LISTEN_TXT,
        )

        self.server = BidirectionalAudioServer(
            port=port,
            loopback_index=lb_idx,
            mic_output_index=out_idx,
            name=name,
            bind_ip=bind_ip,
            mode=self.var_mode.get(),
            compress=bool(self.var_compress.get()),
            mic_gain=float(self.slider_mic_gain.get()),
            auto_mute=bool(self.var_automute.get()),
            on_log=lambda msg: self.after(0, self._append_log, msg),
            on_clients_changed=lambda clients: self.after(0, self._on_clients_changed, clients),
            on_levels=lambda pc, mic: self.after(0, self._on_levels, pc, mic),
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
        self._render_clients(clients)
        if not clients:
            self.status_badge.configure(
                text="● Escuchando",
                fg_color=C_LISTEN_BG,
                text_color=C_LISTEN_TXT,
            )
        else:
            self.status_badge.configure(
                text=f"● Conectado ({len(clients)})",
                fg_color=C_SUCCESS_BG,
                text_color=C_SUCCESS_TXT,
            )

    def _on_server_stopped(self, error_msg: Optional[str]) -> None:
        self.is_running = False
        self.server = None
        if self.exiting:
            return
        self.vu_pc.set(0)
        self.vu_mic.set(0)
        self.entry_name.configure(state="normal")
        self.entry_port.configure(state="normal")
        self._render_clients([])

        if self._pending_hot_restart:
            self._pending_hot_restart = False
            self.after(200, self._start_server)
            return

        self.btn_toggle.configure(
            text="INICIAR SERVIDOR",
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
        )
        self.status_badge.configure(
            text="● Detenido",
            fg_color=C_IDLE_BG,
            text_color=C_IDLE_TXT,
        )
        if error_msg:
            self._append_log(f"[!] El servidor se detuvo por error: {error_msg}")
        else:
            self._append_log("Servidor detenido.")


if __name__ == "__main__":
    app = LanAudioApp()
    app.mainloop()
