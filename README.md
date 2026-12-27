<p align="center">
  <img src="assets/icono.png" width="96" alt="Ícono de FileSync Pro">
</p>

<h1 align="center">FileSync Pro</h1>

<p align="center">
  Aplicación de escritorio para <b>Windows y macOS</b> (Python + Tkinter) que organiza archivos automáticamente y lee facturas con OCR.<br>
  Pensada para pymes, contadores y freelancers en Colombia. Se vende por licencia mensual o anual, con tres opciones: Básica, Pro y Premium.<br>
  <a href="https://claude.ai/artifact/7Pc89QFJihBon8PRmTnSno">Sitio web</a>
</p>

![FileSync Pro en modo claro](docs/captura-claro.png)

## Descargar

Descarga FileSync Pro para Windows o Mac desde el **[sitio web](https://claude.ai/artifact/7Pc89QFJihBon8PRmTnSno#demo)**.

¿Dudas? Escribe por [WhatsApp](https://wa.me/573054139394) o a `filesyncpro@gmail.com`.

<details>
<summary><b>Windows dice «Windows protegió su PC»</b></summary>

FileSync Pro todavía no tiene firma de código, así que SmartScreen muestra ese aviso la primera vez. Haz clic en **Más información** → **Ejecutar de todas formas**. El instalador no pide permisos de administrador y al desinstalar no borra tu licencia ni tus datos.
</details>

<details>
<summary><b>Mac dice que «no se puede abrir» o que es de un desarrollador no identificado</b></summary>

1. Abre el .dmg (solo para Mac con Apple Silicon, M1 o posterior) y arrastra **FileSync Pro** a la carpeta **Aplicaciones**.
2. Ábrelo una vez (aparecerá el aviso) y ciérralo.
3. Ve a **Ajustes del Sistema → Privacidad y seguridad**, baja hasta el mensaje de FileSync Pro y pulsa **Abrir de todas formas**.
</details>

## Funciones

- **Organización automática.** Clasifica por categoría (documentos, imágenes, video, audio, código, comprimidos...) y por año y mes. En las fotos usa la fecha EXIF cuando existe. Se puede usar la misma carpeta como origen y destino.
- **Duplicados por contenido.** Compara el hash SHA-256 de cada archivo, no el nombre. Los duplicados no se borran: van a una cuarentena recuperable que se vacía sola a los 30 días.
- **Extractor de facturas.** Lee PDF digitales, PDF escaneados e imágenes (PNG, JPG, TIFF...) y saca proveedor, NIT, número, fecha, subtotal, IVA y total. Las **facturas electrónicas de la DIAN** (el XML, o el `.zip` que lo trae) se leen campo por campo, sin OCR y sin errores. Comprueba el **dígito de verificación del NIT**, permite **corregir** cualquier campo antes de exportar y exporta a **CSV** o a **Excel** con montos numéricos y totales. El motor OCR (Tesseract, español e inglés) viene **dentro** del `.exe` y del `.app`.
- **Vista previa.** Muestra a dónde irá cada archivo antes de mover nada.
- **Reglas propias.** «Si el nombre contiene *extracto*, va a la carpeta *Bancos*»: tienen prioridad sobre la categoría automática.
- **Historial.** Las 5 últimas organizaciones quedan guardadas y cualquiera se puede deshacer.
- **Vigilar una carpeta** (Premium). Organiza sola, cada minuto, lo que llega a Descargas u otra carpeta, esperando a que cada archivo termine de descargarse.
- **Operaciones seguras.** No deja organizar carpetas del sistema, de programas, la carpeta de usuario completa ni sus propios datos. Si una carpeta ya está organizada, no toca lo que ya está en su sitio. Escribe en el diario cada movimiento antes de hacerlo, así que reanudar y deshacer funcionan incluso después de un apagón. Un archivo con problemas no detiene la organización. Deshacer conserva las copias que modificaste y se puede reintentar.
- **Aviso de versión nueva**, una vez al día, consultando la lista pública de versiones en GitHub. En Windows, el botón **Actualizar ahora** la descarga, comprueba su SHA-256, la instala sobre la anterior y vuelve a abrir la app.
- **Opcional:** borra las carpetas que quedan vacías en el origen, aunque nunca borra archivos.
- **Modo oscuro** que se aplica a toda la ventana sin reiniciar y se recuerda.
- **Atajos:** Ctrl/⌘+O (origen), Ctrl/⌘+D (destino), F5 (organizar) y F1 (tutorial guiado).

![FileSync Pro en modo oscuro](docs/captura-oscuro.png)

## Archivos

- `Organizador.py`: la ventana principal, las licencias y la configuración. Reexporta las clases que se movieron a los paquetes de abajo.
- `filesync_core/organizador.py`: reglas de organización (categorías, fechas, recibos, reglas propias, nombres únicos).
- `filesync_core/extractor_facturas.py` y `filesync_core/facturas.py`: extractor de facturas, factura electrónica DIAN, NIT y exportación segura a CSV y Excel.
- `filesync_core/journal.py` y `filesync_core/recuperacion.py`: diario de cada organización, reanudar, deshacer e historial.
- `filesync_core/rsa_verify.py`: verificación de firmas RSA de licencias, sin dependencias.
- `filesync_core/almacenamiento.py`: carpeta de datos de la app y registro.
- `filesync_core/safety.py`: operaciones seguras de archivos (carpetas protegidas, rutas, escritura atómica, cuarentena y purga).
- `filesync_ui/`: tema claro y oscuro, diálogos en español y controles reutilizables.
- `server/firma_licencias.gs` y `tools/generar_claves_licencia.py`: firma RSA opcional de licencias (ver `docs/LICENCIAS_RSA.md`).
- `filesync_core/platform_compat.py`: diferencias entre Windows y macOS (tipografías, carpeta de datos, identificador de equipo, recorrido de carpetas, ubicación de Tesseract).
- `FileSync Pro.spec`: especificación de PyInstaller, la misma para Windows y macOS.
- `build.ps1`: compila `dist\FileSync Pro.exe` y el instalador en Windows, prepara y adelgaza el Tesseract incluido y, si el `.env` trae un certificado, firma todo.
- `installer/FileSyncPro.iss`: instalador de Windows (Inno Setup).
- `packaging/entitlements.plist`: permisos con los que se firma la app de Mac.
- `build_mac.sh`: compila `FileSync Pro.app`, `.zip` y `.dmg` en macOS.
- `tools/slim_tesseract_win.py`: adelgaza Tesseract para el `.exe`.
- `tools/bundle_tesseract_mac.py`: mete Tesseract dentro del `.app`, con rutas reubicadas y firma.
- `tools/probar_licencias_make.py`: prueba de punta a punta del flujo de licencias (pago simulado, correo, canje y renovación).
- `.github/workflows/build-mac.yml`: compila la versión de Mac en GitHub Actions, para Apple Silicon (desde la 3.3.3 no hay versión para Mac con Intel).
- `.github/workflows/release.yml`: compila Windows y Mac y publica la versión en Releases al subir una etiqueta `v*`.
- `.github/workflows/ci.yml`: en cada push corre las pruebas en Windows y Linux, `ruff` y `pip-audit` (gratis en repositorios públicos). `.github/dependabot.yml` avisa de dependencias desactualizadas.
- `CHANGELOG.md` y `PROGRESO_MEJORAS.md`: cambios por versión y registro de la última auditoría.
- `packaging/notas_version.md`: notas que acompañan cada versión publicada.
- `tests/`: pruebas automáticas (`pytest`).
- `assets/`: íconos y logo.
- `docs/index.html`: el sitio web de FileSync Pro, la misma página publicada en [Sitio web](https://claude.ai/artifact/7Pc89QFJihBon8PRmTnSno). Es un solo archivo HTML, sin dependencias.

## Desarrollo

```powershell
Copy-Item .env.example .env      # rellénalo con tus valores reales
pip install -r requirements-desktop.txt
python Organizador.py
```

Pruebas y estilo:

```powershell
pip install -r requirements-dev.txt
python -m pytest
ruff check Organizador.py filesync_core filesync_ui tools tests --select F,E9
pip-audit -r requirements-desktop.txt
```

Las pruebas incluyen pruebas de integración que abren la ventana real; en Linux se corren con `xvfb-run -a python -m pytest`.

El **modo desarrollador** (todas las funciones sin licencia) solo existe al ejecutar desde el código fuente. Se activa con `FILESYNC_PRO_DEV_MODE=1` o poniendo el nombre del equipo en `FILESYNC_PRO_DEV_HOSTNAMES`. Para probar la app como la vería un cliente se usa `FILESYNC_PRO_SIMULATE_CUSTOMER=1`.

Dentro del `.exe` y del `.app` el modo desarrollador está siempre apagado. Además, la app ignora las variables de entorno `FILESYNC_PRO_*` y `WOMPI_*`, los `.env` y los JSON sueltos: **solo cuenta la configuración embebida al compilar**.

Para probar el `.exe` como desarrollador existe `.\build.ps1 -Dev`. Genera `dist_dev\FileSync Pro DEV.exe` con la huella del equipo donde se compila (un hash de su `MachineGuid`) y solo da acceso en ese equipo. Es solo para uso personal: no se distribuye.

## Compilar y distribuir

**Windows:**

```powershell
.\build.ps1
```

`build.ps1` genera `desktop_runtime_config.json` a partir del `.env`, con la URL del servicio de activación, la clave pública RSA con que se verifican sus respuestas (obligatoria, ver `docs/LICENCIAS_RSA.md`), los links de pago y la licencia por defecto. Lo embebe en `dist\FileSync Pro.exe`. Además prepara Tesseract en `vendor\tesseract` y lo adelgaza. Con `-SkipOcr` compila sin OCR y con `-NoSlim` deja Tesseract completo.

Si está instalado [Inno Setup](https://jrsoftware.org/isinfo.php) 6.3 o superior (`winget install JRSoftware.InnoSetup`), también genera el instalador `dist\FileSync-Pro-Setup.exe` (nombre fijo, para que el enlace de descarga no cambie) a partir de `installer/FileSyncPro.iss`. El instalador no pide permisos de administrador, crea los accesos directos y aparece en «Agregar o quitar programas». Al desinstalar no se borran la licencia ni los datos del usuario. Con `-SkipInstaller` se omite. Al terminar muestra el SHA-256 del `.exe` y del instalador.

**macOS:** `bash build_mac.sh` en un Mac, o sin Mac en *Actions > Build macOS > Run workflow*. El flujo arma la configuración desde el secret de Actions `FILESYNC_PRO_RUNTIME_CONFIG`, que contiene el mismo JSON que genera `build.ps1`. Compila la versión arm64 (Apple Silicon), corre las pruebas y una prueba de humo de la ventana, y comprueba que el OCR incluido funciona después de desinstalar Tesseract del runner. Sin firma de Apple, el primer arranque se aprueba a mano en *Ajustes del Sistema > Privacidad y seguridad > Abrir igualmente*.

Para comprobar el OCR de un ejecutable ya compilado: `--ocr-selftest` (debe terminar en `resultado=OK`).

### Publicar una versión

Los botones de descarga de la web apuntan a `https://github.com/Camperillo30/FileSync-Pro/releases/latest/download/<archivo>`, que siempre lleva a la última versión publicada (las *pre-release* no cuentan como "última"). Los nombres de archivo son fijos: `FileSync-Pro-Setup.exe` y `FileSync-Pro-macOS-AppleSilicon.dmg`.

1. Sube `APP_VERSION` en `Organizador.py` (por ejemplo a `3.2.0`) y haz *Commit and Push* en PyCharm.
2. Crea la etiqueta en PyCharm (*Git > New Tag*): `v3.2.0` para una versión definitiva, o `v3.2.0-beta` (con guion) para una pre-release.
3. Súbela: *Git > Push*, con la casilla **Push tags** marcada.

GitHub publica la versión solo. Si la etiqueta no coincide con `APP_VERSION`, se detiene sin compilar. También se puede lanzar a mano desde *Actions > Publicar versión > Run workflow*.

El flujo `.github/workflows/release.yml` compila en los servidores de GitHub, sin necesitar tu PC:

- **Windows** (`windows-latest`): corre el mismo `build.ps1`, prueba el OCR del `.exe` e instala y desinstala el instalador en silencio.
- **Mac** (Apple Silicon): reutiliza *Build macOS*.

Después publica `v<versión>` con los dos archivos y las notas de `packaging/notas_version.md`, que se pueden editar luego en *Releases*. Si la versión ya existía, reemplaza sus archivos.

### Firma de código

Sin firma, Windows muestra «Editor desconocido» y SmartScreen avisa; macOS bloquea la app hasta que el usuario la aprueba en Ajustes. Todo está listo para firmar en cuanto existan los certificados.

**Windows** (certificado de firma de código, por ejemplo Certum Standard Code Signing con SimplySign):

1. Pon el certificado en el `.env` (nunca se empaqueta en el `.exe`):
   - Certificado en el almacén de Windows, token USB o SimplySign (con SimplySign Desktop abierto y la sesión iniciada): `FILESYNC_SIGN_CERT_THUMBPRINT=<huella SHA-1>`. La huella se ve con `Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert`.
   - O un archivo: `FILESYNC_SIGN_PFX=C:\ruta\cert.pfx` y `FILESYNC_SIGN_PFX_PASSWORD=...`.
2. `.\build.ps1` firma solo, con `signtool` (Windows SDK) y sello de tiempo: el Tesseract incluido, el `.exe`, el instalador y el desinstalador. Verifica cada firma. Si el certificado no está disponible, avisa y compila sin firmar.

SmartScreen puede seguir avisando las primeras semanas: la reputación de un certificado nuevo se gana con las descargas.

**macOS** (Apple Developer Program, certificado «Developer ID Application»):

1. Exporta el certificado desde Acceso a Llaveros como `.p12` y crea una contraseña de app en account.apple.com.
2. Agrega estos *secrets* en GitHub: `MACOS_CERT_P12_BASE64` (el `.p12` en base64: `base64 -i certificado.p12`), `MACOS_CERT_PASSWORD`, `APPLE_ID`, `APPLE_TEAM_ID` y `APPLE_APP_PASSWORD`.
3. *Build macOS* firma la app con runtime reforzado (`packaging/entitlements.plist`), firma el `.dmg`, lo notariza con Apple y le «grapa» el resultado. En un Mac propio, `build_mac.sh` hace lo mismo con `FILESYNC_CODESIGN_IDENTITY` y las variables `APPLE_*`.

No distribuyas ni subas a git: `.env`, `desktop_runtime_config.json` ni `desktop_runtime_config.local.json`. Al distribuir, incluye `THIRD_PARTY_NOTICES.md`, con las licencias de Tesseract y otras.

## Licencias

Flujo de compra: la app abre el link de pago de **Wompi** de la licencia elegida. Wompi avisa a un escenario de **Make**, que verifica la firma del evento, genera un **código de activación aleatorio**, guarda solo su hash y lo envía por correo. El cliente pega el código en «Verificar licencia». La app lo canjea en otro webhook de Make, que registra el equipo que lo usa y devuelve la licencia **firmada**, y la app verifica esa firma. **Un código sirve en hasta 3 equipos.** Cada pago nuevo del mismo correo suma 30 días (o 365 si es anual) a los que queden, sin código nuevo. Si el cliente pierde el código, «Perdí mi código» se lo reenvía al correo de la compra.

| Licencia | Mensual (COP) | Anual (COP) | Funciones | Usos al mes |
| --- | --- | --- | --- | --- |
| Básica | $18.900 | $189.000 | Organización por categoría y por fecha, detección de recibos, extractor de facturas y modo oscuro | 3 |
| Pro | $33.900 | $339.000 | Todo lo de Básica + duplicados con cuarentena, filtro por tipo de archivo y deshacer | 10 |
| Premium | $59.900 | $599.000 | Todo lo de Pro + vigilar una carpeta + soporte prioritario directo | Ilimitados |

Un uso es una organización completa o un lote de facturas procesado. Analizar un directorio y deshacer no gastan usos.

**Demo única:** quien no tiene licencia puede probar todas las funciones una vez por equipo, durante 24 horas, hasta 50 archivos y 3 facturas. Lo que se acabe primero. Make registra cada equipo, así que borrar los datos locales no da otra demo. La app guarda una copia del estado en el registro de Windows y detecta si se atrasa el reloj.

Desde la versión 3.3 la app guarda junto a la licencia la respuesta firmada del servidor y la vuelve a comprobar en cada arranque: editar el archivo de licencia o copiarlo a otro equipo la invalida hasta consultar al servidor, y atrasar el reloj más de 24 horas también. El código del correo ya no se guarda en disco. La app también sabe verificar firmas **RSA**, con las que el ejecutable no contiene nada que sirva para fabricar una licencia; activarlas es opcional y gratuito (ver `docs/LICENCIAS_RSA.md`). Ninguna de estas protecciones impide que alguien modifique el propio ejecutable.

## Datos locales

- Windows: `%APPDATA%\FileSync Pro`. La licencia va cifrada con DPAPI.
- macOS: `~/Library/Application Support/FileSync Pro`. El archivo de licencia queda con permisos solo para el usuario.

Ahí están la licencia, `preferencias.json` (modo oscuro, purga automática y aviso de versión), `reglas.json` (reglas propias), la cuarentena de duplicados (`duplicate_quarantine/<fecha>`), el registro para reanudar o deshacer organizaciones y `historial_organizaciones/` (las 5 últimas).

## Detalles técnicos destacados

- **De un .exe de 131 MB a uno estimado en 25-45 MB.** PyInstaller copiaba dos veces las DLL de Tesseract y el 95 % de `libtesseract` era información de depuración. `tools/slim_tesseract_win.py` lee las tablas de importación de los PE, borra las DLL que el motor nunca carga y quita las secciones de depuración. La carpeta de Tesseract pasó de 174 MB a 28 MB y lee igual.
- **Mac sin Homebrew.** `tools/bundle_tesseract_mac.py` sigue las dependencias con `otool`, reescribe las rutas con `install_name_tool` y firma cada binario.
- **Licencias estables en Mac.** El identificador del equipo usa el UUID de hardware (`IOPlatformUUID`), porque el nombre de red y la MAC cambian con el Wi-Fi.
- **Pruebas sin interfaz** de la app real con Xvfb, y pruebas de las herramientas de empaquetado con binarios PE sintéticos y un macOS simulado, que corren en cualquier sistema.

## Autor

**Santiago Cuervo Aldana**.

---

© 2026 S.C.A Solutions. Todos los derechos reservados. Software con licencia comercial: el código se publica para consulta; queda prohibida su copia, distribución o modificación sin autorización expresa del autor.
