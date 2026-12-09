"""
LAN Audio Stream - Interfaz grafica moderna para Windows (CustomTkinter).
"""

import socket
import time
from typing import Dict, List, Optional

import customtkinter as ctk

from server import (
    DEFAULT_PORT,
    BidirectionalAudioServer,
    get_local_ips,
    query_devices_snapshot,
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


class LanAudioApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()

        self.title("LAN Audio Stream")
        self.geometry("640x680")
        self.minsize(580, 600)

        self.server: Optional[BidirectionalAudioServer] = None
        self.is_running = False

        self.loopback_map: Dict[str, int] = {}
        self.output_map: Dict[str, int] = {}
        self.primary_ip = get_local_ips()[0]

        self._build_ui()
        self._refresh_devices()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Inicia el servidor automaticamente al abrir la app para mayor comodidad
        self.after(300, self._start_server)

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(4, weight=1)

        # --- Encabezado ---
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 8))
        header.grid_columnconfigure(0, weight=1)

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            title_box,
            text="LAN Audio Stream",
            font=ctk.CTkFont(size=24, weight="bold"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_box,
            text="Audio bidireccional PC ↔ Android por red local",
            font=ctk.CTkFont(size=13),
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
        net_card.grid(row=1, column=0, sticky="ew", padx=20, pady=8)
        net_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            net_card,
            text="Red local",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(12, 8))

        # Fila IP
        ctk.CTkLabel(net_card, text="IP de esta PC:", text_color="#9CA3AF").grid(
            row=1, column=0, sticky="w", padx=(16, 8), pady=4
        )
        self.lbl_ip = ctk.CTkLabel(
            net_card,
            text=self.primary_ip,
            font=ctk.CTkFont(family="Consolas", size=15, weight="bold"),
        )
        self.lbl_ip.grid(row=1, column=1, sticky="w", padx=4, pady=4)

        self.btn_copy_ip = ctk.CTkButton(
            net_card,
            text="Copiar IP",
            width=96,
            height=28,
            fg_color="#374151",
            hover_color="#4B5563",
            command=self._copy_ip,
        )
        self.btn_copy_ip.grid(row=1, column=2, sticky="e", padx=16, pady=4)

        # Fila Nombre y Puerto
        fields_row = ctk.CTkFrame(net_card, fg_color="transparent")
        fields_row.grid(row=2, column=0, columnspan=3, sticky="ew", padx=16, pady=(6, 14))
        fields_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(fields_row, text="Nombre PC:", text_color="#9CA3AF").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.entry_name = ctk.CTkEntry(fields_row, height=32)
        self.entry_name.insert(0, socket.gethostname())
        self.entry_name.grid(row=0, column=1, sticky="ew", padx=(0, 14))

        ctk.CTkLabel(fields_row, text="Puerto UDP:", text_color="#9CA3AF").grid(
            row=0, column=2, sticky="w", padx=(0, 8)
        )
        self.entry_port = ctk.CTkEntry(fields_row, width=90, height=32)
        self.entry_port.insert(0, str(DEFAULT_PORT))
        self.entry_port.grid(row=0, column=3, sticky="e")

        # --- Tarjeta de Dispositivos de Audio ---
        dev_card = ctk.CTkFrame(self, corner_radius=14)
        dev_card.grid(row=2, column=0, sticky="ew", padx=20, pady=8)
        dev_card.grid_columnconfigure(0, weight=1)

        dev_hdr = ctk.CTkFrame(dev_card, fg_color="transparent")
        dev_hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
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

        self.combo_loopback = ctk.CTkComboBox(dev_card, state="readonly", height=34, values=[""])
        self.combo_loopback.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 10))

        ctk.CTkLabel(
            dev_card,
            text="Teléfono → PC (salida para el micrófono del teléfono, ej. VB-Cable):",
            text_color="#9CA3AF",
            font=ctk.CTkFont(size=12),
        ).grid(row=3, column=0, sticky="w", padx=16, pady=(2, 2))

        self.combo_mic_out = ctk.CTkComboBox(dev_card, state="readonly", height=34, values=[""])
        self.combo_mic_out.grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 14))

        # --- Boton principal + Clientes ---
        ctrl_frame = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_frame.grid(row=3, column=0, sticky="ew", padx=20, pady=6)
        ctrl_frame.grid_columnconfigure(0, weight=1)

        self.btn_toggle = ctk.CTkButton(
            ctrl_frame,
            text="Iniciar servidor",
            height=44,
            font=ctk.CTkFont(size=15, weight="bold"),
            corner_radius=12,
            command=self._toggle_server,
        )
        self.btn_toggle.grid(row=0, column=0, sticky="ew")

        # --- Tarjeta de Clientes conectados + Registro ---
        log_card = ctk.CTkFrame(self, corner_radius=14)
        log_card.grid(row=4, column=0, sticky="nsew", padx=20, pady=(8, 18))
        log_card.grid_columnconfigure(0, weight=1)
        log_card.grid_rowconfigure(2, weight=1)

        self.lbl_clients = ctk.CTkLabel(
            log_card,
            text="Teléfonos conectados: ninguno",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#9CA3AF",
        )
        self.lbl_clients.grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))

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
        self.txt_log.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.txt_log.configure(state="disabled")

    def _copy_ip(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.primary_ip)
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
        try:
            loopbacks, outputs, default_lb, default_out = query_devices_snapshot()
        except Exception as exc:
            self._append_log(f"[!] Error al leer dispositivos de audio: {exc}")
            return

        self.primary_ip = get_local_ips()[0]
        self.lbl_ip.configure(text=self.primary_ip)

        self.loopback_map.clear()
        lb_labels: List[str] = []
        selected_lb: Optional[str] = None
        for dev in loopbacks:
            label = f"[{dev['index']}] {dev['name']} ({int(dev['defaultSampleRate'])} Hz)"
            self.loopback_map[label] = int(dev["index"])
            lb_labels.append(label)
            if default_lb is not None and int(dev["index"]) == default_lb:
                selected_lb = label

        self.output_map.clear()
        out_labels: List[str] = []
        selected_out: Optional[str] = None
        for dev in outputs:
            label = f"[{dev['index']}] {dev['name']} ({int(dev['defaultSampleRate'])} Hz)"
            self.output_map[label] = int(dev["index"])
            out_labels.append(label)
            if default_out is not None and int(dev["index"]) == default_out:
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

        lb_idx = self.loopback_map.get(self.combo_loopback.get())
        out_idx = self.output_map.get(self.combo_mic_out.get())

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

    def _on_close(self) -> None:
        self._stop_server()
        self.destroy()


if __name__ == "__main__":
    app = LanAudioApp()
    app.mainloop()
