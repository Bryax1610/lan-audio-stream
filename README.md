# LAN Audio Stream (Bidireccional)

Aplicacion abierta para transmitir audio en ambas direcciones entre Windows y Android en tiempo real por red local (Wi-Fi o anclaje USB), sin licencias ni servicios externos.

## Modos disponibles

- **PC -> Telefono:** Escucha el audio del sistema de Windows en el telefono (WASAPI loopback -> UDP `LANA` -> `AudioTrack` en baja latencia).
- **Telefono -> PC:** Usa el microfono del telefono en Windows (Android `AudioRecord` con cancelacion de eco por hardware -> UDP `LANM` -> salida de audio en Windows).
- **Bidireccional (full-duplex):** Ambos flujos activos al mismo tiempo en el mismo puerto UDP (`55555`).

## Estructura del proyecto

- `pc-server/`: Servidor bidireccional en Python para Windows (`PyAudioWPatch`).
- `android-app/`: Aplicacion nativa de Android (Kotlin + Material 3) con servicio en primer plano (`mediaPlayback|microphone`) y autodescubrimiento por UDP (`55556`).

## 1. Usar el microfono del telefono en apps de Windows (Discord, Zoom, OBS)

Windows no permite que un programa cree un microfono virtual sin un driver de audio virtual. Para que otras apps detecten tu telefono como microfono:

1. Instala un cable de audio virtual gratuito como **VB-Cable** (de VB-Audio).
2. `server.py` detecta automaticamente **CABLE Input** y envia alli el audio que llega del microfono del telefono (tambien puedes elegir cualquier salida con `--mic-output <NUMERO>`).
3. En Discord, Zoom, OBS o la configuracion de sonido de Windows, selecciona **CABLE Output** como tu dispositivo de entrada (microfono).

> Nota: Si no tienes un cable virtual instalado, `server.py` reproducira el microfono del telefono en tu salida de audio predeterminada para que puedas probarlo de inmediato (usa audifonos para evitar eco).

## 2. Ejecutar el servidor en Windows (PC)

1. Haz doble clic en `pc-server\start_server.bat` o ejecuta desde PowerShell:
   ```powershell
   .\.venv\Scripts\python.exe server.py --list-devices
   .\.venv\Scripts\python.exe server.py --device <INDICE_LOOPBACK> --mic-output <INDICE_SALIDA>
   ```
2. Si el Firewall de Windows bloquea la conexion, permite los puertos UDP **55555** y **55556** en red privada:
   ```powershell
   New-NetFirewallRule -DisplayName "LAN Audio Stream UDP" -Direction Inbound -Protocol UDP -LocalPort 55555,55556 -Action Allow -Profile Private
   ```

## 3. Compilar e instalar la app en Android

1. Abre la carpeta `android-app` en **Android Studio**.
2. Espera a que sincronice Gradle (`local.properties` ya apunta a tu Android SDK).
3. Conecta tu telefono con depuracion USB y presiona **Run** (o genera el APK desde **Build > Build Bundle(s) / APK(s) > Build APK(s)**).
4. En la app, elige si quieres activar **PC -> Telefono**, **Telefono -> PC** o ambos, toca tu PC en la lista y presiona **Conectar**.
