"""
LAN Audio Stream v3.1 - Interfaz intuitiva con estetica gotica inspirada en Blasphemous.

Mejoras clave de diseno y usabilidad:
- Paleta inspirada en Blasphemous: obsidiana, bronce/oro envejecido, carmesi y marfil.
- Flujo guiado en 3 pasos claros:
  1) Tarjetas grandes para elegir el modo (Solo Microfono, Solo Altavoz, Bidireccional).
  2) Panel de audio contextual: muestra solo los controles del modo activo e indica
     automaticamente si VB-Cable esta seleccionado o si habra eco.
  3) Conexion clara en un vistazo (IP grande, Modo USB y telefonos conectados).
- Ajustes tecnicos y registro plegables para no saturar la pantalla principal.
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
APP_VERSION = "3.1.0"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

# Paleta gotica barroca inspirada en Blasphemous (Obsidiana, Oro envejecido, Carmesi, Marfil)
C_BG = "#0B090A"
C_HEADER = "#120D0F"
C_CARD = "#161114"
C_CARD_SELECTED = "#221619"
C_CARD_INNER = "#0F0C0E"
C_BORDER = "#4A3923"
C_BORDER_GOLD = "#C8A252"
C_GOLD = "#C8A252"
C_GOLD_BRIGHT = "#E4C47A"
C_GOLD_DARK = "#8A6B32"
C_CRIMSON = "#9E1B24"
C_CRIMSON_HOVER = "#B8232E"
C_CRIMSON_BG = "#2A1014"
C_TEXT = "#EAE0D0"
C_MUTED = "#9A8C7B"
C_DARK_TEXT = "#120D0E"
C_OK_TXT = "#D8B96E"
C_WARN_TXT = "#E07A5F"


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
    d.rounded_rectangle((4, 4, 60, 60), radius=12, fill=(18, 13, 15, 255), outline=(200, 162, 82, 255), width=3)
    for x1, y1, x2, y2 in [(16, 24, 22, 40), (26, 16, 32, 48), (36, 20, 42, 44), (46, 26, 52, 38)]:
        d.rounded_rectangle((x1, y1, x2, y2), radius=2, fill=(228, 196, 122, 255))
    return img


class LanAudioApp(ctk.CTk):
    def __init__(self) -> None:
        self.config_data = load_config()
        ctk.set_appearance_mode("dark")

        super().__init__()

        self.title(f"LAN Audio Stream v{APP_VERSION}")
        self.geometry("860x720")
        self.minsize(760, 620)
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
        self.advanced_visible = False

        self.loopback_map: Dict[str, int] = {}
        self.output_map: Dict[str, int] = {}
        self.ip_map: Dict[str, str] = {}
        self.primary_ip = get_local_ips()[0]
        self.mode_cards: Dict[str, ctk.CTkFrame] = {}
        self.mode_titles: Dict[str, ctk.CTkLabel] = {}

        self.current_mode = self.config_data.get("mode", "mic")
        if self.current_mode not in ("mic", "playback", "duplex"):
            self.current_mode = "mic"

        self._build_ui()
        self._refresh_devices()
        self._update_mode_ui()
        self._start_tray_icon()

        self.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self.after(300, self._start_server)

    def _make_card(self, parent, border_color: str = C_BORDER, fg_color: str = C_CARD) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=fg_color,
            border_color=border_color,
            border_width=1,
            corner_radius=10,
        )

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # ==================== CABECERA ORNAMENTAL ====================
        top_bar = ctk.CTkFrame(self, fg_color=C_HEADER, height=64, corner_radius=0)
        top_bar.grid(row=0, column=0, sticky="ew")
        top_bar.grid_columnconfigure(0, weight=1)
        top_bar.grid_propagate(False)

        left_hdr = ctk.CTkFrame(top_bar, fg_color="transparent")
        left_hdr.grid(row=0, column=0, sticky="w", padx=24, pady=10)

        ctk.CTkLabel(
            left_hdr,
            text="❖  LAN AUDIO STREAM",
            font=ctk.CTkFont(family="Georgia", size=19, weight="bold"),
            text_color=C_GOLD_BRIGHT,
        ).pack(anchor="w")

        ctk.CTkLabel(
            left_hdr,
            text=f"Vínculo acústico entre PC y Android  ·  v{APP_VERSION}",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
        ).pack(anchor="w")

        right_hdr = ctk.CTkFrame(top_bar, fg_color="transparent")
        right_hdr.grid(row=0, column=1, sticky="e", padx=24)

        self.status_badge = ctk.CTkLabel(
            right_hdr,
            text="◇  DETENIDO",
            font=ctk.CTkFont(family="Georgia", size=11, weight="bold"),
            fg_color=C_CARD_INNER,
            text_color=C_MUTED,
            corner_radius=8,
            padx=12,
            pady=5,
        )
        self.status_badge.pack(side="left", padx=(0, 10))

        self.btn_toggle = ctk.CTkButton(
            right_hdr,
            text="INICIAR",
            width=110,
            height=34,
            corner_radius=8,
            fg_color=C_GOLD,
            hover_color=C_GOLD_BRIGHT,
            text_color=C_DARK_TEXT,
            font=ctk.CTkFont(family="Georgia", size=12, weight="bold"),
            command=self._toggle_server,
        )
        self.btn_toggle.pack(side="left")

        # Regla dorada inferior de la cabecera
        ctk.CTkFrame(self, fg_color=C_GOLD_DARK, height=2, corner_radius=0).grid(
            row=1, column=0, sticky="ew"
        )

        # ==================== CUERPO PRINCIPAL GUIADO ====================
        scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color=C_BORDER,
            scrollbar_button_hover_color=C_GOLD_DARK,
        )
        scroll.grid(row=2, column=0, sticky="nsew", padx=22, pady=16)
        scroll.grid_columnconfigure(0, weight=1)

        # --- PASO 1: ¿QUE QUIERES HACER? ---
        ctk.CTkLabel(
            scroll,
            text="✦  1. ¿QUÉ FUNCIÓN NECESITAS?",
            font=ctk.CTkFont(family="Georgia", size=13, weight="bold"),
            text_color=C_GOLD,
        ).grid(row=0, column=0, sticky="w", pady=(0, 8))

        modes_row = ctk.CTkFrame(scroll, fg_color="transparent")
        modes_row.grid(row=1, column=0, sticky="ew", pady=(0, 18))
        modes_row.grid_columnconfigure((0, 1, 2), weight=1, uniform="mode")

        self._create_mode_card(
            modes_row,
            col=0,
            mode_key="mic",
            icon="🎙",
            title="Solo Micrófono",
            desc="Usa tu teléfono como micro en Discord o juegos sin perder calidad Bluetooth.",
            padx=(0, 8),
        )
        self._create_mode_card(
            modes_row,
            col=1,
            mode_key="playback",
            icon="🔊",
            title="Solo Escuchar PC",
            desc="Envía todo el sonido de tu computadora hacia los altavoces o audífonos del celular.",
            padx=(4, 4),
        )
        self._create_mode_card(
            modes_row,
            col=2,
            mode_key="duplex",
            icon="⇄",
            title="Ambos a la vez",
            desc="Escucha la PC en el teléfono y habla por el micrófono del celular simultáneamente.",
            padx=(8, 0),
        )

        # --- PASO 2: AUDIO ACTIVO (CONTEXTUAL) ---
        step2_hdr = ctk.CTkFrame(scroll, fg_color="transparent")
        step2_hdr.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        step2_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            step2_hdr,
            text="✦  2. CONFIGURACIÓN DE SONIDO",
            font=ctk.CTkFont(family="Georgia", size=13, weight="bold"),
            text_color=C_GOLD,
        ).grid(row=0, column=0, sticky="w")

        self.btn_refresh = ctk.CTkButton(
            step2_hdr,
            text="↻ Detectar dispositivos",
            width=155,
            height=28,
            corner_radius=6,
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_GOLD_BRIGHT,
            hover_color=C_CARD,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._refresh_devices,
        )
        self.btn_refresh.grid(row=0, column=1, sticky="e")

        self.audio_card = self._make_card(scroll)
        self.audio_card.grid(row=3, column=0, sticky="ew", pady=(0, 18))
        self.audio_card.grid_columnconfigure(0, weight=1)

        # Bloque Microfono (Telefono -> PC)
        self.mic_section = ctk.CTkFrame(self.audio_card, fg_color="transparent")
        self.mic_section.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self.mic_section,
            text="🎙  Destino de tu voz en Windows (Teléfono → PC)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        self.combo_mic_out = ctk.CTkComboBox(
            self.mic_section,
            state="readonly",
            height=36,
            corner_radius=8,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            button_color=C_BORDER,
            button_hover_color=C_GOLD_DARK,
            dropdown_fg_color=C_CARD,
            dropdown_hover_color=C_CARD_SELECTED,
            dropdown_text_color=C_TEXT,
            text_color=C_TEXT,
            values=[""],
            command=self._on_mic_device_changed,
        )
        self.combo_mic_out.grid(row=1, column=0, sticky="ew", pady=(0, 6))

        # Estado inteligente de VB-Cable
        vb_row = ctk.CTkFrame(self.mic_section, fg_color="transparent")
        vb_row.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        vb_row.grid_columnconfigure(0, weight=1)

        self.lbl_vbcable_status = ctk.CTkLabel(
            vb_row,
            text="",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_OK_TXT,
            justify="left",
            wraplength=580,
        )
        self.lbl_vbcable_status.grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            vb_row,
            text="Guía Discord / VB-Cable",
            width=152,
            height=26,
            corner_radius=6,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            border_width=1,
            text_color=C_GOLD_BRIGHT,
            hover_color=C_CARD_SELECTED,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            command=self._show_vbcable_help,
        ).grid(row=0, column=1, sticky="e", padx=(10, 0))

        self.vu_mic = ctk.CTkProgressBar(
            self.mic_section,
            height=7,
            corner_radius=4,
            fg_color=C_CARD_INNER,
            progress_color=C_CRIMSON_HOVER,
        )
        self.vu_mic.set(0)
        self.vu_mic.grid(row=3, column=0, sticky="ew", pady=(0, 8))

        gain_row = ctk.CTkFrame(self.mic_section, fg_color="transparent")
        gain_row.grid(row=4, column=0, sticky="ew")
        gain_row.grid_columnconfigure(1, weight=1)

        saved_gain = float(self.config_data.get("mic_gain", 1.0))
        self.lbl_mic_gain = ctk.CTkLabel(
            gain_row,
            text=f"Potencia del micrófono: {int(saved_gain * 100)}%",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_MUTED,
        )
        self.lbl_mic_gain.grid(row=0, column=0, sticky="w", padx=(0, 12))

        self.slider_mic_gain = ctk.CTkSlider(
            gain_row,
            from_=0.0,
            to=3.0,
            number_of_steps=30,
            button_color=C_GOLD,
            button_hover_color=C_GOLD_BRIGHT,
            progress_color=C_GOLD_DARK,
            fg_color=C_CARD_INNER,
            command=self._on_mic_gain_changed,
        )
        self.slider_mic_gain.set(saved_gain)
        self.slider_mic_gain.grid(row=0, column=1, sticky="ew")

        # Separador ornamental cuando ambos bloques estan visibles
        self.audio_divider = ctk.CTkLabel(
            self.audio_card,
            text="───  ❖  ───",
            font=ctk.CTkFont(family="Georgia", size=12),
            text_color=C_BORDER,
        )

        # Bloque Altavoz (PC -> Telefono)
        self.playback_section = ctk.CTkFrame(self.audio_card, fg_color="transparent")
        self.playback_section.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self.playback_section,
            text="🔊  Sonido de la PC a enviar (PC → Teléfono)",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        self.combo_loopback = ctk.CTkComboBox(
            self.playback_section,
            state="readonly",
            height=36,
            corner_radius=8,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            button_color=C_BORDER,
            button_hover_color=C_GOLD_DARK,
            dropdown_fg_color=C_CARD,
            dropdown_hover_color=C_CARD_SELECTED,
            dropdown_text_color=C_TEXT,
            text_color=C_TEXT,
            values=[""],
            command=self._on_device_changed,
        )
        self.combo_loopback.grid(row=1, column=0, sticky="ew", pady=(0, 8))

        self.vu_pc = ctk.CTkProgressBar(
            self.playback_section,
            height=7,
            corner_radius=4,
            fg_color=C_CARD_INNER,
            progress_color=C_GOLD,
        )
        self.vu_pc.set(0)
        self.vu_pc.grid(row=2, column=0, sticky="ew")

        # --- PASO 3: VINCULO CON EL TELEFONO ---
        ctk.CTkLabel(
            scroll,
            text="✦  3. VINCULAR CON TU ANDROID",
            font=ctk.CTkFont(family="Georgia", size=13, weight="bold"),
            text_color=C_GOLD,
        ).grid(row=4, column=0, sticky="w", pady=(0, 8))

        link_card = self._make_card(scroll)
        link_card.grid(row=5, column=0, sticky="ew", pady=(0, 14))
        link_card.grid_columnconfigure(0, weight=1)

        ip_bar = ctk.CTkFrame(link_card, fg_color="transparent")
        ip_bar.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 8))
        ip_bar.grid_columnconfigure(0, weight=1)

        ip_info = ctk.CTkFrame(ip_bar, fg_color="transparent")
        ip_info.grid(row=0, column=0, sticky="w")

        self.lbl_big_ip = ctk.CTkLabel(
            ip_info,
            text=f"IP de esta PC:  {self.primary_ip}",
            font=ctk.CTkFont(family="Consolas", size=16, weight="bold"),
            text_color=C_GOLD_BRIGHT,
        )
        self.lbl_big_ip.pack(anchor="w")

        ctk.CTkLabel(
            ip_info,
            text="Abre la app en tu teléfono: esta PC aparecerá automáticamente para conectar en un toque.",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
        ).pack(anchor="w", pady=(2, 0))

        ip_btns = ctk.CTkFrame(ip_bar, fg_color="transparent")
        ip_btns.grid(row=0, column=1, sticky="e")

        self.btn_copy_ip = ctk.CTkButton(
            ip_btns,
            text="Copiar IP",
            width=96,
            height=32,
            corner_radius=7,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            border_width=1,
            text_color=C_TEXT,
            hover_color=C_CARD_SELECTED,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._copy_ip,
        )
        self.btn_copy_ip.pack(side="left", padx=(0, 8))

        self.btn_usb = ctk.CTkButton(
            ip_btns,
            text="⚡ Modo USB",
            width=112,
            height=32,
            corner_radius=7,
            fg_color=C_CARD_INNER,
            border_color=C_GOLD_DARK,
            border_width=1,
            text_color=C_GOLD_BRIGHT,
            hover_color=C_CARD_SELECTED,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=self._activate_usb_mode,
        )
        self.btn_usb.pack(side="left")

        ctk.CTkFrame(link_card, height=1, fg_color=C_BORDER).grid(
            row=1, column=0, sticky="ew", padx=18, pady=(4, 10)
        )

        self.clients_container = ctk.CTkFrame(link_card, fg_color="transparent")
        self.clients_container.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 14))
        self.clients_container.grid_columnconfigure(0, weight=1)
        self._render_clients([])

        # --- OPCIONES AVANZADAS Y REGISTRO (PLEGABLE) ---
        self.btn_adv = ctk.CTkButton(
            scroll,
            text="▸  Mostrar opciones avanzadas y registro",
            height=30,
            anchor="w",
            fg_color="transparent",
            hover_color=C_CARD,
            text_color=C_MUTED,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._toggle_advanced,
        )
        self.btn_adv.grid(row=6, column=0, sticky="ew")

        self.adv_card = self._make_card(scroll)
        self.adv_card.grid_columnconfigure((0, 1), weight=1)

        # Interruptores avanzados
        self.var_compress = ctk.BooleanVar(value=self.config_data.get("compress", False))
        ctk.CTkSwitch(
            self.adv_card,
            text="Modo Wi-Fi lento (compresión 4:1)",
            text_color=C_TEXT,
            progress_color=C_GOLD_DARK,
            button_color=C_GOLD_BRIGHT,
            variable=self.var_compress,
            command=self._on_compress_toggled,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 8))

        self.var_automute = ctk.BooleanVar(value=self.config_data.get("auto_mute", False))
        ctk.CTkSwitch(
            self.adv_card,
            text="Silenciar parlantes PC al conectar",
            text_color=C_TEXT,
            progress_color=C_GOLD_DARK,
            button_color=C_GOLD_BRIGHT,
            variable=self.var_automute,
            command=self._on_automute_toggled,
        ).grid(row=0, column=1, sticky="w", padx=18, pady=(14, 8))

        self.var_tray = ctk.BooleanVar(value=self.config_data.get("minimize_to_tray", True))
        ctk.CTkSwitch(
            self.adv_card,
            text="Minimizar a la bandeja al cerrar",
            text_color=C_TEXT,
            progress_color=C_GOLD_DARK,
            button_color=C_GOLD_BRIGHT,
            variable=self.var_tray,
            command=self._persist_current_config,
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 12))

        self.var_autostart = ctk.BooleanVar(value=is_autostart_enabled())
        ctk.CTkSwitch(
            self.adv_card,
            text="Iniciar automáticamente con Windows",
            text_color=C_TEXT,
            progress_color=C_GOLD_DARK,
            button_color=C_GOLD_BRIGHT,
            variable=self.var_autostart,
            command=self._on_autostart_toggled,
        ).grid(row=1, column=1, sticky="w", padx=18, pady=(0, 12))

        net_adv = ctk.CTkFrame(self.adv_card, fg_color="transparent")
        net_adv.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 12))
        net_adv.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(net_adv, text="Red:", text_color=C_MUTED).grid(row=0, column=0, padx=(0, 6))
        self.combo_ip = ctk.CTkComboBox(
            net_adv,
            state="readonly",
            height=30,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            button_color=C_BORDER,
            dropdown_fg_color=C_CARD,
            text_color=C_TEXT,
            values=[""],
            command=self._on_device_changed,
        )
        self.combo_ip.grid(row=0, column=1, sticky="ew", padx=(0, 12))

        ctk.CTkLabel(net_adv, text="Nombre PC:", text_color=C_MUTED).grid(row=0, column=2, padx=(0, 6))
        self.entry_name = ctk.CTkEntry(
            net_adv, width=130, height=30, fg_color=C_CARD_INNER, border_color=C_BORDER, text_color=C_TEXT
        )
        self.entry_name.insert(0, self.config_data.get("pc_name") or socket.gethostname())
        self.entry_name.grid(row=0, column=3, padx=(0, 12))

        ctk.CTkLabel(net_adv, text="Puerto:", text_color=C_MUTED).grid(row=0, column=4, padx=(0, 6))
        self.entry_port = ctk.CTkEntry(
            net_adv, width=76, height=30, fg_color=C_CARD_INNER, border_color=C_BORDER, text_color=C_TEXT
        )
        self.entry_port.insert(0, str(self.config_data.get("port", DEFAULT_PORT)))
        self.entry_port.grid(row=0, column=5)

        self.txt_log = ctk.CTkTextbox(
            self.adv_card,
            height=110,
            fg_color=C_CARD_INNER,
            border_color=C_BORDER,
            border_width=1,
            text_color=C_MUTED,
            font=ctk.CTkFont(family="Consolas", size=11),
            corner_radius=8,
        )
        self.txt_log.grid(row=3, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 16))
        self.txt_log.configure(state="disabled")

    def _create_mode_card(
        self, parent, col: int, mode_key: str, icon: str, title: str, desc: str, padx: tuple
    ) -> None:
        card = ctk.CTkFrame(
            parent,
            fg_color=C_CARD,
            border_color=C_BORDER,
            border_width=1,
            corner_radius=10,
        )
        card.grid(row=0, column=col, sticky="nsew", padx=padx)
        card.grid_columnconfigure(0, weight=1)

        lbl_title = ctk.CTkLabel(
            card,
            text=f"{icon}  {title}",
            font=ctk.CTkFont(family="Georgia", size=14, weight="bold"),
            text_color=C_TEXT,
        )
        lbl_title.grid(row=0, column=0, sticky="w", padx=14, pady=(12, 4))

        lbl_desc = ctk.CTkLabel(
            card,
            text=desc,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=C_MUTED,
            justify="left",
            wraplength=220,
        )
        lbl_desc.grid(row=1, column=0, sticky="w", padx=14, pady=(0, 12))

        self.mode_cards[mode_key] = card
        self.mode_titles[mode_key] = lbl_title

        for widget in (card, lbl_title, lbl_desc):
            widget.bind("<Button-1>", lambda _e, m=mode_key: self._select_mode(m))

    def _select_mode(self, mode_key: str) -> None:
        if self.current_mode == mode_key:
            return
        self.current_mode = mode_key
        self._update_mode_ui()
        self._persist_current_config()
        if self.is_running:
            self._hot_restart_server()

    def _update_mode_ui(self) -> None:
        for key, card in self.mode_cards.items():
            selected = key == self.current_mode
            card.configure(
                fg_color=C_CARD_SELECTED if selected else C_CARD,
                border_color=C_BORDER_GOLD if selected else C_BORDER,
                border_width=2 if selected else 1,
            )
            self.mode_titles[key].configure(
                text_color=C_GOLD_BRIGHT if selected else C_TEXT
            )

        # Mostrar unicamente los controles necesarios segun el modo elegido
        self.mic_section.grid_forget()
        self.audio_divider.grid_forget()
        self.playback_section.grid_forget()

        if self.current_mode == "mic":
            self.mic_section.grid(row=0, column=0, sticky="ew", padx=18, pady=16)
        elif self.current_mode == "playback":
            self.playback_section.grid(row=0, column=0, sticky="ew", padx=18, pady=16)
        else:
            self.mic_section.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 6))
            self.audio_divider.grid(row=1, column=0, pady=4)
            self.playback_section.grid(row=2, column=0, sticky="ew", padx=18, pady=(6, 16))

        self._update_vbcable_hint()

    def _update_vbcable_hint(self) -> None:
        chosen = self.combo_mic_out.get().lower()
        if any(k in chosen for k in ("cable", "vb-audio", "virtual")):
            self.lbl_vbcable_status.configure(
                text="✓ Cable virtual activo: en Discord o juegos elige 'CABLE Output' como micrófono.",
                text_color=C_OK_TXT,
            )
        else:
            self.lbl_vbcable_status.configure(
                text="⚠ Salida directa a parlantes/audífonos (oirás tu propia voz). Para Discord selecciona VB-Cable.",
                text_color=C_WARN_TXT,
            )

    def _toggle_advanced(self) -> None:
        self.advanced_visible = not self.advanced_visible
        if self.advanced_visible:
            self.adv_card.grid(row=7, column=0, sticky="ew", pady=(6, 10))
            self.btn_adv.configure(text="▾  Ocultar opciones avanzadas y registro")
        else:
            self.adv_card.grid_forget()
            self.btn_adv.configure(text="▸  Mostrar opciones avanzadas y registro")

    def _on_mic_device_changed(self, _value: str = "") -> None:
        self._update_vbcable_hint()
        self._on_device_changed()

    def _on_device_changed(self, _value: str = "") -> None:
        self.lbl_big_ip.configure(text=f"IP de esta PC:  {self._selected_display_ip()}")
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
        self._append_log(f"Auto-Mute de PC {'activado' if enabled else 'desactivado'}.")

    def _on_mic_gain_changed(self, value: float) -> None:
        self.lbl_mic_gain.configure(text=f"Potencia del micrófono: {int(value * 100)}%")
        if self.server is not None:
            self.server.set_mic_gain(float(value))
        self.config_data["mic_gain"] = round(float(value), 2)
        save_config(self.config_data)

    def _on_levels(self, pc_level: float, mic_level: float) -> None:
        if self.exiting:
            return
        self.vu_pc.set(max(0.0, min(1.0, pc_level)))
        self.vu_mic.set(max(0.0, min(1.0, mic_level)))

    def _hot_restart_server(self) -> None:
        if not self.is_running:
            return
        self._pending_hot_restart = True
        self._append_log("Aplicando cambio de configuracion en caliente…")
        self._stop_server()

    def _activate_usb_mode(self) -> None:
        self._refresh_devices()
        usb_ip = detect_usb_tethering_ip()
        if usb_ip:
            for lbl, val in self.ip_map.items():
                if val == usb_ip:
                    self.combo_ip.set(lbl)
                    break
            self.lbl_big_ip.configure(text=f"IP USB activa:  {usb_ip}")
            self.clipboard_clear()
            self.clipboard_append(usb_ip)
            self._append_log(f"[USB] Interfaz USB detectada ({usb_ip}) y copiada.")
            self.btn_usb.configure(text="✓ USB Activo")
            self.after(2200, lambda: self.btn_usb.configure(text="⚡ Modo USB"))
            if self.is_running:
                self._hot_restart_server()
            else:
                self._start_server()
            return

        win = ctk.CTkToplevel(self)
        win.title("Conectar por Cable USB")
        win.geometry("470x255")
        win.resizable(False, False)
        win.configure(fg_color=C_CARD)
        win.transient(self)
        win.grab_set()

        ctk.CTkLabel(
            win,
            text="✦  Vínculo por Cable USB (Latencia mínima)",
            font=ctk.CTkFont(family="Georgia", size=14, weight="bold"),
            text_color=C_GOLD_BRIGHT,
        ).pack(anchor="w", padx=20, pady=(18, 10))

        msg = (
            "1. Conecta tu Android a la PC con un cable USB.\n"
            "2. En la app del teléfono toca 'Anclaje USB' (o ve a Ajustes >\n"
            "   Redes > Zona Wi-Fi/Anclaje) y activa 'Anclaje por USB'.\n"
            "3. Pulsa 'Detectar ahora' para fijar la conexión directa por cable."
        )
        ctk.CTkLabel(
            win,
            text=msg,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_TEXT,
            justify="left",
        ).pack(anchor="w", padx=20, pady=(0, 18))

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(0, 14))

        ctk.CTkButton(
            row,
            text="↻ Detectar ahora",
            fg_color=C_GOLD,
            hover_color=C_GOLD_BRIGHT,
            text_color=C_DARK_TEXT,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=lambda: (win.destroy(), self._activate_usb_mode()),
        ).pack(side="left")

        ctk.CTkButton(
            row,
            text="Cerrar",
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_TEXT,
            hover_color=C_CARD_SELECTED,
            command=win.destroy,
        ).pack(side="right")

    def _show_vbcable_help(self) -> None:
        win = ctk.CTkToplevel(self)
        win.title("Usar teléfono como micrófono en Discord")
        win.geometry("470x265")
        win.resizable(False, False)
        win.configure(fg_color=C_CARD)
        win.transient(self)
        win.grab_set()

        ctk.CTkLabel(
            win,
            text="✦  Configurar micrófono sin eco para Discord y juegos",
            font=ctk.CTkFont(family="Georgia", size=14, weight="bold"),
            text_color=C_GOLD_BRIGHT,
            wraplength=430,
            justify="left",
        ).pack(anchor="w", padx=20, pady=(18, 10))

        steps = (
            "1. Instala VB-Cable (controlador gratuito de cable virtual).\n"
            "2. Pulsa '↻ Detectar dispositivos' en esta ventana y elige\n"
            "   'CABLE Input (VB-Audio Virtual Cable)'.\n"
            "3. En Discord (Ajustes > Voz y video), selecciona 'CABLE Output'\n"
            "   como Dispositivo de entrada."
        )
        ctk.CTkLabel(
            win,
            text=steps,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=C_TEXT,
            justify="left",
        ).pack(anchor="w", padx=20, pady=(0, 18))

        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=(0, 16))

        ctk.CTkButton(
            btns,
            text="Descargar VB-Cable ↗",
            fg_color=C_GOLD,
            hover_color=C_GOLD_BRIGHT,
            text_color=C_DARK_TEXT,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            command=lambda: webbrowser.open("https://vb-audio.com/Cable/"),
        ).pack(side="left")

        ctk.CTkButton(
            btns,
            text="Cerrar",
            fg_color="transparent",
            border_color=C_BORDER,
            border_width=1,
            text_color=C_TEXT,
            hover_color=C_CARD_SELECTED,
            command=win.destroy,
        ).pack(side="right")

    def _render_clients(self, clients: List[dict]) -> None:
        for child in self.clients_container.winfo_children():
            child.destroy()

        if not clients:
            ctk.CTkLabel(
                self.clients_container,
                text="◇  Ningún teléfono vinculado en este momento.",
                font=ctk.CTkFont(family="Segoe UI", size=12),
                text_color=C_MUTED,
            ).grid(row=0, column=0, sticky="w", pady=4)
            return

        mode_names = {
            "TX": "Micrófono activo",
            "RX": "Escuchando PC",
            "DUPLEX": "Bidireccional",
        }
        for idx, c in enumerate(clients):
            row = ctk.CTkFrame(
                self.clients_container,
                fg_color=C_CARD_SELECTED,
                border_color=C_BORDER_GOLD,
                border_width=1,
                corner_radius=8,
            )
            row.grid(row=idx, column=0, sticky="ew", pady=(0, 6))
            row.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                row,
                text=f"✦  {c['name']}   ({c['ip']})",
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                text_color=C_TEXT,
            ).grid(row=0, column=0, sticky="w", padx=14, pady=10)

            friendly_mode = mode_names.get(c["mode"], c["mode"])
            ctk.CTkLabel(
                row,
                text=friendly_mode,
                font=ctk.CTkFont(family="Georgia", size=11, weight="bold"),
                fg_color=C_CRIMSON_BG,
                text_color=C_GOLD_BRIGHT,
                corner_radius=6,
                padx=10,
                pady=3,
            ).grid(row=0, column=1, sticky="e", padx=14)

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
            self._append_log("[!] No se pudo actualizar el inicio automatico.")
        self._persist_current_config()

    def _persist_current_config(self) -> None:
        bind_ip = self.ip_map.get(self.combo_ip.get(), "0.0.0.0")
        try:
            port = int(self.entry_port.get().strip())
        except ValueError:
            port = DEFAULT_PORT

        data = {
            "mode": self.current_mode,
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
        self.btn_copy_ip.configure(text="¡Copiada!")
        self.after(1500, lambda: self.btn_copy_ip.configure(text="Copiar IP"))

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
        ip_labels = [f"{self.primary_ip}  (Automático - Todas las redes)"]
        self.ip_map[ip_labels[0]] = "0.0.0.0"
        for ip in ips:
            tag = "Cable USB" if ip == usb_ip else "Solo esta red"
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
        self.lbl_big_ip.configure(text=f"IP de esta PC:  {self._selected_display_ip()}")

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
            clean_name = dev["name"].replace(" [Loopback]", "")
            label = f"{clean_name}  ({int(dev['defaultSampleRate'])} Hz)"
            self.loopback_map[label] = int(dev["index"])
            lb_labels.append(label)
            if saved_lb_label and clean_name in saved_lb_label:
                selected_lb = label
            elif selected_lb is None and default_lb is not None and int(dev["index"]) == default_lb:
                selected_lb = label

        self.output_map.clear()
        out_labels: List[str] = []
        selected_out: Optional[str] = None
        for dev in outputs:
            label = f"{dev['name']}  ({int(dev['defaultSampleRate'])} Hz)"
            self.output_map[label] = int(dev["index"])
            out_labels.append(label)
            if saved_out_label and dev["name"] in saved_out_label:
                selected_out = label
            elif selected_out is None and default_out is not None and int(dev["index"]) == default_out:
                selected_out = label

        self.combo_loopback.configure(values=lb_labels or ["Sin dispositivos disponibles"])
        if selected_lb:
            self.combo_loopback.set(selected_lb)
        elif lb_labels:
            self.combo_loopback.set(lb_labels[0])

        self.combo_mic_out.configure(values=out_labels or ["Sin salidas disponibles"])
        if selected_out:
            self.combo_mic_out.set(selected_out)
        elif out_labels:
            self.combo_mic_out.set(out_labels[0])

        self._update_vbcable_hint()
        self._append_log(f"Dispositivos listos: {len(lb_labels)} fuentes, {len(out_labels)} salidas.")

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
            text="DETENER",
            fg_color=C_CRIMSON,
            hover_color=C_CRIMSON_HOVER,
            text_color=C_TEXT,
        )
        self.status_badge.configure(
            text="✦  ESPERANDO TELÉFONO",
            fg_color=C_CARD_SELECTED,
            text_color=C_GOLD_BRIGHT,
        )

        self.server = BidirectionalAudioServer(
            port=port,
            loopback_index=lb_idx,
            mic_output_index=out_idx,
            name=name,
            bind_ip=bind_ip,
            mode=self.current_mode,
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
                text="✦  ESPERANDO TELÉFONO",
                fg_color=C_CARD_SELECTED,
                text_color=C_GOLD_BRIGHT,
            )
        else:
            self.status_badge.configure(
                text=f"✦  VÍNCULO ACTIVO ({len(clients)})",
                fg_color=C_CRIMSON_BG,
                text_color=C_GOLD_BRIGHT,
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
            text="INICIAR",
            fg_color=C_GOLD,
            hover_color=C_GOLD_BRIGHT,
            text_color=C_DARK_TEXT,
        )
        self.status_badge.configure(
            text="◇  DETENIDO",
            fg_color=C_CARD_INNER,
            text_color=C_MUTED,
        )
        if error_msg:
            self._append_log(f"[!] El servidor se detuvo por error: {error_msg}")
        else:
            self._append_log("Servidor detenido.")


if __name__ == "__main__":
    app = LanAudioApp()
    app.mainloop()
