"""FileSync Pro - Aplicación de escritorio (Tkinter).

Este es el archivo principal de la app: contiene TODO lo que ve y usa el
usuario final. Es un archivo grande, así que aquí va un mapa rápido de qué
hace cada parte (buscar la clase/función por nombre para ir directo):

- Funciones al inicio del archivo (load_dotenv_file, load_runtime_config...):
  cargan la configuración antes de que arranque cualquier otra cosa (URL del
  webhook de canje de Make, secreto de firma, links de pago de Wompi...).
  Desde el código fuente se leen `.env`, `desktop_runtime_config.json` y
  `desktop_runtime_config.local.json`; dentro del ejecutable (.exe/.app) SOLO
  la configuración embebida al compilar (ver `load_embedded_config_only`).
- Constantes (`PLAN_FEATURES`, `PLAN_PRICING_COP`, `DEMO_*`, `TEMA_CLARO`,
  `TEMA_OSCURO`, `CUARENTENA_DIAS_MAX`...): qué incluye cada plan, precios
  que se muestran, límites de la demo y colores de la interfaz.
- `ModernOrganizadorArchivos`: la lógica "pura" de organizar archivos
  (decidir la categoría de cada archivo, calcular su hash para detectar
  duplicados, elegir la carpeta de destino por fecha, etc.). No dibuja nada
  en pantalla, solo trabaja con rutas de archivos.
- `InvoiceExtractor`: lee facturas (imágenes o PDF) y trata de extraer datos
  como proveedor, número de factura, fecha, NIT/RUT, correo y total, usando
  OCR (pytesseract) y/o texto de PDF (pypdf).
- `LicenseManager`: guarda en disco (cifrado en Windows) el estado de la
  licencia del usuario en este equipo: si está activada, el plan contratado,
  cuándo vence, cuántos usos lleva este mes y el estado de la demo única
  (24 horas, 50 archivos y 3 facturas, una sola vez por equipo).
- `ProcessRecoveryManager`: permite que, si la app se cierra a mitad de una
  organización de archivos, la próxima vez se pueda continuar donde quedó
  (guarda un "manifiesto" y un "diario" de lo ya procesado).
- `MakeCodeLicenseClient`: el cliente de licencias que usa la app hoy. El
  cliente escribe su correo y el código de activación que le llegó tras
  pagar en Wompi; el código se canjea contra un webhook de Make, que lo
  liga hasta a 3 equipos y responde con una firma que la app verifica.
  El mismo webhook registra la demo única de cada equipo (`request_demo`).
- `ModernOrganizadorGUI`: la ventana principal (hereda de `tk.Tk`). Aquí
  vive toda la interfaz: botones, paneles, modo oscuro, el tutorial guiado,
  el flujo de compra/activación de licencia, la demo, la cuarentena de
  duplicados, "Deshacer", y el hilo en segundo plano que organiza los
  archivos mientras la interfaz sigue respondiendo.
- `ocr_selftest()`: diagnóstico del OCR sin abrir la ventana
  (`--ocr-selftest`).
- `main()`: punto de entrada; crea la ventana principal y arranca el bucle
  de eventos de Tkinter.

La app corre en Windows y en macOS. Todo lo que depende del sistema
operativo (tipografías, carpeta de datos, recorrido de carpetas en Mac,
identificador del equipo, Tesseract) vive en `filesync_core/platform_compat.py`,
y las operaciones de archivos con validación de rutas (escritura atómica,
cuarentena, borrado seguro) en `filesync_core/safety.py`.
"""

import ctypes
import datetime as dt
import hashlib
import hmac
import json
import os
import platform
import queue
import re
import shutil
import threading
import sys
import time
import uuid
import webbrowser
import base64
from pathlib import Path
from tkinter import filedialog, scrolledtext
import tkinter as tk
from tkinter import ttk
from urllib import error, request

from filesync_core.platform_compat import (
    FONT_MONO,
    FONT_UI,
    IS_MAC,
    IS_WINDOWS,
    MAC_SCROLL_UNIT_PX,
    contains_only_ds_store,
    find_bundled_tesseract,
    find_tesseract_cmd,
    is_inside_macos_package,
    mac_hardware_uuid,
    walk_files,
)
# Clases y datos que antes vivían en este archivo; se reexportan aquí para que
# todo el código y las pruebas que los importan desde `Organizador` sigan igual.
from filesync_core.almacenamiento import APP_NAME, LOGGER, get_app_storage_dir
from filesync_core.extractor_facturas import InvoiceExtractor
from filesync_core.organizador import MONTH_FOLDER_NAMES, ModernOrganizadorArchivos  # noqa: F401
from filesync_core.recuperacion import (  # noqa: F401 - reexportados
    PROCESS_JOURNAL_PREFIX,
    PROCESS_MANIFEST_PREFIX,
    PROCESS_STATE_FILE,
    ProcessRecoveryManager,
)
from filesync_ui.dialogos import DialogosTema
from filesync_ui.tema import TEMA_CLARO, TEMA_OSCURO, _fs, aplicar_barra_titulo
from filesync_ui.widgets import TooltipCelda
from filesync_core.facturas import nit_status, write_csv, write_xlsx
from filesync_core.journal import undo_entries
from filesync_core.rsa_verify import InvalidPublicKey, load_public_key_pem, verify_pkcs1_sha256
from filesync_core.safety import (
    PathSafetyError,
    atomic_write_bytes,
    canonical,
    is_within,
    protected_folder_reason,
    purge_quarantine,
    quarantine_file,
    quarantine_summary,
    validate_source_destination,
)

try:
    from PIL import ExifTags, Image, ImageTk, UnidentifiedImageError
except ImportError:
    ExifTags = None
    Image = None
    ImageTk = None
    UnidentifiedImageError = OSError

try:
    import pytesseract
except ImportError:
    pytesseract = None

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


DESKTOP_RUNTIME_CONFIG_NAME = "desktop_runtime_config.json"
DESKTOP_RUNTIME_CONFIG_OVERRIDE_NAME = "desktop_runtime_config.local.json"
ICON_ASSET_DIR = "assets"
ICON_PNG_NAME = "icono.png"
ICON_PNG_VARIANTS = ("icono_16.png", "icono_32.png", "icono_48.png", ICON_PNG_NAME)
ICON_ICO_NAME = "icono.ico"
ICON_HEADER_NAME = "icono_56.png"
LOGO_MARCA_FOOTER_NAME = "logo_marca_28.png"


def load_dotenv_file(path: str = ".env"):
    """Lee un archivo `.env` (líneas `CLAVE=valor`) y carga cada valor en
    las variables de entorno del proceso, sin pisar las que ya existan
    (`setdefault`). Ignora líneas vacías o que empiezan con `#`."""
    env_path = Path(path)
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def load_runtime_config_file(path: Path, override_existing: bool = False):
    """Carga un archivo JSON de configuración (por ejemplo
    `desktop_runtime_config.json`) y vuelca sus claves como variables de
    entorno. Si un valor es un objeto/dict, se guarda como texto JSON (por
    ejemplo, el mapa de links de pago por plan). `override_existing`
    controla si debe pisar variables que ya estén definidas (se usa en
    `True` para el archivo `.local.json`, que tiene prioridad)."""
    if not path.exists():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(payload, dict):
        return

    for key, value in payload.items():
        normalized_key = str(key).strip()
        if not normalized_key:
            continue
        if isinstance(value, dict):
            serialized = json.dumps(value, ensure_ascii=False)
            if override_existing:
                os.environ[normalized_key] = serialized
            else:
                os.environ.setdefault(normalized_key, serialized)
            continue
        elif value is not None:
            serialized = str(value).strip()
            if override_existing:
                os.environ[normalized_key] = serialized
            else:
                os.environ.setdefault(normalized_key, serialized)


def load_runtime_config():
    """Busca y carga la configuración del ejecutable en varias ubicaciones
    posibles (carpeta temporal de PyInstaller, carpeta actual, junto al
    script, junto al .exe), en ese orden, sin duplicar rutas ya vistas.
    Al final también busca `desktop_runtime_config.local.json`, que sí
    puede sobrescribir valores (por ejemplo `FILESYNC_PRO_DEV_HOSTNAMES` para
    el modo desarrollador en el PC de quien programa; no se sube a git).

    Solo se usa al ejecutar desde el código fuente: dentro del ejecutable se
    llama a `load_embedded_config_only` en su lugar."""
    candidates = []
    if getattr(sys, "_MEIPASS", None):
        candidates.append(Path(sys._MEIPASS) / DESKTOP_RUNTIME_CONFIG_NAME)

    candidates.extend(
        [
            Path.cwd() / DESKTOP_RUNTIME_CONFIG_NAME,
            Path(__file__).resolve().with_name(DESKTOP_RUNTIME_CONFIG_NAME),
        ]
    )
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / DESKTOP_RUNTIME_CONFIG_NAME)

    seen = set()
    for candidate in candidates:
        normalized = str(candidate.resolve()).lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        load_runtime_config_file(candidate)

    override_candidates = [
        Path.cwd() / DESKTOP_RUNTIME_CONFIG_OVERRIDE_NAME,
        Path(__file__).resolve().with_name(DESKTOP_RUNTIME_CONFIG_OVERRIDE_NAME),
    ]
    if getattr(sys, "frozen", False):
        override_candidates.append(Path(sys.executable).resolve().parent / DESKTOP_RUNTIME_CONFIG_OVERRIDE_NAME)

    seen.clear()
    for candidate in override_candidates:
        normalized = str(candidate.resolve()).lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        load_runtime_config_file(candidate, override_existing=True)


# Prefijos de las variables que controlan licencias, pagos y modo desarrollador.
CONFIG_ENV_PREFIXES = ("FILESYNC_PRO_", "WOMPI_")


def load_embedded_config_only():
    """En el ejecutable (.exe / .app) solo cuenta la configuración embebida por
    `build.ps1`/`build_mac.sh`. Se descartan las variables de entorno con estos
    prefijos y no se leen `.env` ni JSON sueltos: así nadie puede activar el modo
    desarrollador ni cambiar la URL o el secreto de licencias desde afuera."""
    for key in list(os.environ):
        if key.upper().startswith(CONFIG_ENV_PREFIXES):
            del os.environ[key]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        load_runtime_config_file(Path(meipass) / DESKTOP_RUNTIME_CONFIG_NAME, override_existing=True)


IS_FROZEN = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    load_embedded_config_only()
else:
    load_runtime_config()  # Se ejecuta apenas se importa el módulo, antes de leer las constantes de abajo.


def load_local_env():
    """Igual que `load_runtime_config`, pero para el archivo `.env`
    clásico (variable=valor por línea), buscándolo en las mismas
    ubicaciones típicas de una app empaquetada con PyInstaller."""
    candidates = [
        Path.cwd() / ".env",
        Path(__file__).resolve().with_name(".env"),
    ]
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / ".env")

    seen = set()
    for candidate in candidates:
        normalized = str(candidate.resolve()).lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        load_dotenv_file(candidate)


if not IS_FROZEN:
    load_local_env()  # El .env solo se usa al ejecutar desde el código fuente.


def resolve_app_resource(*relative_parts: str):
    """Encuentra un recurso empaquetado con la app (por ejemplo un ícono en
    `assets/`) probando varias carpetas base posibles, y devuelve la
    primera ruta que realmente existe (o `None` si no se encuentra en
    ninguna)."""
    roots = []
    if getattr(sys, "_MEIPASS", None):
        roots.append(Path(sys._MEIPASS))
    roots.extend(
        [
            Path.cwd(),
            Path(__file__).resolve().parent,
        ]
    )
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)

    seen = set()
    for root in roots:
        normalized = str(root.resolve()).lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        candidate = root.joinpath(*relative_parts)
        if candidate.exists():
            return candidate
    return None


def configure_ocr():
    """Le indica a `pytesseract` qué Tesseract usar y devuelve la ruta elegida
    (o `None` si se deja el del sistema).

    Orden: 1) el Tesseract EMPAQUETADO dentro de la app (carpeta `tesseract/`
    en el .exe/.app, o `vendor/tesseract/` al correr desde el código), con sus
    idiomas (`tessdata`), para que el OCR funcione en un PC que no lo tenga
    instalado; 2) en macOS, el de Homebrew/MacPorts (una app abierta desde
    Finder no ve el PATH); 3) el que esté en el PATH del sistema.
    """
    if pytesseract is None:
        return None
    bundled = find_bundled_tesseract(resolve_app_resource)
    if bundled is not None:
        comando, tessdata = bundled
        pytesseract.pytesseract.tesseract_cmd = comando
        if tessdata:
            # Se fuerza (no `setdefault`): un TESSDATA_PREFIX del sistema apuntaría
            # a idiomas de otra versión de Tesseract.
            os.environ["TESSDATA_PREFIX"] = tessdata
        return comando
    comando = find_tesseract_cmd()
    if comando:
        pytesseract.pytesseract.tesseract_cmd = comando
    return comando


configure_ocr()  # Al importar el módulo, antes de que cualquier pantalla use el OCR.


def ocr_selftest(report_path: str | None = None) -> int:
    """Diagnóstico del OCR, sin abrir la ventana: `FileSync Pro --ocr-selftest [archivo]`.

    Comprueba qué Tesseract usa la app, que arranca, que tiene los idiomas `spa` y `eng`
    y que lee una imagen de prueba. Escribe el informe en `archivo` (útil en el .exe de
    Windows, que no tiene consola) y en la salida estándar si existe. Devuelve 0 si todo
    está bien. Sirve para comprobar en otro equipo que el OCR empaquetado funciona.
    """
    lines = []
    ok = False
    try:
        if pytesseract is None or Image is None:
            raise RuntimeError("pytesseract o Pillow no están disponibles en este build")
        from PIL import ImageDraw, ImageFont

        lines.append(f"tesseract_cmd={pytesseract.pytesseract.tesseract_cmd}")
        lines.append(f"TESSDATA_PREFIX={os.environ.get('TESSDATA_PREFIX', '')}")
        lines.append(f"version={pytesseract.get_tesseract_version()}")
        idiomas = sorted(pytesseract.get_languages(config=""))
        lines.append("idiomas=" + ",".join(idiomas))
        faltan = [idioma for idioma in ("spa", "eng") if idioma not in idiomas]
        if faltan:
            raise RuntimeError("faltan los idiomas: " + ", ".join(faltan))
        imagen = Image.new("RGB", (900, 140), "white")
        ImageDraw.Draw(imagen).text((30, 30), "FACTURA 12345", fill="black", font=ImageFont.load_default(size=56))
        texto = pytesseract.image_to_string(imagen, lang="spa+eng")
        lines.append(f"lectura={texto.strip()!r}")
        ok = "12345" in "".join(caracter for caracter in texto if caracter.isdigit())
    except Exception as exc:  # noqa: BLE001 - es un diagnóstico: cualquier fallo se informa, no se propaga
        lines.append(f"error={exc}")
    lines.append("resultado=" + ("OK" if ok else "FALLO"))
    informe = "\n".join(lines)
    if report_path:
        try:
            Path(report_path).write_text(informe + "\n", encoding="utf-8")
        except OSError:
            pass
    if sys.stdout is not None:
        print(informe)
    return 0 if ok else 1


def load_json_object_env(name: str):
    """Lee una variable de entorno que contiene un JSON con forma de
    objeto (por ejemplo `WOMPI_SUBSCRIPTION_LINK_MAP`) y la convierte en un
    diccionario normal de Python, con las claves en minúscula. Si el valor
    no está definido, no es JSON válido, o no es un objeto, devuelve un
    diccionario vacío en vez de lanzar un error."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key).strip().lower(): str(value).strip() for key, value in data.items() if str(value).strip()}


# --- Constantes globales de la app (nombre, planes, precios, regex, etc.) ---

APP_VERSION = "3.3.0"
# Publicaciones de la app (para el aviso de versión nueva). La API pública de
# GitHub permite 60 consultas por hora sin cuenta; la app consulta una vez al día.
GITHUB_REPO = "Camperillo30/FileSync-Pro"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=5"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
APP_AUTHOR = "S.C.A Soutions"
# Por encima de esta cantidad de archivos, la confirmación pide revisar el
# origen con un aviso destacado (una carpeta equivocada se nota antes).
UMBRAL_CORRIDA_GRANDE = 5000
APP_ID = "miempresa.filesyncpro.desktop"
# Los duplicados enviados a cuarentena que llevan MÁS de estos días se borran
# solos al abrir la app (si la casilla de borrado automático está activa).
CUARENTENA_DIAS_MAX = 30


def obtener_aviso_derechos() -> str:
    """Texto de copyright que se muestra en el pie de la ventana, con el
    año actual calculado en cada arranque para que nunca quede desfasado."""
    anio = dt.datetime.now().year
    return (
        f"© {anio} {APP_AUTHOR} - {APP_NAME}. Todos los derechos reservados. "
        "Software con licencia comercial: queda prohibida su copia, distribución "
        "o modificación sin autorización expresa del autor."
    )


# Licencias por código de activación (Make): URL del webhook de canje y secreto con el que Make firma
# cada respuesta. Ambos viajan en desktop_runtime_config.json (lo genera build.ps1 desde el .env).
LICENSE_REDEEM_URL = os.getenv("FILESYNC_PRO_LICENSE_REDEEM_URL", "").strip()
LICENSE_SIGNING_SECRET = os.getenv("FILESYNC_PRO_LICENSE_SIGNING_SECRET", "").strip()
# Clave PÚBLICA del servidor de firmas RSA (opcional; ver docs/LICENCIAS_RSA.md).
# En el .env se escribe en una sola línea con "\n" donde van los saltos.
LICENSE_PUBLIC_KEY = os.getenv("FILESYNC_PRO_LICENSE_PUBLIC_KEY", "").replace("\\n", "\n").strip()
DEFAULT_PLAN_CODE = "basica"
DEFAULT_SUBSCRIPTION_PLAN_CODE = os.getenv("FILESYNC_PRO_DEFAULT_PLAN_CODE", DEFAULT_PLAN_CODE).strip().lower() or DEFAULT_PLAN_CODE
# Modo desarrollador: SOLO al ejecutar desde el código fuente (nunca en el .exe/.app).
# Se activa con FILESYNC_PRO_DEV_MODE=1 o poniendo el nombre de tu equipo en
# FILESYNC_PRO_DEV_HOSTNAMES (separados por coma) dentro del .env.
DEV_MODE_ENABLED = (not IS_FROZEN) and os.getenv("FILESYNC_PRO_DEV_MODE", "").strip().lower() in {
    "1", "true", "yes", "on",
}
DEVELOPER_HOSTNAMES = frozenset(
    name.strip().lower()
    for name in ("" if IS_FROZEN else os.getenv("FILESYNC_PRO_DEV_HOSTNAMES", "")).split(",")
    if name.strip()
)
# Ejecutable de desarrollador (`build.ps1 -Dev`): lleva embebida la huella de los equipos
# autorizados y solo da acceso en esos equipos. En el ejecutable normal está vacía, y en el
# ejecutable esta variable solo puede venir de la configuración embebida (ver
# `load_embedded_config_only`).
DEVELOPER_DEVICE_HASHES = frozenset(
    value.strip().lower()
    for value in (os.getenv("FILESYNC_PRO_DEV_DEVICE_HASHES", "") if IS_FROZEN else "").split(",")
    if value.strip()
)
# Cada plan puede tener un link mensual y/o anual. La clave compuesta es "<plan>_<frecuencia>".
DEFAULT_SUBSCRIPTION_LINK_MAP = {}
SUBSCRIPTION_LINK_MAP = {**DEFAULT_SUBSCRIPTION_LINK_MAP, **load_json_object_env("WOMPI_SUBSCRIPTION_LINK_MAP")}
# Precios de referencia solo para mostrar en pantalla (no se cobran desde aquí; el cobro real lo define Wompi).
PLAN_PRICING_COP = {
    "basica": {"mensual": 18900},
    "pro": {"mensual": 33900},
    "premium": {"mensual": 59900},
}
# --- Demo única (para quien todavía no tiene licencia) ---
# Desbloquea todas las funciones (como Premium) UNA sola vez por equipo, durante 24 horas
# y con un tope de archivos organizados y de facturas extraídas. Solo cuenta lo que salió bien: los
# duplicados, los errores y las facturas que no se pudieron leer no gastan la demo.
# Make registra el equipo al empezar (ver `MakeCodeLicenseClient.request_demo`), así que
# borrar los datos de la app o reinstalarla no da una demo nueva.
DEMO_ARCHIVOS = 50
DEMO_FACTURAS = 3
# La demo dura 24 horas desde que se empieza; pasado ese tiempo termina aunque queden
# archivos o facturas por usar.
DEMO_DURACION_HORAS = 24
# Una factura solo cuenta como "extraída" si se encontró al menos este % de los campos
# importantes (3 de 7). Así una foto borrosa o un PDF escaneado ilegible no gasta la demo.
DEMO_MIN_CONFIANZA = 40
# Para probar la demo en el equipo de desarrollo (que entra solo en "modo desarrollador"):
# con FILESYNC_PRO_SIMULATE_CUSTOMER=1 la app se comporta como en el equipo de un cliente.
SIMULATE_CUSTOMER = os.getenv("FILESYNC_PRO_SIMULATE_CUSTOMER", "").strip().lower() in {"1", "true", "yes", "on"}
EMAIL_REGEX = re.compile(r"^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$", re.IGNORECASE)
# Dominios de correo mal escritos comunes -> su corrección, para sugerirle
# al usuario "¿quisiste decir gmail.com?" en vez de solo rechazar el correo.
COMMON_EMAIL_DOMAIN_FIXES = {
    "gmal.com": "gmail.com",
    "gmail.con": "gmail.com",
    "gmai.com": "gmail.com",
    "gmial.com": "gmail.com",
    "hotnail.com": "hotmail.com",
    "hotmai.com": "hotmail.com",
    "hotmail.con": "hotmail.com",
    "outlok.com": "outlook.com",
    "outlook.con": "outlook.com",
    "yaho.com": "yahoo.com",
    "yahoo.con": "yahoo.com",
}
# Qué puede hacer cada plan: quitar duplicados, mover archivos, filtrar por
# tipo, cuántos usos mensuales tiene (None = ilimitado) y si puede deshacer
# la última organización. `ModernOrganizadorGUI._aplicar_restricciones_plan`
# usa este diccionario para habilitar/deshabilitar controles en la interfaz.
PLAN_FEATURES = {
    "basica": {
        "remove_duplicates": False,
        "move_files": True,
        "type_filter": False,
        "monthly_use_limit": 3,
        "undo_organization": False,
        "watch_folder": False,
    },
    "pro": {
        "remove_duplicates": True,
        "move_files": True,
        "type_filter": True,
        "monthly_use_limit": 10,
        "undo_organization": True,
        "watch_folder": False,
    },
    "premium": {
        "remove_duplicates": True,
        "move_files": True,
        "type_filter": True,
        "monthly_use_limit": None,
        "undo_organization": True,
        # Organizar sola una carpeta vigilada: solo con usos ilimitados.
        "watch_folder": True,
    },
}
# Acceso "sin restricciones": lo que se desbloquea en modo desarrollador
# (ver `LicenseManager.is_developer_access_enabled`).
FULL_FEATURE_ACCESS = {
    "remove_duplicates": True,
    "move_files": True,
    "type_filter": True,
    "monthly_use_limit": None,
    "undo_organization": True,
    "watch_folder": True,
}




if IS_WINDOWS:
    try:
        # En Windows, esto hace que la app tenga su propio ícono en la barra de
        # tareas en vez de agruparse bajo el ícono genérico de Python.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


# --- Diálogos propios con la paleta de la app -------------------------------------------
# Los cuadros nativos de Tkinter (`messagebox`, `simpledialog`) no siguen la paleta de la app
# y algunos traen los botones en inglés ("OK", "Cancel"). `DialogosTema` los reemplaza con
# la misma interfaz (`showinfo`, `showwarning`, `showerror`, `askyesno`, `askstring`), pero
# dibujados con ttk y los colores del tema activo (claro u oscuro), y siempre en español.
# Los selectores de archivos/carpetas (`filedialog`) siguen siendo los del sistema operativo,
# que en Windows y macOS ya salen en el idioma del sistema.







class LicensingError(Exception):
    """Error genérico para problemas relacionados con la licencia (activación,
    validación, límites de uso, etc.)."""




def _archivo_preferencias():
    """Ruta del archivo donde se guardan preferencias de interfaz (por
    ahora, solo si el modo oscuro está activado). Es un JSON aparte de
    `license.json` porque no tiene nada de sensible y no necesita cifrado."""
    return get_app_storage_dir() / "preferencias.json"


def cargar_preferencias():
    """Lee las preferencias de interfaz guardadas en disco. Si el archivo
    no existe o está dañado, devuelve un diccionario vacío (se usan los
    valores por defecto) en vez de fallar."""
    try:
        with open(_archivo_preferencias(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def guardar_preferencias(data):
    """Guarda el diccionario de preferencias en disco. Si falla (permisos,
    disco lleno...), no interrumpe la app: la preferencia simplemente no
    persiste hasta la próxima vez que se logre guardar."""
    try:
        with open(_archivo_preferencias(), "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
    except Exception:
        pass






class LicenseManager:
    """Gestiona la licencia local, guardada en `license.json` dentro de la
    carpeta de datos de la app (ver `get_app_storage_dir`).

    Guarda cosas como: si hay una licencia activa, a qué correo y plan
    corresponde, cuándo vence la suscripción, y cuántos usos mensuales
    lleva consumidos (para los planes con límite). En Windows, el archivo
    se cifra con la API DPAPI de Windows (`CryptProtectData`), que solo el
    mismo usuario/equipo puede descifrar; así el archivo no sirve si se
    copia a otro computador (ver `_invalidate_copied_state`). En macOS no
    existe DPAPI: el archivo se guarda sin cifrar (solo legible por el
    usuario, permisos 0600) y la copia a otro Mac se detecta igualmente con
    `get_device_id`.
    """

    # Dónde se guarda la COPIA de respaldo del estado de la demo (además de license.json).
    # Si alguien borra la carpeta de datos de la app, la copia del registro de Windows
    # recuerda que la demo ya se usó (y viceversa). En macOS es un archivo oculto aparte.
    DEMO_MIRROR_REG_KEY = r"Software\S.C.A Solutions\FileSync Pro"
    DEMO_MIRROR_REG_VALUE = "ui_cache"
    DEMO_STATUS_ORDER = {"none": 0, "active": 1, "exhausted": 2}

    def __init__(self):
        base_dir = get_app_storage_dir()
        self.license_file = base_dir / "license.json"
        # La organización corre en otro hilo y descuenta archivos de la demo mientras la
        # ventana puede estar guardando la licencia: este candado evita que se pisen.
        self._lock = threading.RLock()
        self.state = self._load_state()

    @staticmethod
    def _encrypt_local_state(payload: bytes) -> bytes:
        """Cifra los bytes del estado de licencia usando DPAPI de Windows
        (atada al usuario de Windows actual). Fuera de Windows, o si algo
        falla, se guarda el contenido sin cifrar en vez de fallar."""
        if os.name != "nt":
            return payload
        try:
            from ctypes import wintypes

            class DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buffer = ctypes.create_string_buffer(payload)
            blob_in = DATA_BLOB(len(payload), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
            blob_out = DATA_BLOB()
            if not crypt32.CryptProtectData(
                ctypes.byref(blob_in),
                APP_NAME,
                None,
                None,
                None,
                0x01,
                ctypes.byref(blob_out),
            ):
                return payload
            try:
                encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            finally:
                kernel32.LocalFree(blob_out.pbData)
            wrapper = {"__protected__": True, "encoding": "base64", "data": base64.b64encode(encrypted).decode("ascii")}
            return json.dumps(wrapper, indent=2).encode("utf-8")
        except Exception:
            return payload

    @staticmethod
    def _decrypt_local_state(payload: bytes) -> bytes:
        """Inverso de `_encrypt_local_state`: si el contenido está marcado
        como protegido (`__protected__`), lo descifra con DPAPI; si no,
        asume que ya es JSON en texto plano (compatibilidad con archivos
        antiguos o de otros sistemas operativos) y lo devuelve tal cual."""
        try:
            decoded = json.loads(payload.decode("utf-8"))
            if not (isinstance(decoded, dict) and decoded.get("__protected__") and decoded.get("data")):
                return payload
            if os.name != "nt":
                return payload
            from ctypes import wintypes

            class DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

            encrypted = base64.b64decode(decoded["data"])
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buffer = ctypes.create_string_buffer(encrypted)
            blob_in = DATA_BLOB(len(encrypted), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
            blob_out = DATA_BLOB()
            if not crypt32.CryptUnprotectData(
                ctypes.byref(blob_in),
                None,
                None,
                None,
                None,
                0x01,
                ctypes.byref(blob_out),
            ):
                return payload
            try:
                return ctypes.string_at(blob_out.pbData, blob_out.cbData)
            finally:
                kernel32.LocalFree(blob_out.pbData)
        except Exception:
            return payload

    def _invalidate_copied_state(self, state):
        """Si el archivo de licencia fue copiado desde otro equipo (el
        `device_id` guardado no coincide con el de este equipo), se
        invalida la licencia: no tendría sentido que copiar un archivo
        activara la app en un computador distinto al que la compró."""
        stored_device_id = state.get("device_id", "")
        current_device_id = self.get_device_id()
        if stored_device_id and stored_device_id != current_device_id:
            state.update(
                {
                    "license_key": "",
                    "email": "",
                    "status": "inactive",
                    "subscription_status": "inactive",
                    "subscription_expires_at": "",
                    "subscription_warning_7_for": "",
                    "subscription_warning_3_for": "",
                    "device_id": current_device_id,
                    # La demo de otro equipo tampoco sirve aquí (este equipo se consulta en Make).
                    "demo": self._demo_vacia(),
                }
            )
        elif not stored_device_id:
            state["device_id"] = current_device_id
        return state

    def _load_state(self):
        """Lee (y descifra) el estado de licencia guardado en disco. Si no
        existe o está corrupto, crea un estado nuevo "inactivo". Los
        `setdefault` permiten que, si se actualiza la app y se agregan
        campos nuevos, un archivo de licencia viejo se complete con
        valores por defecto en vez de fallar."""
        if self.license_file.exists():
            try:
                raw = self.license_file.read_bytes()
                state = json.loads(self._decrypt_local_state(raw).decode("utf-8"))
                state.setdefault("subscription_id", "")
                state.setdefault("subscription_email", "")
                state.setdefault("subscription_plan_code", "")
                state.setdefault("subscription_status", "inactive")
                state.setdefault("subscription_expires_at", "")
                state.setdefault("subscription_warning_7_for", "")
                state.setdefault("subscription_warning_3_for", "")
                state.setdefault("monthly_usage", {})
                state.setdefault("monthly_uses", {})
                state.setdefault("demo", self._demo_vacia())
                state = self._invalidate_copied_state(state)
                state["demo"] = self._combinar_demo(state.get("demo"), self._leer_respaldo_demo())
                self._save_state(state)
                return state
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                pass
        state = {
            "installed_at": dt.datetime.now(dt.UTC).replace(tzinfo=None).isoformat(),
            "license_key": "",
            "email": "",
            "status": "inactive",
            "last_validation": "",
            "device_id": self.get_device_id(),
            "subscription_id": "",
            "subscription_email": "",
            "subscription_plan_code": "",
            "subscription_status": "inactive",
            "subscription_expires_at": "",
            "subscription_warning_7_for": "",
            "subscription_warning_3_for": "",
            "monthly_usage": {},
            "monthly_uses": {},
            # Aunque license.json no exista (app recién instalada o carpeta borrada),
            # la copia de respaldo puede recordar una demo ya usada en este equipo.
            "demo": self._combinar_demo(self._demo_vacia(), self._leer_respaldo_demo()),
        }
        self._save_state(state)
        return state

    def _save_state(self, state=None):
        """Guarda (cifrado y de forma atómica) el estado de licencia
        actual en disco, y la copia de respaldo del estado de la demo."""
        with self._lock:
            if state is not None:
                self.state = state
            payload = json.dumps(self.state, indent=2).encode("utf-8")
            atomic_write_bytes(self.license_file, self._encrypt_local_state(payload))
            demo = self.state.get("demo") or {}
            if demo.get("status", "none") != "none":
                self._guardar_respaldo_demo(demo)

    # --- Demo única ---------------------------------------------------------------

    @staticmethod
    def _demo_vacia():
        """Estado de una demo que nunca se ha usado (punto de partida de `_combinar_demo`)."""
        return {"status": "none", "files_used": 0, "invoices_used": 0, "started_at": "", "last_seen_at": ""}

    @classmethod
    def _combinar_demo(cls, *copias):
        """Une varias copias del estado de la demo quedándose siempre con la MÁS
        gastada (el estado más avanzado y los contadores más altos). Así, borrar o
        restaurar una sola de las copias nunca devuelve archivos o facturas."""
        resultado = cls._demo_vacia()
        for copia in copias:
            if not isinstance(copia, dict):
                continue
            status = str(copia.get("status", "none"))
            if cls.DEMO_STATUS_ORDER.get(status, 0) > cls.DEMO_STATUS_ORDER[resultado["status"]]:
                resultado["status"] = status
            for campo in ("files_used", "invoices_used"):
                try:
                    valor = int(copia.get(campo, 0) or 0)
                except (TypeError, ValueError):
                    valor = 0
                resultado[campo] = max(resultado[campo], valor)
            if copia.get("expired"):
                resultado["expired"] = True
            # La hora de inicio más antigua y la última hora vista más reciente: así
            # restaurar una copia vieja no alarga la demo.
            for campo, elegir in (("started_at", min), ("last_seen_at", max)):
                valor = str(copia.get(campo) or "")
                if valor:
                    resultado[campo] = elegir(resultado[campo], valor) if resultado[campo] else valor
        if resultado["status"] == "active" and (
            resultado["files_used"] >= DEMO_ARCHIVOS and resultado["invoices_used"] >= DEMO_FACTURAS
        ):
            resultado["status"] = "exhausted"
        return resultado

    def _ruta_respaldo_demo_mac(self):
        """En macOS la copia de respaldo de la demo va en este archivo oculto (no hay registro de Windows)."""
        return Path.home() / ".filesyncpro_ui"

    def _leer_respaldo_demo(self):
        """Lee la copia de respaldo de la demo (registro de Windows o archivo oculto).
        Si no existe o no se puede leer, devuelve `None`."""
        try:
            if os.name == "nt":
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.DEMO_MIRROR_REG_KEY) as key:
                    raw, _tipo = winreg.QueryValueEx(key, self.DEMO_MIRROR_REG_VALUE)
                raw = bytes(raw)
            else:
                ruta = self._ruta_respaldo_demo_mac()
                if not ruta.exists():
                    return None
                raw = ruta.read_bytes()
            data = json.loads(self._decrypt_local_state(raw).decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict) or data.get("device_id") != self.get_device_id():
            return None
        return data.get("demo")

    def _guardar_respaldo_demo(self, demo):
        """Escribe la copia de respaldo de la demo. Si falla, no pasa nada: la demo
        sigue registrada en Make, que es lo que de verdad impide repetirla."""
        try:
            payload = json.dumps({"device_id": self.get_device_id(), "demo": demo}).encode("utf-8")
            data = self._encrypt_local_state(payload)
            if os.name == "nt":
                import winreg

                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.DEMO_MIRROR_REG_KEY) as key:
                    winreg.SetValueEx(key, self.DEMO_MIRROR_REG_VALUE, 0, winreg.REG_BINARY, data)
            else:
                atomic_write_bytes(self._ruta_respaldo_demo_mac(), data)
        except Exception:  # noqa: BLE001 - el respaldo nunca debe romper la app
            LOGGER.warning("No se pudo guardar el respaldo de la demo.", exc_info=True)

    @staticmethod
    def get_demo_device_id():
        """Identificador del equipo para la demo. En Windows usa el `MachineGuid` de
        Windows, que no cambia al renombrar el equipo ni al cambiar de red (solo al
        reinstalar Windows); así cambiarle el nombre al PC no da una demo nueva. Si
        no se puede leer, usa el mismo identificador de las licencias."""
        guid = ""
        if os.name == "nt":
            try:
                import winreg

                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Cryptography",
                    0,
                    winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
                ) as key:
                    guid = str(winreg.QueryValueEx(key, "MachineGuid")[0]).strip()
            except OSError:
                guid = ""
        base = f"guid|{guid.lower()}" if guid else f"device|{LicenseManager.get_device_id()}"
        return hashlib.sha256(f"filesync-demo|{base}".encode("utf-8")).hexdigest()

    # Margen para no castigar pequeños ajustes del reloj (horario, sincronización).
    DEMO_RELOJ_TOLERANCIA = dt.timedelta(minutes=10)

    def _demo_vencida(self, demo, ahora):
        """True si ya pasaron `DEMO_DURACION_HORAS` desde que empezó la demo. Si el
        reloj del equipo se atrasó respecto a la última vez que la app lo vio (alguien
        lo devolvió para alargar la demo), también se da por vencida."""
        inicio = self._parse_datetime(demo.get("started_at", ""))
        if inicio is None:
            return True
        visto = self._parse_datetime(demo.get("last_seen_at", ""))
        if visto is not None and ahora < visto - self.DEMO_RELOJ_TOLERANCIA:
            return True
        return ahora >= inicio + dt.timedelta(hours=DEMO_DURACION_HORAS)

    def _revisar_vencimiento_demo(self):
        """Si la demo en curso ya venció, la da por terminada (y lo guarda). Si no,
        anota la hora actual como "última vista" para detectar relojes atrasados."""
        demo = self.state.get("demo") or self._demo_vacia()
        if demo.get("status") != "active":
            return demo
        ahora = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        if self._demo_vencida(demo, ahora):
            demo["status"] = "exhausted"
            demo["expired"] = True
            self.state["demo"] = demo
            self._save_state()
            return demo
        visto = self._parse_datetime(demo.get("last_seen_at", ""))
        if visto is None or ahora - visto >= dt.timedelta(minutes=5):
            demo["last_seen_at"] = ahora.isoformat()
            self.state["demo"] = demo
            self._save_state()
        return demo

    def demo_info(self):
        """Estado de la demo para mostrar en pantalla: `status` ("none" = nunca se
        usó, "active", "exhausted"), cuántos archivos/facturas quedan, cuánto tiempo
        le queda (`seconds_left`) y si terminó por tiempo (`expired`)."""
        with self._lock:
            demo = self._revisar_vencimiento_demo()
            files_used = int(demo.get("files_used", 0) or 0)
            invoices_used = int(demo.get("invoices_used", 0) or 0)
            inicio = self._parse_datetime(demo.get("started_at", ""))
            seconds_left = 0
            if demo.get("status") == "active" and inicio is not None:
                fin = inicio + dt.timedelta(hours=DEMO_DURACION_HORAS)
                seconds_left = max(int((fin - dt.datetime.now(dt.UTC).replace(tzinfo=None)).total_seconds()), 0)
            return {
                "status": demo.get("status", "none"),
                "files_left": max(DEMO_ARCHIVOS - files_used, 0),
                "invoices_left": max(DEMO_FACTURAS - invoices_used, 0),
                "seconds_left": seconds_left,
                "expired": bool(demo.get("expired")),
            }

    def has_paid_access(self):
        """True si hay licencia activa (o acceso de desarrollador): en ese caso la
        demo no aplica ni se muestra."""
        return self.is_feature_unlocked()

    def is_demo_active(self):
        """True si la demo está en curso (y no hay licencia que la reemplace)."""
        if self.has_paid_access():
            return False
        info = self.demo_info()
        return info["status"] == "active" and (info["files_left"] > 0 or info["invoices_left"] > 0)

    def demo_disponible(self):
        """True si este equipo nunca ha usado la demo (según lo guardado localmente;
        Make tiene la última palabra al pedirla)."""
        return not self.has_paid_access() and self.demo_info()["status"] == "none"

    def start_demo_local(self):
        """Marca la demo como iniciada (después de que Make la autorizó)."""
        with self._lock:
            ahora = dt.datetime.now(dt.UTC).replace(tzinfo=None).isoformat()
            self.state["demo"] = {
                "status": "active",
                "files_used": 0,
                "invoices_used": 0,
                "started_at": ahora,
                "last_seen_at": ahora,
            }
            self._save_state()

    def mark_demo_used(self):
        """Make dice que este equipo ya usó la demo: se marca como terminada."""
        with self._lock:
            demo = self.state.get("demo") or self._demo_vacia()
            demo["status"] = "exhausted"
            self.state["demo"] = demo
            self._save_state()

    def consume_demo(self, kind, cantidad=1):
        """Descuenta `cantidad` archivos (`kind="files"`) o facturas
        (`kind="invoices"`) de la demo y lo guarda de inmediato (si la app se cierra
        a mitad de camino, lo ya usado queda contado). Devuelve cuántos quedan."""
        campo, tope = ("files_used", DEMO_ARCHIVOS) if kind == "files" else ("invoices_used", DEMO_FACTURAS)
        with self._lock:
            demo = self.state.get("demo") or self._demo_vacia()
            demo[campo] = min(int(demo.get(campo, 0) or 0) + max(int(cantidad), 0), tope)
            if demo.get("files_used", 0) >= DEMO_ARCHIVOS and demo.get("invoices_used", 0) >= DEMO_FACTURAS:
                demo["status"] = "exhausted"
            self.state["demo"] = demo
            self._save_state()
            return tope - demo[campo]

    @staticmethod
    def get_device_id():
        """Identificador estable de este equipo, derivado del sistema
        operativo, el nombre de la máquina y la dirección MAC (`uuid.getnode`),
        reducido a un hash. Se manda a Make al canjear el código (Make liga
        cada código hasta a 3 equipos) y sirve para detectar si un archivo de
        licencia fue copiado de otro equipo. La demo y el ejecutable de
        desarrollador usan otro identificador (`get_demo_device_id`).

        En macOS se usa el UUID de hardware del Mac: `platform.node()` (el
        nombre de red) y la MAC (`uuid.getnode`) cambian según el Wi-Fi o la
        VPN, y eso invalidaría la licencia cada vez que el usuario cambie de
        red. En Windows la fórmula original no cambia (para no invalidar las
        licencias ya activadas)."""
        raw = f"{platform.system()}|{platform.node()}|{uuid.getnode()}"
        if IS_MAC:
            hardware_uuid = mac_hardware_uuid()
            if hardware_uuid:
                raw = f"{platform.system()}|{hardware_uuid}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def get_machine_name():
        """Nombre del equipo en la red (usado para detectar el modo
        desarrollador, ver `is_developer_access_enabled`)."""
        return (os.getenv("COMPUTERNAME") or platform.node() or "").strip()

    @staticmethod
    def _parse_datetime(value):
        """Convierte un texto ISO-8601 (posiblemente con "Z" al final) en
        un `datetime`, o `None` si está vacío o no es válido."""
        if not value:
            return None
        text = str(value).strip()
        if not text:
            return None
        try:
            return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None

    def is_developer_access_enabled(self):
        """Modo desarrollador (todas las funciones sin licencia).
        Desde el código fuente: `FILESYNC_PRO_DEV_MODE=1` o el nombre del equipo en
        `FILESYNC_PRO_DEV_HOSTNAMES`. En el ejecutable: solo el de desarrollador
        (`build.ps1 -Dev`) y solo en los equipos cuya huella lleva embebida."""
        if SIMULATE_CUSTOMER:
            return False
        if IS_FROZEN:
            return bool(DEVELOPER_DEVICE_HASHES) and self.get_dev_device_hash() in DEVELOPER_DEVICE_HASHES
        return DEV_MODE_ENABLED or self.get_machine_name().lower() in DEVELOPER_HOSTNAMES

    @staticmethod
    def get_dev_device_hash():
        """Huella de este equipo para el ejecutable de desarrollador (`build.ps1 -Dev`).
        Sale del mismo identificador que la demo (el `MachineGuid` de Windows), con otro
        prefijo para que no coincida con la llave de la demo."""
        return hashlib.sha256(f"filesync-dev|{LicenseManager.get_demo_device_id()}".encode("utf-8")).hexdigest()

    def local_unrestricted_access_mode(self):
        """Devuelve "developer" si este equipo tiene acceso sin restricciones
        (modo desarrollador, ver `is_developer_access_enabled`) o cadena vacía
        si no. La app distribuida nunca trae embebida una identidad de equipo
        con acceso privilegiado."""
        if self.is_developer_access_enabled():
            return "developer"
        return ""

    def has_local_unrestricted_access(self):
        """Atajo booleano sobre `local_unrestricted_access_mode`."""
        return bool(self.local_unrestricted_access_mode())

    # Función que comprueba la respuesta firmada guardada con la licencia
    # (`MakeCodeLicenseClient.verify_proof`). La ventana la conecta al iniciar;
    # sin ella (pruebas antiguas) no se exige la prueba.
    proof_verifier = None
    # Si el reloj del equipo aparece más de esto por detrás de la última hora
    # vista, se asume que lo atrasaron para alargar la licencia.
    CLOCK_ROLLBACK_TOLERANCE = dt.timedelta(hours=24)

    def _proof_is_valid(self):
        """True si la licencia guardada está respaldada por una respuesta
        firmada del servidor para este equipo (o si no hay verificador)."""
        if self.proof_verifier is None:
            return True
        proof = self.state.get("license_proof")
        cache_key = json.dumps(
            [proof, self.state.get("subscription_plan_code"), self.state.get("subscription_expires_at"),
             self.state.get("license_key"), self.state.get("email")],
            sort_keys=True, default=str,
        )
        cached = getattr(self, "_proof_cache", None)
        if cached and cached[0] == cache_key:
            return cached[1]
        try:
            valid = bool(self.proof_verifier(proof, self.state, self.get_device_id()))
        except Exception:  # noqa: BLE001 - una prueba dañada equivale a no tenerla
            LOGGER.warning("No se pudo comprobar la prueba de licencia.", exc_info=True)
            valid = False
        self._proof_cache = (cache_key, valid)
        return valid

    def _clock_rolled_back(self):
        """True si el reloj del equipo está muy por detrás de la última hora
        registrada (posible intento de alargar la licencia). Si el reloj
        avanzó, guarda la nueva marca (como mucho una vez por hora)."""
        now = dt.datetime.now(dt.UTC)
        seen = self._parse_datetime(self.state.get("license_seen_at", ""))
        if seen is not None and seen.tzinfo is None:
            seen = seen.replace(tzinfo=dt.UTC)
        if seen is not None and now < seen - self.CLOCK_ROLLBACK_TOLERANCE:
            return True
        if seen is None or now - seen >= dt.timedelta(hours=1):
            self.state["license_seen_at"] = now.isoformat()
            self._save_state()
        return False

    def needs_online_check(self):
        """True si hay una licencia activa que solo se puede confirmar
        consultando al servidor: falta la prueba firmada (licencias activadas
        con versiones anteriores), no coincide con lo guardado, o el reloj se
        atrasó. La revisión automática fuerza la consulta en esos casos."""
        if self.has_local_unrestricted_access() or self.state.get("status") != "active":
            return False
        return not self._proof_is_valid() or self._clock_rolled_back()

    def is_feature_unlocked(self):
        """¿Puede el usuario usar las funciones de la app ahora mismo?
        Sí, si tiene acceso sin restricciones (modo desarrollador), o si su
        licencia está activa, no vencida, respaldada por una respuesta firmada
        del servidor para este equipo y con el reloj sin atrasar. Si estaba
        activa pero la suscripción ya venció, se marca como inactiva en este
        mismo momento (efecto colateral: además de responder, actualiza y
        guarda el estado)."""
        if self.has_local_unrestricted_access():
            return True
        if self.state.get("status") != "active":
            return False
        if not self._proof_is_valid() or self._clock_rolled_back():
            return False
        if self.is_subscription_expired():
            self.state["status"] = "inactive"
            self.state["subscription_status"] = "inactive"
            self._save_state()
            return False
        return True

    def activate_local(
        self, email, license_key, subscription_id="", subscription_plan_code="", subscription_expires_at="", proof=None
    ):
        """Guarda localmente los datos de una licencia recién validada
        (correo, clave, plan, fecha de vencimiento). Si la fecha de
        vencimiento cambió, se resetean las banderas de aviso de "faltan
        7/3 días" para que vuelvan a mostrarse si corresponde más
        adelante."""
        previous_expiration = self.state.get("subscription_expires_at", "")
        next_expiration = subscription_expires_at or previous_expiration
        self.state.update(
            {
                "email": email,
                "license_key": license_key,
                "status": "active",
                "last_validation": dt.datetime.now(dt.UTC).replace(tzinfo=None).isoformat(),
                "device_id": self.get_device_id(),
                "subscription_id": subscription_id or self.state.get("subscription_id", ""),
                "subscription_email": email,
                "subscription_plan_code": subscription_plan_code or self.state.get("subscription_plan_code", ""),
                "subscription_status": "active",
                "subscription_expires_at": next_expiration,
            }
        )
        if next_expiration and next_expiration != previous_expiration:
            self.state["subscription_warning_7_for"] = ""
            self.state["subscription_warning_3_for"] = ""
        if proof is not None:
            self.state["license_proof"] = proof
        self.state["license_seen_at"] = dt.datetime.now(dt.UTC).isoformat()
        self._save_state()

    def set_validation_status(self, status):
        """Actualiza el estado ("active"/"inactive") tras una validación
        remota de la licencia, junto con la marca de tiempo."""
        self.state["status"] = status
        self.state["last_validation"] = dt.datetime.now(dt.UTC).replace(tzinfo=None).isoformat()
        if self.state.get("subscription_id"):
            self.state["subscription_status"] = status
        self._save_state()

    def update_subscription_expiration(self, subscription_expires_at):
        """Actualiza solo la fecha de vencimiento guardada localmente
        (por ejemplo, tras refrescar el estado desde el servidor)."""
        normalized = (subscription_expires_at or "").strip()
        previous = self.state.get("subscription_expires_at", "")
        self.state["subscription_expires_at"] = normalized
        if normalized and normalized != previous:
            self.state["subscription_warning_7_for"] = ""
            self.state["subscription_warning_3_for"] = ""
        self._save_state()

    def is_subscription_expired(self):
        """True si hay una fecha de vencimiento guardada y ya pasó. Sin
        fecha guardada, se asume que no está vencida (por ejemplo, planes
        sin fecha de corte definida todavía)."""
        expires_at = self._parse_datetime(self.state.get("subscription_expires_at", ""))
        if not expires_at:
            return False
        now = dt.datetime.now(expires_at.tzinfo) if expires_at.tzinfo else dt.datetime.now(dt.UTC).replace(tzinfo=None)
        return now >= expires_at

    def days_until_block(self):
        """Días que faltan para que la suscripción venza (puede ser
        negativo si ya venció), o `None` si no hay fecha de vencimiento
        guardada. Se usa para mostrar avisos de "tu plan vence en N días"."""
        expires_at = self._parse_datetime(self.state.get("subscription_expires_at", ""))
        if not expires_at:
            return None
        now = dt.datetime.now(expires_at.tzinfo) if expires_at.tzinfo else dt.datetime.now(dt.UTC).replace(tzinfo=None)
        return (expires_at.date() - now.date()).days

    @staticmethod
    def _current_usage_period():
        """Clave del "mes actual" en formato AAAA-MM, usada para llevar el
        contador de usos mensuales por periodo."""
        return dt.datetime.now(dt.UTC).replace(tzinfo=None).strftime("%Y-%m")

    def get_monthly_usage_info(self, plan_code, features):
        """Cuántos usos se han consumido este mes y cuántos quedan, según
        el límite (`monthly_use_limit`) del plan actual. Si el plan no
        tiene límite (Premium), devuelve `limit`/`remaining` en `None`."""
        limit = features.get("monthly_use_limit")
        if limit is None:
            return {
                "period": self._current_usage_period(),
                "used": 0,
                "remaining": None,
                "limit": None,
            }

        usage = self.state.setdefault("monthly_uses", {})
        period = self._current_usage_period()
        used = int(usage.get(period, 0) or 0)
        remaining = max(limit - used, 0)
        return {
            "period": period,
            "used": used,
            "remaining": remaining,
            "limit": limit,
        }

    def register_monthly_use(self, plan_code, features, use_count=1):
        """Suma `use_count` al contador de usos del mes actual (sin pasar
        del límite del plan), y guarda el estado. No hace nada si el plan
        no tiene límite mensual."""
        if use_count <= 0:
            return

        limit = features.get("monthly_use_limit")
        if limit is None:
            return

        usage = self.state.setdefault("monthly_uses", {})
        period = self._current_usage_period()
        used = int(usage.get(period, 0) or 0)
        usage[period] = min(used + use_count, limit)
        self._save_state()

    def remember_pending_subscription(self, email, plan_code, subscription_id=""):
        """Guarda localmente que el usuario inició una compra (correo y
        plan elegidos) mientras se espera la confirmación del pago, para
        poder retomar la verificación aunque cierre y reabra la app."""
        self.state.update(
            {
                "subscription_email": email,
                "subscription_plan_code": plan_code,
                "subscription_id": subscription_id,
                "subscription_status": "pending",
                "subscription_expires_at": "",
                "subscription_warning_7_for": "",
                "subscription_warning_3_for": "",
            }
        )
        self._save_state()

    def clear_pending_subscription(self):
        """Olvida cualquier compra pendiente que se estuviera rastreando
        (por ejemplo, tras confirmar el pago o si el usuario cancela)."""
        self.state.update(
            {
                "subscription_id": "",
                "subscription_email": "",
                "subscription_plan_code": "",
                "subscription_status": "inactive",
                "subscription_expires_at": "",
                "subscription_warning_7_for": "",
                "subscription_warning_3_for": "",
            }
        )
        self._save_state()




class MakeCodeLicenseClient:
    """Cliente de licencias por código de activación, respaldado por Make.

    Flujo completo:
    1. El cliente paga en Wompi. El escenario de Make "FileSync Pro y
       CipherVault - Proceso" valida la firma de Wompi, crea la licencia en el
       data store `CipherVault_codigos` y envía por correo un código de 16
       caracteres. Solo guarda el *hash* del código (nunca el código).
    2. En la app, el cliente escribe su correo y el código ("Verificar
       licencia"). Este cliente calcula `sha256(código|correo)` y lo manda al
       webhook "Canje de codigo" junto con el identificador del equipo y un
       `nonce` aleatorio.
    3. Make registra el equipo que canjea el código (cada código sirve en
       hasta `MAX_EQUIPOS` equipos; en el cuarto responde "used") y responde
       con los datos de la licencia más una firma
       `sha256(código_hash|equipo|nonce|plan|referencia|meses|creado|secreto)`.
       La app verifica esa firma antes de creer la respuesta.

    Renovación: cada pago nuevo del mismo correo actualiza `created_at` en el
    data store (Make). La licencia vence 30 días después de `created_at`. La app
    solo vuelve a preguntar a Make cuando faltan `RENEWAL_WINDOW_DAYS` días o
    menos (o ya venció), y no más de una vez cada `MIN_RECHECK_HOURS` horas:
    cada consulta gasta operaciones del plan de Make, así que no se consulta
    cada vez que se abre la app.

    Los códigos de FileSync Pro se distinguen de los de CipherVault porque su
    plan empieza con "fs-" (fs-basica, fs-pro, fs-premium).
    """

    PLAN_PREFIX = "fs-"
    # Equipos en los que se puede activar un mismo código. El límite real lo pone el escenario
    # "CipherVault - Canje de codigo" de Make; este valor solo se usa en los textos de la app.
    MAX_EQUIPOS = 3
    SUBSCRIPTION_DAYS = 30  # Días de licencia por cada "mes" pagado.
    RENEWAL_WINDOW_DAYS = 2  # Desde cuántos días antes de vencer se empieza a consultar.
    MIN_RECHECK_HOURS = 12  # Mínimo entre dos consultas automáticas.
    # Make guarda `created_at` en hora de Bogotá (UTC-5, Colombia no tiene horario de verano).
    SERVER_TZ = dt.timezone(dt.timedelta(hours=-5))

    _CONNECTION_MSG = (
        "No pudimos conectar con el servicio de licencias en este momento.\n\n"
        "Verifica tu conexión a internet e inténtalo nuevamente."
    )
    _NO_URL_MSG = (
        "El servicio de licencias no está configurado en esta instalación.\n\n"
        "Contacta al soporte para obtener asistencia."
    )
    _BAD_SIGNATURE_MSG = (
        "La respuesta del servicio de licencias no pudo verificarse.\n\n"
        "Actualiza la app a la última versión o contacta al soporte."
    )
    _ERROR_MESSAGES = {
        "invalid": (
            "Ese código no es válido para este correo.\n\n"
            "Revisa que escribiste el mismo correo con el que pagaste en Wompi y que copiaste el código completo."
        ),
        "used": (
            f"Ese código ya está activado en {MAX_EQUIPOS} equipos, el máximo permitido.\n\n"
            f"Cada código sirve para hasta {MAX_EQUIPOS} equipos. "
            "Escríbenos si necesitas cambiar alguno de ellos."
        ),
        "other_app": "Ese código no corresponde a FileSync Pro.",
    }

    @staticmethod
    def _url_segura(url):
        """Solo HTTPS (o HTTP a esta misma máquina, para pruebas locales).
        Evita que una configuración alterada mande el canje a `file:` u otro
        esquema raro, o en texto plano por la red."""
        texto = (url or "").strip()
        if texto.lower().startswith("https://"):
            return texto
        if re.match(r"(?i)^http://(127\.0\.0\.1|localhost)(:\d+)?/", texto):
            return texto
        return ""

    def __init__(self, redeem_url, signing_secret, state_provider=None, public_key_pem=""):
        self.redeem_url = self._url_segura(redeem_url)
        self.signing_secret = (signing_secret or "").strip()
        # Clave pública RSA del servidor de firmas (ver `docs/LICENCIAS_RSA.md`).
        # Si está configurada, TODA respuesta debe traer una firma RSA válida;
        # el secreto compartido deja de bastar para fabricar una respuesta.
        self.public_key = None
        self.public_key_error = ""
        if (public_key_pem or "").strip():
            try:
                self.public_key = load_public_key_pem(public_key_pem)
            except InvalidPublicKey as exc:
                # Una clave mal pegada no debe impedir que la app abra: se avisa
                # en el registro y se sigue con el esquema anterior (secreto de
                # Make), que es el mismo nivel de seguridad de la versión 3.2.
                # build.ps1 rechaza compilar con una clave así.
                self.public_key_error = str(exc)
                LOGGER.error("FILESYNC_PRO_LICENSE_PUBLIC_KEY no es válida y se ignora: %s", exc)
        # Función que devuelve el estado local de licencia (dict de LicenseManager).
        # Sirve para decidir si hace falta consultar a Make o basta lo guardado.
        self._state_provider = state_provider

    # --- utilidades de código ---

    @staticmethod
    def normalize_code(code):
        """Deja el código en mayúsculas y sin guiones ni espacios (el correo lo
        muestra como XXXX-XXXX-XXXX-XXXX, pero Make lo guarda de corrido)."""
        return re.sub(r"[^0-9A-Za-z]", "", str(code or "")).upper()

    @classmethod
    def code_hash(cls, email, code):
        """Misma fórmula que usa Make al emitir el código: sha256(código|correo)."""
        raw = f"{cls.normalize_code(code)}|{str(email or '').strip().lower()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    CREDENTIAL_PREFIX = "h:"

    @classmethod
    def credential_hash(cls, email, license_key):
        """Hash que identifica la licencia ante Make, o "" si la clave no sirve.

        `license_key` puede ser el código de 16 caracteres que llega por correo
        o la credencial guardada `h:<sha256>`. Desde la versión 3.3 la app solo
        guarda la credencial: el código original no queda escrito en disco."""
        key = str(license_key or "").strip()
        if key.startswith(cls.CREDENTIAL_PREFIX):
            digest = key[len(cls.CREDENTIAL_PREFIX):].lower()
            return digest if re.fullmatch(r"[0-9a-f]{64}", digest) else ""
        normalized = cls.normalize_code(key)
        if len(normalized) != 16 or not str(email or "").strip():
            return ""
        return cls.code_hash(email, normalized)

    def _check_signature(self, parts, data):
        """Comprueba la firma de una respuesta de Make.

        - Con clave pública configurada: exige `rsa_sig` (RSA PKCS#1 v1.5
          SHA-256 sobre los campos unidos con "|"). Es la opción segura: la app
          no contiene nada que permita firmar.
        - Sin clave pública: comprueba `sig = sha256(campos|secreto)` (esquema
          original, compatible con el escenario actual de Make)."""
        message = "|".join(parts)
        if self.public_key is not None:
            return verify_pkcs1_sha256(self.public_key, message.encode("utf-8"), data.get("rsa_sig", ""))
        if not self.signing_secret:
            return False
        expected = hashlib.sha256(f"{message}|{self.signing_secret}".encode("utf-8")).hexdigest()
        return hmac.compare_digest(expected, str(data.get("sig", "")).strip().lower())

    def verify_proof(self, proof, state, device_id):
        """True si la licencia guardada en `state` está respaldada por una
        respuesta firmada del servidor (`proof`) para ESTE equipo.

        Así, editar `license.json` (cambiar el plan, alargar la fecha o copiarlo
        a otro equipo) invalida la licencia hasta volver a consultar a Make."""
        if not isinstance(proof, dict) or not isinstance(state, dict):
            return False
        fields = ("code_hash", "machine", "nonce", "plan", "reference", "meses", "created_at")
        if any(not isinstance(proof.get(f), str) for f in fields):
            return False
        if proof["machine"] != str(device_id or ""):
            return False
        parts = [proof[f] for f in fields]
        if not self._check_signature(parts, proof):
            return False
        if not proof["plan"].startswith(self.PLAN_PREFIX):
            return False
        if proof["plan"][len(self.PLAN_PREFIX):] != str(state.get("subscription_plan_code", "")):
            return False
        if self.expiration_from(proof["created_at"], proof["meses"]) != str(state.get("subscription_expires_at", "")):
            return False
        return self.credential_hash(state.get("email", ""), state.get("license_key", "")) == proof["code_hash"]

    @classmethod
    def expiration_from(cls, created_at, meses):
        """Fecha de vencimiento (ISO con zona horaria) a partir de `created_at`
        (hora de Bogotá, texto "AAAA-MM-DDTHH:MM:SS") y de los meses pagados.
        Devuelve "" si la fecha no se puede interpretar."""
        try:
            created = dt.datetime.strptime(str(created_at).strip()[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return ""
        try:
            months = max(int(float(str(meses).strip() or 1)), 1)
        except ValueError:
            months = 1
        expires = created.replace(tzinfo=cls.SERVER_TZ) + dt.timedelta(days=cls.SUBSCRIPTION_DAYS * months)
        return expires.isoformat()

    # --- comunicación con Make ---

    def _redeem(self, email, code, device_id, timeout=15):
        """Canjea (o re-consulta) un código en Make. Devuelve un dict:
        `{"ok": True, "plan_code", "expires_at", "reference", "code_hash", "code"}`
        o `{"ok": False, "error": "invalid" | "used" | "other_app"}`.
        Lanza `LicensingError` si no hay conexión, la respuesta no es JSON o la
        firma no coincide."""
        if not self.redeem_url or not (self.signing_secret or self.public_key):
            raise LicensingError(self._NO_URL_MSG)
        code_hash = self.credential_hash(email, code)
        if not code_hash or not device_id:
            # Un código mal copiado no vale la pena mandarlo (cada consulta gasta operaciones de Make).
            return {"ok": False, "error": "invalid"}

        nonce = uuid.uuid4().hex
        body = json.dumps({"v": 1, "code_hash": code_hash, "machine": device_id, "nonce": nonce}).encode("utf-8")
        req = request.Request(
            self.redeem_url, data=body, method="POST",
            headers={"User-Agent": "FileSync-Pro/3", "Content-Type": "application/json"},
        )
        try:
            with request.urlopen(req, timeout=timeout) as response:  # nosec B310 - solo https (ver _url_segura)
                data = json.loads(response.read().decode("utf-8"))
        except (error.URLError, error.HTTPError, OSError, ValueError) as exc:
            raise LicensingError(self._CONNECTION_MSG) from exc
        if not isinstance(data, dict):
            raise LicensingError(self._CONNECTION_MSG)

        if not data.get("ok"):
            return {"ok": False, "error": str(data.get("error") or "invalid")}

        plan = str(data.get("plan", ""))
        reference = str(data.get("reference", ""))
        meses = str(data.get("meses", ""))
        created_at = str(data.get("created_at", ""))
        parts = [code_hash, device_id, nonce, plan, reference, meses, created_at]
        if not self._check_signature(parts, data):
            raise LicensingError(self._BAD_SIGNATURE_MSG)

        if not plan.startswith(self.PLAN_PREFIX):
            return {"ok": False, "error": "other_app"}
        proof = {
            "code_hash": code_hash,
            "machine": device_id,
            "nonce": nonce,
            "plan": plan,
            "reference": reference,
            "meses": meses,
            "created_at": created_at,
            "sig": str(data.get("sig", "")),
            "rsa_sig": str(data.get("rsa_sig", "")),
        }
        return {
            "ok": True,
            "plan_code": plan[len(self.PLAN_PREFIX):],
            "expires_at": self.expiration_from(created_at, meses),
            "reference": reference,
            "code_hash": code_hash,
            "code": f"{self.CREDENTIAL_PREFIX}{code_hash}",
            "proof": proof,
        }

    def _message_for(self, error_code):
        """Mensaje para el usuario según el error que devolvió Make ("invalid", "used", "other_app"...)."""
        return self._ERROR_MESSAGES.get(error_code, self._ERROR_MESSAGES["invalid"])

    # --- demo única ---

    DEMO_KEY_PREFIX = "fsdemo-"
    _DEMO_CONNECTION_MSG = (
        "Para empezar la demo necesitas conexión a internet (solo esta vez: así "
        "registramos que este equipo ya la usó).\n\n"
        "Verifica tu conexión e inténtalo nuevamente."
    )

    def request_demo(self, demo_machine_id, timeout=15):
        """Pide a Make la demo para este equipo. Usa el mismo webhook de canje con
        `action: "demo"`: Make guarda la llave `fsdemo-<equipo>` en el data store la
        primera vez y responde "granted"; si la llave ya existía responde "used".
        La respuesta va firmada con `sha256(llave|equipo|nonce|estado|secreto)`.

        Devuelve "granted" o "used". Lanza `LicensingError` si no hay conexión, la
        respuesta no es válida o la firma no coincide (la demo NO arranca sin Make)."""
        if not self.redeem_url or not (self.signing_secret or self.public_key):
            raise LicensingError(self._NO_URL_MSG)
        machine = str(demo_machine_id or "").strip()
        if not machine:
            raise LicensingError(self._DEMO_CONNECTION_MSG)
        key = f"{self.DEMO_KEY_PREFIX}{machine}"
        nonce = uuid.uuid4().hex
        body = json.dumps({"v": 1, "action": "demo", "code_hash": key, "machine": machine, "nonce": nonce}).encode("utf-8")
        req = request.Request(
            self.redeem_url, data=body, method="POST",
            headers={"User-Agent": "FileSync-Pro/3", "Content-Type": "application/json"},
        )
        try:
            with request.urlopen(req, timeout=timeout) as response:  # nosec B310 - solo https (ver _url_segura)
                data = json.loads(response.read().decode("utf-8"))
        except (error.URLError, error.HTTPError, OSError, ValueError) as exc:
            raise LicensingError(self._DEMO_CONNECTION_MSG) from exc
        if not isinstance(data, dict) or not data.get("ok"):
            raise LicensingError(self._DEMO_CONNECTION_MSG)
        status = str(data.get("demo", ""))
        if status not in {"granted", "used"}:
            raise LicensingError(self._BAD_SIGNATURE_MSG)
        if not self._check_signature([key, machine, nonce, status], data):
            raise LicensingError(self._BAD_SIGNATURE_MSG)
        return status

    # --- interfaz común con los otros clientes de licencias ---

    def resolve_subscription(self, email, plan_code):
        """Con códigos, la licencia nunca se adivina a partir del correo: siempre
        se pide el código (la app reacciona a `activation_required` mostrando el
        diálogo para pegarlo)."""
        return {"status": "activation_required", "email": email, "plan_code": plan_code}

    def activate_license(self, email, activation_code, device_id):
        """Canjea el código en este equipo. Si es el primer canje, Make lo liga
        a `device_id`; si ya estaba ligado a este mismo equipo, responde igual."""
        result = self._redeem(email, activation_code, device_id)
        if not result["ok"]:
            return {"status": "inactive", "message": self._message_for(result["error"])}
        self._mark_checked()
        return {
            "status": "active",
            "email": email,
            "plan_code": result["plan_code"],
            "license_key": result["code"],
            "subscription_id": f"code:{result['code_hash'][:12]}",
            "next_payment_date": result["expires_at"],
            "proof": result["proof"],
        }

    def validate_license(self, email, license_key, device_id, force=False):
        """Revisa que la licencia siga vigente en este equipo. Con `force=False`
        (revisión automática al abrir la app o al volver a la ventana) solo
        consulta a Make cerca del vencimiento; con `force=True` (botón "Verificar
        licencia") siempre consulta."""
        if not force:
            local = self._local_validation(email, license_key)
            if local is not None:
                return local
        result = self._redeem(email, license_key, device_id)
        if not result["ok"]:
            return {"status": "inactive", "message": self._message_for(result["error"])}
        self._mark_checked()
        return {
            "status": "active",
            "email": email,
            "plan_code": result["plan_code"],
            "license_key": result["code"],
            "subscription_id": f"code:{result['code_hash'][:12]}",
            "next_payment_date": result["expires_at"],
            "proof": result["proof"],
        }

    # --- decidir si hace falta consultar a Make ---

    def _state(self):
        """Estado local de licencia (el dict de `LicenseManager`), o `{}` si no hay o falla."""
        try:
            state = self._state_provider() if self._state_provider else None
        except Exception:  # noqa: BLE001 - el estado local nunca debe romper la validación
            state = None
        return state if isinstance(state, dict) else {}

    def _mark_checked(self):
        """Anota (en el estado en memoria; el que llama lo guarda con
        `activate_local`/`set_validation_status`) cuándo se consultó a Make por
        última vez, para no volver a consultar enseguida."""
        state = self._state()
        if state is not None and self._state_provider:
            state["subscription_checked_at"] = dt.datetime.now(dt.UTC).isoformat()

    def _local_validation(self, email, license_key):
        """Devuelve la respuesta "activa" basada solo en lo guardado localmente,
        o `None` si hace falta consultar a Make (no hay fecha guardada, falta
        poco para vencer o ya venció, y no se consultó hace poco)."""
        state = self._state()
        expires = LicenseManager._parse_datetime(state.get("subscription_expires_at", ""))
        if not expires:
            return None
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=dt.UTC)
        now = dt.datetime.now(dt.UTC)
        if expires - now <= dt.timedelta(days=self.RENEWAL_WINDOW_DAYS):
            checked = LicenseManager._parse_datetime(state.get("subscription_checked_at", ""))
            if checked is None:
                return None
            if checked.tzinfo is None:
                checked = checked.replace(tzinfo=dt.UTC)
            if now - checked >= dt.timedelta(hours=self.MIN_RECHECK_HOURS):
                return None
        return {
            "status": "active",
            "email": email,
            "plan_code": state.get("subscription_plan_code", ""),
            "license_key": license_key,
            "subscription_id": state.get("subscription_id", ""),
            "next_payment_date": state.get("subscription_expires_at", ""),
        }


class ModernOrganizadorGUI(tk.Tk):
    """La ventana principal de la aplicación (hereda de `tk.Tk`, así que ES
    la ventana raíz de Tkinter).

    Aquí vive todo lo que el usuario ve y toca: construcción de la interfaz
    (`crear_widgets` y los métodos `_crear_*`), el tutorial guiado paso a
    paso, el flujo completo de compra/activación/verificación de licencia,
    la pestaña de extracción de facturas, y el proceso de organizar
    archivos en sí (que corre en un hilo aparte para no congelar la
    ventana mientras trabaja, ver `_ejecutar_organizacion`).

    Convención de nombres de métodos: los que empiezan con `_` son
    "privados" (detalles internos de la ventana); los que no, son acciones
    que casi siempre están conectadas directamente a un botón de la
    interfaz (por ejemplo `iniciar_organizacion`, `seleccionar_origen`).
    """

    def __init__(self):
        super().__init__()
        # Pedidos de los hilos de trabajo para la ventana (ver `_post_ui`).
        self._cola_ui = queue.Queue()
        self.title(f"{APP_NAME} {APP_VERSION} - Organizador de Archivos")
        # Preferencias de interfaz (por ahora solo el modo oscuro), guardadas
        # en disco para recordar la elección la próxima vez que se abra la app.
        self._preferencias = cargar_preferencias()
        self.modo_oscuro = tk.BooleanVar(value=bool(self._preferencias.get("modo_oscuro", False)))
        # Los avisos y preguntas de la app (DialogosTema) toman los colores del tema activo.
        DialogosTema.paleta = self._paleta
        self.configure(bg=self._paleta()["bg_app"])
        self.minsize(1040, 680)
        self._configurar_tamano_inicial()

        # --- Los "servicios" de los que depende la ventana ---
        self.license_manager = LicenseManager()  # Estado de licencia guardado localmente.
        self.process_recovery = ProcessRecoveryManager()  # Reanudar organizaciones interrumpidas.
        # Licencias por código de activación canjeado en Make (ver `MakeCodeLicenseClient`).
        self.api_client = MakeCodeLicenseClient(
            LICENSE_REDEEM_URL, LICENSE_SIGNING_SECRET,
            state_provider=lambda: self.license_manager.state,
            public_key_pem=LICENSE_PUBLIC_KEY,
        )
        # La licencia guardada solo cuenta si la respalda una respuesta firmada (B5).
        self.license_manager.proof_verifier = self.api_client.verify_proof
        self.organizador = ModernOrganizadorArchivos()  # Lógica de categorías/fechas/duplicados.
        self._reglas = []
        self._cargar_reglas()  # Reglas propias del usuario («si contiene X, va a Y»).
        self.invoice_extractor = InvoiceExtractor()  # Lectura de facturas (pestaña "Facturas").

        # --- Variables de Tkinter: ligan el estado de la app a los widgets ---
        self.directorio_origen = tk.StringVar()
        self.directorio_destino = tk.StringVar()
        self.organizar_por_categoria = tk.BooleanVar(value=True)
        self.organizar_por_fecha = tk.BooleanVar(value=True)
        # Apagado por defecto: leer cada imagen con OCR es lento (B11). Quien lo
        # necesite lo activa; el resumen muestra el tiempo estimado.
        self.detectar_recibos = tk.BooleanVar(value=False)
        self.eliminar_duplicados = tk.BooleanVar(value=True)
        self.mover_en_vez_de_copiar = tk.BooleanVar(value=True)
        # Opción para borrar, al terminar, las carpetas que hayan quedado vacías en el
        # origen. Apagada por defecto: solo actúa si además se está MOVIENDO archivos.
        self.eliminar_carpetas_vacias = tk.BooleanVar(value=False)
        # Borrado automático de la cuarentena (más de CUARENTENA_DIAS_MAX días). Es una
        # preferencia de la app (no de una corrida), por eso se guarda en preferencias.json.
        self.purga_automatica_cuarentena = tk.BooleanVar(
            value=bool(self._preferencias.get("purga_automatica_cuarentena", True))
        )
        self.organizar_todos = tk.BooleanVar(value=True)
        self.tipo_archivo_seleccionado = tk.StringVar()
        self.status_text = tk.StringVar()
        self.subscription_id = tk.StringVar(value=self.license_manager.state.get("subscription_id", ""))
        self.subscription_email = tk.StringVar(value=self.license_manager.state.get("subscription_email", ""))
        self.subscription_plan_code = tk.StringVar(value=self.license_manager.state.get("subscription_plan_code", ""))

        self.estadisticas = {
            "total": tk.StringVar(value="0"),
            "procesados": tk.StringVar(value="0"),
            "duplicados": tk.StringVar(value="0"),
            "categorias": tk.StringVar(value="0"),
        }
        # --- Estado interno de la ventana (no son widgets, son "banderas" y cachés) ---
        self._buttons = []
        self._invoice_buttons = []
        self.invoice_results = []
        self.invoice_tree = None
        self._feature_controls = {}
        self._current_run_limit = None
        self._run_in_progress = False
        self._cancel_requested = False
        self._last_recovery_update = 0.0
        self._progress_batch_size = 100
        self._log_batch_size = 250
        self._recovery_batch_size = 50
        self._left_scroll_canvas = None
        self._left_scroll_window = None
        self._right_scroll_canvas = None
        self._right_scroll_window = None
        self._scroll_activo_canvas = None
        self._tutorial_targets = {}
        self._tutorial_overlay = None
        self._tutorial_step_index = 0
        self._tutorial_target_style = None
        self._license_bar = None
        self._license_label = None
        self._btn_demo = None
        self._btn_como_usar = None
        # Si la corrida en curso usa la demo (se fija al arrancar el hilo de organización)
        # y si se cortó por llegar al tope de archivos de la demo.
        self._corrida_demo = False
        self._demo_corte_info = None
        self._logo_marca_images = {}

        # Construcción de la interfaz, en orden: ícono, estilos visuales,
        # widgets, y ajustar el tamaño de la ventana a lo que realmente
        # ocupa el contenido ya dibujado.
        self._configurar_icono()
        self.aplicar_tema()
        self.crear_widgets()
        self.update_idletasks()
        self._ajustar_geometria_a_contenido()
        self.actualizar_estado_licencia()
        self._configurar_atajos()
        self.bind("<F1>", lambda _: self.iniciar_tutorial())
        self.protocol("WM_DELETE_WINDOW", self.salir)
        if IS_MAC:
            # ⌘Q y "Salir de FileSync Pro" del menú de la app pasan por el mismo
            # `salir` que el botón "Salir" (así se respeta el aviso de "hay una
            # organización en curso"), en vez de cerrar la app de golpe.
            self.createcommand("::tk::mac::Quit", self.salir)
        # `after(ms, fn)` programa `fn` para ejecutarse una sola vez pasados
        # esos milisegundos, sin bloquear la interfaz: así la ventana
        # aparece de inmediato y estas comprobaciones (avisos de licencia,
        # revisar la licencia con Make, ofrecer reanudar un proceso viejo,
        # borrar lo viejo de la cuarentena) se hacen un momento después.
        # Ojo: corren en el hilo de la interfaz (salvo la purga, que lanza su
        # propio hilo), solo que no retrasan la aparición de la ventana.
        self.after(100, self._procesar_cola_ui)
        self.after(5000, self._buscar_actualizacion)
        self.after(700, self._mostrar_avisos_licencia)
        self.after(1200, lambda: self._sincronizar_licencia_silenciosa(forzar_intento=True))
        self.after(1400, self._ofrecer_reanudar_proceso)
        self.after(3000, self._purgar_cuarentena_automatica)
        self.bind("<FocusIn>", self._al_enfocar_ventana)

    def _configurar_tamano_inicial(self):
        """Calcula un tamaño de ventana inicial razonable según la
        resolución de pantalla (90% del ancho, 88% del alto, con mínimos y
        máximos), y la centra en la pantalla."""
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        width = min(max(1080, int(screen_width * 0.9)), max(screen_width - 40, 900))
        height = min(max(700, int(screen_height * 0.88)), max(screen_height - 60, 680))
        width = min(width, screen_width)
        height = min(height, screen_height)
        x = max((screen_width - width) // 2, 0)
        y = max((screen_height - height) // 2, 0)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def _ajustar_geometria_a_contenido(self):
        """Vuelve a ajustar el tamaño de la ventana, esta vez teniendo en
        cuenta cuánto espacio piden realmente los widgets ya creados
        (`winfo_reqwidth/height`), para que no queden cortados ni sobre
        demasiado espacio vacío."""
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        requested_width = self.winfo_reqwidth() + 24
        requested_height = self.winfo_reqheight() + 24

        width = min(max(requested_width, self.winfo_width(), 1080), max(screen_width - 40, 900))
        height = min(max(requested_height, self.winfo_height(), 700), max(screen_height - 60, 680))
        width = min(width, screen_width)
        height = min(height, screen_height)

        x = max((screen_width - width) // 2, 0)
        y = max((screen_height - height) // 2, 0)
        self.geometry(f"{width}x{height}+{x}+{y}")

    @staticmethod
    def _plan_links():
        """Links de pago (Wompi) configurados y no vacíos, por clave
        compuesta "<plan>_<frecuencia>" (ver `_dividir_plan_frecuencia`)."""
        return {key: value for key, value in SUBSCRIPTION_LINK_MAP.items() if value}

    @staticmethod
    def _dividir_plan_frecuencia(plan_freq_code):
        """Separa una clave compuesta como "pro_anual" en ("pro", "anual").
        Si no trae sufijo de frecuencia, se asume "mensual"."""
        if plan_freq_code.endswith("_anual"):
            return plan_freq_code[: -len("_anual")], "anual"
        if plan_freq_code.endswith("_mensual"):
            return plan_freq_code[: -len("_mensual")], "mensual"
        return plan_freq_code, "mensual"

    @staticmethod
    def _formatear_cop(valor):
        """Formatea un número como pesos colombianos: "$18.900 COP"."""
        return f"${valor:,.0f}".replace(",", ".") + " COP"

    @staticmethod
    def _default_plan_freq_code(plan_links, plans):
        """Resuelve la clave compuesta por defecto, prefiriendo la variante mensual del plan configurado."""
        preferred_mensual = f"{DEFAULT_SUBSCRIPTION_PLAN_CODE}_mensual"
        if preferred_mensual in plan_links:
            return preferred_mensual
        preferred_anual = f"{DEFAULT_SUBSCRIPTION_PLAN_CODE}_anual"
        if preferred_anual in plan_links:
            return preferred_anual
        return plans[0]

    @staticmethod
    def _plan_labels():
        """Nombres "bonitos" de cada plan para mostrar en pantalla."""
        return {
            "basica": "Licencia Básica",
            "pro": "Licencia Pro",
            "premium": "Licencia Premium",
        }

    def _plan_descriptions(self):
        """Texto descriptivo de cada plan/frecuencia disponible (qué
        incluye + precio, con el ahorro calculado si es plan anual), para
        mostrar en el selector de planes al comprar una licencia."""
        base_descriptions = {
            "basica": "Organización esencial por categorías. Incluye mover archivos. No incluye filtro por extensión ni eliminación de duplicados.",
            "pro": "Agrega filtro por extensión, eliminación de duplicados y mover archivos.",
            "premium": "Desbloquea todas las funciones, incluido mover archivos en lugar de copiarlos.",
        }
        descriptions = {}
        for plan_freq_code in self._plan_links():
            plan, freq = self._dividir_plan_frecuencia(plan_freq_code)
            base = base_descriptions.get(plan, "Suscripción con bloqueo automático si no se renueva.")
            precios = PLAN_PRICING_COP.get(plan, {})
            if freq == "anual" and "anual" in precios and "mensual" in precios:
                ahorro = precios["mensual"] * 12 - precios["anual"]
                precio_txt = (
                    f"{self._formatear_cop(precios['anual'])}/año "
                    f"(ahorras {self._formatear_cop(ahorro)} vs. mensual)"
                )
            elif freq == "mensual" and "mensual" in precios:
                precio_txt = f"{self._formatear_cop(precios['mensual'])}/mes"
            else:
                precio_txt = ""
            descriptions[plan_freq_code] = f"{base}\n{precio_txt}" if precio_txt else base
        return descriptions

    @staticmethod
    def _sort_plan_codes(plan_codes):
        """Ordena las claves de plan/frecuencia en el orden en que deben
        aparecer en la interfaz: básica, pro, premium (y dentro de cada
        una, mensual antes que anual)."""
        preferred_plan_order = {"basica": 0, "pro": 1, "premium": 2}
        preferred_freq_order = {"mensual": 0, "anual": 1}

        def sort_key(code):
            plan, freq = ModernOrganizadorGUI._dividir_plan_frecuencia(code)
            return (preferred_plan_order.get(plan, 99), preferred_freq_order.get(freq, 9), code)

        return sorted(plan_codes, key=sort_key)

    def _nombre_plan(self, plan_code):
        """Nombre para mostrar de un código de plan; si no es uno
        conocido, lo capitaliza como respaldo en vez de fallar."""
        normalized = (plan_code or "").strip().lower()
        return self._plan_labels().get(normalized, normalized.replace("_", " ").title() or "Licencia")

    @staticmethod
    def _normalizar_plan_code(plan_code):
        """Limpia un código de plan (minúsculas, sin espacios); si queda
        vacío, usa el plan por defecto en vez de un código vacío."""
        normalized = (plan_code or "").strip().lower()
        return normalized or DEFAULT_PLAN_CODE

    def _plan_features(self, plan_code):
        """Diccionario de funciones habilitadas (`PLAN_FEATURES`) para un
        plan dado; si el plan no se reconoce, se da acceso completo por
        seguridad (mejor sobrestimar que bloquear a alguien que sí pagó)."""
        normalized = self._normalizar_plan_code(plan_code)
        return PLAN_FEATURES.get(normalized, FULL_FEATURE_ACCESS)

    def _plan_code_activo(self):
        """Determina qué plan aplica AHORA MISMO al usuario:
        - Modo desarrollador -> se trata como "premium" (todo desbloqueado).
        - Licencia activa pero sin plan guardado (licencias antiguas) -> "legacy".
        - Licencia activa con un plan guardado -> ese plan.
        - Sin licencia activa -> el plan por defecto (básica), que es el
          más restrictivo, así que sin licencia el usuario ve las
          limitaciones del plan básico."""
        if self.license_manager.has_local_unrestricted_access():
            return "premium"
        # La demo muestra la app completa (como Premium) para que se vea todo lo que trae.
        if self.license_manager.is_demo_active():
            return "premium"

        state = self.license_manager.state
        if state.get("status") == "active" and self.license_manager.needs_online_check():
            # Licencia sin respaldo firmado o reloj atrasado: se muestra como sin
            # licencia hasta confirmarla con el servidor.
            return DEFAULT_PLAN_CODE
        raw_plan_code = state.get("subscription_plan_code", "").strip()
        if state.get("status") == "active" and not raw_plan_code:
            return "legacy"
        plan_code = self._normalizar_plan_code(raw_plan_code)
        if state.get("status") != "active" and not raw_plan_code:
            return DEFAULT_PLAN_CODE
        return plan_code

    def _set_feature_widget_state(self, feature_key, enabled):
        """Habilita o deshabilita (visualmente, en gris) el control de la
        interfaz asociado a una función del plan (por ejemplo el checkbox
        de "eliminar duplicados")."""
        widget = self._feature_controls.get(feature_key)
        if widget is None:
            return
        if enabled:
            widget.state(["!disabled"])
        else:
            widget.state(["disabled"])

    def _aplicar_restricciones_plan(self):
        """Aplica en la interfaz las limitaciones del plan actual: si una
        función no está incluida en el plan, se apaga su casilla y se
        deshabilita el control para que no se pueda volver a activar."""
        features = self._plan_features(self._plan_code_activo())

        if not features["remove_duplicates"]:
            self.eliminar_duplicados.set(False)
        if not features["move_files"]:
            self.mover_en_vez_de_copiar.set(False)
        if not features["type_filter"]:
            self.organizar_todos.set(True)

        self._set_feature_widget_state("remove_duplicates", features["remove_duplicates"])
        self._set_feature_widget_state("move_files", features["move_files"])
        self._set_feature_widget_state("type_filter", features["type_filter"])
        self._set_feature_widget_state(
            "undo_organization", features.get("undo_organization", False) or self._ultima_corrida_es_demo()
        )
        self.actualizar_disponibilidad_tipo()

    def _ultima_corrida_es_demo(self):
        """True si la última organización (sin deshacer) se hizo con la demo. Esas
        corridas SIEMPRE se pueden deshacer, aunque la demo ya haya terminado: si no,
        el cliente quedaría con sus archivos movidos sin poder devolverlos."""
        resumen = self.process_recovery.get_last_run_summary()
        return bool(resumen.get("demo")) and not resumen.get("deshecho")

    def _monthly_quota_text(self):
        """Texto corto para mostrar en la barra de estado con los usos
        mensuales restantes (o vacío si el usuario tiene acceso sin
        restricciones)."""
        if self.license_manager.has_local_unrestricted_access():
            return ""
        if self.license_manager.is_demo_active():
            return ""

        plan_code = self._plan_code_activo()
        features = self._plan_features(plan_code)
        usage_info = self.license_manager.get_monthly_usage_info(plan_code, features)
        if usage_info["limit"] is None:
            return " | Usos mensuales ilimitados"
        return f" | Usos mensuales: {usage_info['remaining']} de {usage_info['limit']} disponibles"

    def _asegurar_uso_mensual_disponible(self):
        """Comprueba, antes de dejar organizar archivos, si al usuario le
        queda al menos un uso este mes. Si no le queda, muestra el diálogo
        de "usos agotados" (`_ofrecer_compra_al_agotar_usos`) y devuelve
        `False` para que quien llama cancele la operación."""
        if self.license_manager.has_local_unrestricted_access():
            return True

        plan_code = self._plan_code_activo()
        features = self._plan_features(plan_code)
        usage_info = self.license_manager.get_monthly_usage_info(plan_code, features)
        if usage_info["limit"] is None or usage_info["remaining"] > 0:
            return True

        self._ofrecer_compra_al_agotar_usos(plan_code, usage_info)
        return False

    def _ofrecer_compra_al_agotar_usos(self, plan_code, usage_info):
        """Muestra un diálogo cuando se agotan los usos, ofreciendo renovar o cambiar de plan."""
        plan_name = self._nombre_plan(plan_code)

        dialogo = tk.Toplevel(self)
        dialogo.title("Usos agotados")
        dialogo.resizable(False, False)
        dialogo.configure(bg=self._paleta()["bg_app"])
        aplicar_barra_titulo(dialogo, self._paleta() is TEMA_OSCURO)
        dialogo.grab_set()

        ancho, alto = 420, 240
        dialogo.update_idletasks()
        x = (dialogo.winfo_screenwidth() - ancho) // 2
        y = (dialogo.winfo_screenheight() - alto) // 2
        dialogo.geometry(f"{ancho}x{alto}+{x}+{y}")

        frame = ttk.Frame(dialogo, padding=24)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            frame,
            text="⚠️  Usos mensuales agotados",
            font=(FONT_UI, _fs(12), "bold"),
        ).pack(anchor="w", pady=(0, 8))

        ttk.Label(
            frame,
            text=(
                f"Tu licencia {plan_name} ya usó los {usage_info['limit']} usos disponibles este mes.\n\n"
                "¿Quieres renovar tu licencia actual o cambiar a una con más usos?"
            ),
            wraplength=370,
            justify="left",
        ).pack(anchor="w", pady=(0, 16))

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X)

        def _renovar():
            dialogo.destroy()
            self._iniciar_compra_plan(plan_code)

        def _cambiar():
            dialogo.destroy()
            self.comprar_licencia()

        def _cancelar():
            dialogo.destroy()

        ttk.Button(btn_frame, text=f"Renovar {plan_name}", command=_renovar, style="Accent.TButton").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btn_frame, text="Ver otras licencias", command=_cambiar).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btn_frame, text="Cancelar", command=_cancelar).pack(side=tk.RIGHT)

    def _iniciar_compra_plan(self, plan_code):
        """Inicia el flujo de compra para un plan específico, saltando el selector."""
        plan_links = self._plan_links()
        clave = next(
            (k for k in plan_links if self._dividir_plan_frecuencia(k)[0] == plan_code),
            None,
        )
        if not clave:
            self.comprar_licencia()
            return
        email = self._pedir_correo_confirmado(
            "Renovar licencia",
            f"Escribe el correo con el que quieres renovar la licencia {self._nombre_plan(plan_code)}.",
        )
        if not email:
            return
        checkout_url = plan_links[clave]
        plan_base, _ = self._dividir_plan_frecuencia(clave)
        self.license_manager.remember_pending_subscription(email, plan_base)
        self.actualizar_estado_licencia()
        self.log(f"Link de pago listo para {email}. Licencia {clave}.", "info")
        webbrowser.open(checkout_url)

    def _registrar_uso_mensual(self, etiqueta_uso):
        """Suma un uso al contador mensual del plan actual y lo anota en
        el log de la app (con cuántos usos quedan). `etiqueta_uso` es solo
        texto descriptivo para el log (por ejemplo "organizar archivos")."""
        if self.license_manager.has_local_unrestricted_access():
            return
        if self.license_manager.is_demo_active():
            return  # La demo se mide en archivos y facturas, no en usos mensuales.

        plan_code = self._plan_code_activo()
        features = self._plan_features(plan_code)
        self.license_manager.register_monthly_use(plan_code, features, 1)
        usage_info = self.license_manager.get_monthly_usage_info(plan_code, features)
        if usage_info["limit"] is None:
            self.log(f"Uso registrado: {etiqueta_uso}. Usos mensuales ilimitados.", "info")
        else:
            self.log(
                f"Uso registrado: {etiqueta_uso}. Usos restantes: {usage_info['remaining']} de {usage_info['limit']}.",
                "info",
            )

    def _iterar_archivos_elegibles(self, origen, extension_filtrada, organizar_todos=None):
        """Recorre `origen` (y todas sus subcarpetas) y va entregando, uno
        por uno, los archivos que corresponde procesar: si el filtro por
        tipo está activo (`organizar_todos` en `False`), solo entrega los
        que coincidan con `extension_filtrada`. Es un generador (`yield`)
        para poder recorrer carpetas enormes sin cargar toda la lista en
        memoria de una vez."""
        if organizar_todos is None:
            # Desde un hilo de trabajo hay que pasar el valor: Tkinter solo se
            # puede leer en el hilo de la ventana.
            organizar_todos = self.organizar_todos.get()
        almacenamiento_app = canonical(get_app_storage_dir())
        for root, dirnames, files in walk_files(origen):
            # Nunca se recorre la carpeta de datos de la app (licencia, diario,
            # cuarentena), aunque esté dentro del origen elegido.
            dirnames[:] = [d for d in dirnames if not is_within(Path(root) / d, almacenamiento_app)]
            dirnames.sort(key=str.lower)
            for nombre_archivo in sorted(files, key=self.organizador.clave_orden_personalizada):
                extension = Path(nombre_archivo).suffix.lower()
                if not organizar_todos and extension != extension_filtrada:
                    continue
                yield str(Path(root) / nombre_archivo)

    def _construir_lista_archivos_elegibles(self, origen, extension_filtrada, limite=None, organizar_todos=None):
        """Igual que `_iterar_archivos_elegibles`, pero devuelve una lista
        completa (parando en `limite` archivos si se indica uno)."""
        archivos = []
        for ruta_archivo in self._iterar_archivos_elegibles(origen, extension_filtrada, organizar_todos):
            archivos.append(ruta_archivo)
            if limite is not None and len(archivos) >= limite:
                break
        return archivos

    def _contar_archivos_elegibles(self, origen, extension_filtrada):
        """Cuenta cuántos archivos serían elegibles, sin guardar la lista
        completa (se usa para mostrar el total antes de organizar)."""
        return sum(1 for _ in self._iterar_archivos_elegibles(origen, extension_filtrada))

    @staticmethod
    def _normalizar_email(email):
        """Correo sin espacios y en minúsculas, para comparar y guardar siempre igual."""
        return (email or "").strip().lower()

    def _validar_email(self, email):
        """Valida el formato de un correo y, si el dominio es un error de
        tipeo común (gmial.com, hotnail.com...), en vez de aceptarlo o
        rechazarlo sin más, sugiere la corrección probable. Devuelve
        `(correo_normalizado, "")` si es válido, o `("", mensaje_error)`
        si no."""
        normalized = self._normalizar_email(email)
        if not normalized:
            return "", "Debes ingresar un correo electrónico."
        if not EMAIL_REGEX.match(normalized):
            return "", "El correo no tiene un formato válido."
        domain = normalized.split("@", 1)[1]
        suggested_domain = COMMON_EMAIL_DOMAIN_FIXES.get(domain)
        if suggested_domain:
            suggestion = f"{normalized.split('@', 1)[0]}@{suggested_domain}"
            return "", f"Revisa el correo. Quizá quisiste escribir: {suggestion}"
        return normalized, ""

    def _pedir_correo_confirmado(self, title, subtitle):
        """Abre una ventana emergente que pide el correo dos veces (para
        evitar errores de tipeo al comprar/activar una licencia), valida
        el formato y que ambas veces coincidan, y no se cierra hasta que
        el usuario confirme o cancele (`self.wait_window`). Devuelve el
        correo validado, o cadena vacía si se canceló."""
        paleta = self._paleta()
        dialog = tk.Toplevel(self)
        dialog.title(title)
        dialog.transient(self)
        dialog.grab_set()
        dialog.resizable(False, False)
        dialog.configure(bg=paleta["bg_app"])
        aplicar_barra_titulo(dialog, self._paleta() is TEMA_OSCURO)

        email_var = tk.StringVar()
        confirm_var = tk.StringVar()
        error_var = tk.StringVar()
        result = {"email": ""}

        wrapper = ttk.Frame(dialog, padding=16)
        wrapper.pack(fill=tk.BOTH, expand=True)

        ttk.Label(wrapper, text=subtitle, font=(FONT_UI, _fs(10), "bold"), wraplength=380, justify=tk.LEFT).pack(
            anchor=tk.W, pady=(0, 12)
        )

        ttk.Label(wrapper, text="Correo electrónico").pack(anchor=tk.W)
        email_entry = ttk.Entry(wrapper, textvariable=email_var, width=42)
        email_entry.pack(fill=tk.X, pady=(4, 10))

        ttk.Label(wrapper, text="Confirmar correo").pack(anchor=tk.W)
        confirm_entry = ttk.Entry(wrapper, textvariable=confirm_var, width=42)
        confirm_entry.pack(fill=tk.X, pady=(4, 8))

        ttk.Label(wrapper, textvariable=error_var, foreground=paleta["log_error"], wraplength=380, justify=tk.LEFT).pack(
            anchor=tk.W
        )

        actions = ttk.Frame(wrapper)
        actions.pack(fill=tk.X, pady=(14, 0))

        def confirm():
            email = self._normalizar_email(email_var.get())
            confirm_email = self._normalizar_email(confirm_var.get())
            validated_email, error_message = self._validar_email(email)
            if error_message:
                error_var.set(error_message)
                return
            if validated_email != confirm_email:
                error_var.set("Los correos no coinciden. Revisa que ambos sean iguales.")
                return
            result["email"] = validated_email
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(actions, text="Cancelar", command=cancel, style="Secondary.TButton").pack(side=tk.RIGHT)
        ttk.Button(actions, text="Continuar", command=confirm, style="Primary.TButton").pack(side=tk.RIGHT, padx=(0, 8))

        dialog.bind("<Return>", lambda _: confirm())
        dialog.bind("<Escape>", lambda _: cancel())
        dialog.update_idletasks()
        dialog.geometry(f"+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 80}")
        email_entry.focus_set()
        self.wait_window(dialog)
        return result["email"]

    def _elegir_plan(self, plan_codes, default_plan):
        """Abre una ventana emergente con botones de opción (uno por
        plan/frecuencia disponible, con su descripción y precio) para que
        el usuario elija qué quiere comprar. Devuelve el código elegido, o
        cadena vacía si se canceló."""
        dialog = tk.Toplevel(self)
        dialog.title("Elegir licencia")
        dialog.transient(self)
        dialog.grab_set()
        dialog.resizable(False, False)
        dialog.configure(bg=self._paleta()["bg_app"])
        aplicar_barra_titulo(dialog, self._paleta() is TEMA_OSCURO)

        selected_plan = tk.StringVar(value=default_plan)
        result = {"plan_code": ""}
        base_labels = self._plan_labels()
        descriptions = self._plan_descriptions()
        freq_suffix = {"mensual": "Mensual", "anual": "Anual"}

        def etiqueta_completa(plan_freq_code):
            plan, freq = self._dividir_plan_frecuencia(plan_freq_code)
            base = base_labels.get(plan, plan.replace("_", " ").title())
            return f"{base} — {freq_suffix.get(freq, freq.title())}"

        wrapper = ttk.Frame(dialog, padding=16)
        wrapper.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            wrapper,
            text="Selecciona la licencia que quieres pagar:",
            font=(FONT_UI, _fs(10), "bold"),
        ).pack(anchor=tk.W, pady=(0, 10))

        for plan_code in plan_codes:
            label = etiqueta_completa(plan_code)
            description = descriptions.get(plan_code, "Suscripción con bloqueo automático si no se renueva.")
            option = ttk.Frame(wrapper, padding=(0, 4, 0, 8))
            option.pack(fill=tk.X, anchor=tk.W)
            ttk.Radiobutton(
                option,
                text=label,
                value=plan_code,
                variable=selected_plan,
            ).pack(anchor=tk.W)
            ttk.Label(
                option,
                text=description,
                style="Subtitulo.TLabel",
                wraplength=360,
                justify=tk.LEFT,
            ).pack(anchor=tk.W, padx=(24, 0), pady=(2, 0))

        actions = ttk.Frame(wrapper)
        actions.pack(fill=tk.X, pady=(14, 0))

        def confirm():
            result["plan_code"] = selected_plan.get().strip().lower()
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(actions, text="Cancelar", command=cancel, style="Secondary.TButton").pack(side=tk.RIGHT)
        ttk.Button(actions, text="Continuar", command=confirm, style="Primary.TButton").pack(side=tk.RIGHT, padx=(0, 8))

        dialog.bind("<Return>", lambda _: confirm())
        dialog.bind("<Escape>", lambda _: cancel())
        dialog.update_idletasks()
        dialog.geometry(f"+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 80}")
        self.wait_window(dialog)
        return result["plan_code"]

    def _configurar_icono(self):
        """Configura el ícono de la ventana: intenta cargar los PNG de
        varios tamaños (mejor para la mayoría de plataformas) y, si hay un
        .ico disponible, también lo usa como respaldo (necesario en
        Windows para la barra de tareas). Cualquier ícono que falle al
        cargar simplemente se omite en vez de interrumpir el arranque."""
        self._icon_images = []

        for icono_png_name in ICON_PNG_VARIANTS:
            icono_png = resolve_app_resource(ICON_ASSET_DIR, icono_png_name) or resolve_app_resource(icono_png_name)
            if icono_png is None:
                continue
            cargado = None
            # Igual que en `_cargar_logo_marca`: Pillow primero (decodifica
            # el PNG por su cuenta, más tolerante que el lector nativo de
            # Tk en algunas instalaciones de Windows) y `tk.PhotoImage`
            # como respaldo si Pillow no está disponible.
            if Image is not None and ImageTk is not None:
                try:
                    with Image.open(icono_png) as img:
                        cargado = ImageTk.PhotoImage(img.convert("RGBA"))
                except Exception:
                    cargado = None
            if cargado is None:
                try:
                    cargado = tk.PhotoImage(file=str(icono_png))
                except Exception:
                    continue
            self._icon_images.append(cargado)

        if self._icon_images:
            try:
                self.iconphoto(True, *self._icon_images)
            except Exception:
                self._icon_images = []

        # El .ico es solo para Windows; en macOS el ícono de la app viene del
        # paquete .app (icono.icns) y `iconphoto` de arriba ya cubre el resto.
        icono_ico = None if IS_MAC else (
            resolve_app_resource(ICON_ASSET_DIR, ICON_ICO_NAME) or resolve_app_resource(ICON_ICO_NAME)
        )
        if icono_ico is not None:
            try:
                self.iconbitmap(default=str(icono_ico))
            except Exception:
                pass

    def _cargar_logo_marca(self, nombre_archivo: str):
        """Carga (con caché) uno de los PNG del logo de marca ya
        pre-escalados en `assets/` para usarlo como imagen de un
        `ttk.Label`. Devuelve `None` sin interrumpir la interfaz si el
        archivo no existe o no se puede leer (por ejemplo, en un
        empaquetado que no incluyó el asset).

        Se intenta primero con Pillow (`ImageTk`), que decodifica el PNG
        por su cuenta y es más tolerante que el lector de PNG que trae Tk
        de fábrica; si Pillow no está disponible, se usa `tk.PhotoImage`
        directamente como respaldo."""
        if nombre_archivo in self._logo_marca_images:
            return self._logo_marca_images[nombre_archivo]

        ruta = resolve_app_resource(ICON_ASSET_DIR, nombre_archivo) or resolve_app_resource(nombre_archivo)
        imagen = None
        if ruta is not None:
            if Image is not None and ImageTk is not None:
                try:
                    with Image.open(ruta) as img:
                        imagen = ImageTk.PhotoImage(img.convert("RGBA"))
                except Exception:
                    imagen = None
            if imagen is None:
                try:
                    imagen = tk.PhotoImage(file=str(ruta))
                except Exception:
                    imagen = None

        self._logo_marca_images[nombre_archivo] = imagen
        return imagen

    def _configurar_atajos(self):
        """Atajos de teclado globales: Ctrl+O elegir origen, Ctrl+D elegir
        destino, F5 iniciar organización, Ctrl+Q salir (F1, el tutorial,
        se registra aparte en `__init__`). En macOS se agregan además los
        equivalentes con la tecla Comando (⌘O, ⌘D); ⌘Q lo maneja el menú de
        la app (ver `__init__`)."""
        modificadores = ("Control", "Command") if IS_MAC else ("Control",)
        for modificador in modificadores:
            self.bind(f"<{modificador}-o>", lambda _: self.seleccionar_origen())
            self.bind(f"<{modificador}-d>", lambda _: self.seleccionar_destino())
        self.bind("<F5>", lambda _: self.iniciar_organizacion())
        self.bind("<Control-q>", lambda _: self.salir())

    def _paleta(self):
        """Devuelve el diccionario de colores del tema actual (oscuro si
        `self.modo_oscuro` está activo, claro en caso contrario)."""
        return TEMA_OSCURO if self.modo_oscuro.get() else TEMA_CLARO

    def configurar_estilos(self):
        """Define la apariencia visual de todos los widgets ttk usados en
        la app (colores, tipografías, bordes...) según la paleta actual: un
        solo lugar centraliza el "tema" para que toda la interfaz se vea
        consistente, y para poder recolorearla completa al cambiar entre
        modo claro y modo oscuro (ver `aplicar_tema`)."""
        paleta = self._paleta()
        style = ttk.Style()
        style.theme_use("clam")

        # --- Estilos base: cualquier widget ttk sin un `style=` propio usa
        # estos (TFrame, TLabel...), así que fijarlos es lo que hace que los
        # contenedores y textos "sueltos" también cambien de tema en vez de
        # quedarse con el gris por defecto de Tk. ---
        style.configure("TFrame", background=paleta["bg_app"])
        style.configure("TLabel", background=paleta["bg_app"], foreground=paleta["text_primary"])
        style.configure("TLabelframe", background=paleta["bg_app"], bordercolor=paleta["border"])
        style.configure("TLabelframe.Label", background=paleta["bg_app"], foreground=paleta["text_primary"])
        style.configure("TCheckbutton", background=paleta["bg_card"], foreground=paleta["text_primary"], font=(FONT_UI, _fs(10)))
        style.map(
            "TCheckbutton",
            background=[("active", paleta["bg_card"])],
            foreground=[("active", paleta["text_primary"])],
        )
        style.configure("TRadiobutton", background=paleta["bg_app"], foreground=paleta["text_primary"], font=(FONT_UI, _fs(10)))
        style.map(
            "TRadiobutton",
            background=[("active", paleta["bg_app"])],
            foreground=[("active", paleta["text_primary"])],
        )
        style.configure(
            "TEntry",
            fieldbackground=paleta["entry_bg"],
            foreground=paleta["entry_fg"],
            insertcolor=paleta["text_primary"],
            bordercolor=paleta["border"],
        )
        style.map(
            "TEntry",
            fieldbackground=[("disabled", paleta["btn_bg_disabled"])],
            bordercolor=[("focus", paleta["accent"])],
        )
        style.configure(
            "TCombobox",
            fieldbackground=paleta["entry_bg"],
            background=paleta["entry_bg"],
            foreground=paleta["entry_fg"],
            arrowcolor=paleta["text_secondary"],
            bordercolor=paleta["border"],
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", paleta["entry_bg"]), ("disabled", paleta["btn_bg_disabled"])],
            foreground=[("readonly", paleta["entry_fg"])],
            background=[("readonly", paleta["entry_bg"])],
        )
        style.configure(
            "Treeview",
            background=paleta["tree_bg"],
            fieldbackground=paleta["tree_bg"],
            foreground=paleta["tree_fg"],
            bordercolor=paleta["border"],
        )
        style.map(
            "Treeview",
            background=[("selected", paleta["accent"])],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Treeview.Heading",
            background=paleta["tree_heading_bg"],
            foreground=paleta["text_primary"],
            font=(FONT_UI, _fs(9), "bold"),
        )
        style.map("Treeview.Heading", background=[("active", paleta["btn_bg_hover"])])
        for orientacion in ("Vertical", "Horizontal"):
            style.configure(
                f"{orientacion}.TScrollbar",
                background=paleta["btn_bg"],
                troughcolor=paleta["scrollbar_trough"],
                bordercolor=paleta["border"],
                arrowcolor=paleta["text_secondary"],
            )
            style.map(f"{orientacion}.TScrollbar", background=[("active", paleta["btn_bg_hover"])])
        style.configure(
            "TProgressbar",
            troughcolor=paleta["scrollbar_trough"],
            background=paleta["accent"],
            bordercolor=paleta["border"],
        )
        style.configure(
            "TButton",
            font=(FONT_UI, _fs(10), "bold"),
            padding=8,
            foreground=paleta["text_primary"],
            background=paleta["btn_bg"],
            borderwidth=1,
            relief="solid",
            focusthickness=0,
        )
        style.map(
            "TButton",
            foreground=[("disabled", paleta["btn_fg_disabled"]), ("pressed", paleta["text_primary"]), ("active", paleta["text_primary"])],
            background=[("disabled", paleta["btn_bg_disabled"]), ("pressed", paleta["btn_bg_pressed"]), ("active", paleta["btn_bg_hover"])],
            bordercolor=[("disabled", paleta["border"]), ("pressed", paleta["border_hover"]), ("active", paleta["border_hover"])],
        )

        # --- Estilos con nombre propio, usados explícitamente por partes
        # concretas de la interfaz (tarjetas, botones primarios, tutorial...) ---
        style.configure("Titulo.TLabel", font=(FONT_UI, _fs(26), "bold"), background=paleta["bg_app"], foreground=paleta["text_primary"])
        style.configure("Subtitulo.TLabel", font=(FONT_UI, _fs(11)), background=paleta["bg_app"], foreground=paleta["text_secondary"])
        style.configure("Footer.TLabel", font=(FONT_UI, _fs(8)), background=paleta["bg_app"], foreground=paleta["text_secondary"])
        # Texto secundario dentro de ventanas y tarjetas (explicaciones cortas).
        style.configure("Muted.TLabel", font=(FONT_UI, _fs(9)), background=paleta["bg_app"], foreground=paleta["text_secondary"])
        style.configure("Card.TLabelframe", background=paleta["bg_card"], bordercolor=paleta["border"], borderwidth=1, relief="solid")
        style.configure(
            "Card.TLabelframe.Label", background=paleta["bg_card"], foreground=paleta["text_primary"], font=(FONT_UI, _fs(11), "bold")
        )
        style.configure(
            "Primary.TButton",
            font=(FONT_UI, _fs(10), "bold"),
            padding=10,
            foreground="#ffffff",
            background=paleta["accent"],
            borderwidth=0,
            focusthickness=0,
        )
        style.map(
            "Primary.TButton",
            foreground=[("disabled", paleta["accent_disabled_fg"]), ("pressed", "#ffffff"), ("active", "#ffffff")],
            background=[("disabled", paleta["accent_disabled_bg"]), ("pressed", paleta["accent_pressed"]), ("active", paleta["accent_hover"])],
        )
        style.configure(
            "Secondary.TButton",
            font=(FONT_UI, _fs(10), "bold"),
            padding=8,
            foreground=paleta["text_primary"],
            background=paleta["btn_bg"],
            borderwidth=1,
            relief="solid",
            focusthickness=0,
        )
        style.map(
            "Secondary.TButton",
            foreground=[("disabled", paleta["btn_fg_disabled"]), ("pressed", paleta["text_primary"]), ("active", paleta["text_primary"])],
            background=[("disabled", paleta["btn_bg_disabled"]), ("pressed", paleta["btn_bg_pressed"]), ("active", paleta["btn_bg_hover"])],
            bordercolor=[("disabled", paleta["border"]), ("pressed", paleta["border_hover"]), ("active", paleta["border_hover"])],
        )
        # "Accent.TButton" se usa en el diálogo de "usos agotados" (botón
        # "Renovar plan"); no tenía un estilo propio definido antes, así
        # que heredaba el look por defecto de ttk (no se adaptaba al tema).
        style.configure(
            "Accent.TButton",
            font=(FONT_UI, _fs(10), "bold"),
            padding=8,
            foreground="#ffffff",
            background=paleta["accent"],
            borderwidth=0,
            focusthickness=0,
        )
        style.map(
            "Accent.TButton",
            foreground=[("disabled", paleta["accent_disabled_fg"]), ("pressed", "#ffffff"), ("active", "#ffffff")],
            background=[("disabled", paleta["accent_disabled_bg"]), ("pressed", paleta["accent_pressed"]), ("active", paleta["accent_hover"])],
        )
        style.configure("StatCard.TFrame", background=paleta["bg_alt"], borderwidth=1, relief="solid", bordercolor=paleta["border"])
        style.configure("StatLabel.TLabel", background=paleta["bg_alt"], foreground=paleta["text_secondary"], font=(FONT_UI, _fs(9), "bold"))
        style.configure("StatValue.TLabel", background=paleta["bg_alt"], foreground=paleta["text_primary"], font=(FONT_UI, _fs(18), "bold"))
        style.configure("ScrollHost.TFrame", background=paleta["bg_app"])
        style.configure("TutorialFocus.TFrame", background=paleta["tutorial_bg"], borderwidth=3, relief="solid")
        style.configure(
            "TutorialFocus.TLabelframe",
            background=paleta["tutorial_bg"],
            foreground=paleta["tutorial_fg"],
            borderwidth=3,
            relief="solid",
        )
        style.configure(
            "TutorialFocus.TLabelframe.Label",
            background=paleta["tutorial_bg"],
            foreground=paleta["tutorial_fg"],
            font=(FONT_UI, _fs(11), "bold"),
        )
        style.configure(
            "TutorialFocus.TButton",
            font=(FONT_UI, _fs(10), "bold"),
            padding=10,
            foreground="#ffffff",
            background=paleta["accent"],
            borderwidth=3,
            relief="solid",
        )
        # Checkbutton usado como interruptor de modo oscuro en la barra
        # oscura del encabezado: necesita su propio estilo porque, a
        # diferencia del resto de casillas, va sobre `bg_header` y no
        # sobre una tarjeta clara.
        style.configure(
            "HeaderCheck.TCheckbutton",
            background=paleta["bg_header"],
            foreground=paleta["fg_header"],
            font=(FONT_UI, _fs(10), "bold"),
        )
        style.map(
            "HeaderCheck.TCheckbutton",
            background=[("active", paleta["bg_header"])],
            foreground=[("active", paleta["fg_header"])],
        )

    def aplicar_tema(self):
        """Vuelve a aplicar la paleta de color actual a TODA la ventana: los
        estilos ttk (que ya se actualizan solos en los widgets existentes en
        cuanto se reconfiguran, por referenciar el estilo por nombre) y los
        pocos widgets tk "crudos" que no usan un estilo ttk y por eso no se
        recolorean automáticamente (fondo de la ventana, los dos canvas con
        scroll, la barra de licencia y el registro de actividad). Se llama
        una vez al construir la ventana y cada vez que se activa/desactiva
        el modo oscuro."""
        paleta = self._paleta()
        self.configure(bg=paleta["bg_app"])
        self.configurar_estilos()

        if self._left_scroll_canvas is not None:
            self._left_scroll_canvas.configure(background=paleta["bg_app"])
        if self._right_scroll_canvas is not None:
            self._right_scroll_canvas.configure(background=paleta["bg_app"])
        if self._license_bar is not None:
            self._license_bar.configure(bg=paleta["bg_header"])
        if self._license_label is not None:
            self._license_label.configure(bg=paleta["bg_header"], fg=paleta["fg_header"])
        if getattr(self, "texto_log", None) is not None:
            self.texto_log.configure(bg=paleta["log_bg"], fg=paleta["text_primary"], insertbackground=paleta["text_primary"])
            self.texto_log.tag_config("exito", foreground=paleta["log_exito"])
            self.texto_log.tag_config("error", foreground=paleta["log_error"])
            self.texto_log.tag_config("advertencia", foreground=paleta["log_advertencia"])
            self.texto_log.tag_config("info", foreground=paleta["log_info"])

        # El menú desplegable de un Combobox es, por dentro, un Listbox de
        # Tk normal (no ttk), así que no sigue los estilos de arriba: se
        # configura aparte, por clase, para toda la app.
        self.option_add("*TCombobox*Listbox.background", paleta["entry_bg"])
        self.option_add("*TCombobox*Listbox.foreground", paleta["entry_fg"])
        self.option_add("*TCombobox*Listbox.selectBackground", paleta["accent"])
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

        # Barra de título de Windows en oscuro/claro según el tema (ventana
        # principal y cualquier ventana emergente que esté abierta).
        oscuro = paleta is TEMA_OSCURO
        if self.__dict__.get("invoice_tree") is not None:
            self.invoice_tree.tag_configure("revisar", foreground=paleta["log_advertencia"])
        aplicar_barra_titulo(self, oscuro)
        for ventana in self.winfo_children():
            if isinstance(ventana, tk.Toplevel):
                aplicar_barra_titulo(ventana, oscuro)

    def _cambiar_tema(self):
        """Handler del interruptor de modo oscuro del encabezado: aplica la
        paleta nueva a toda la ventana y guarda la preferencia en disco para
        que la próxima vez que se abra la app recuerde la elección."""
        self._preferencias["modo_oscuro"] = bool(self.modo_oscuro.get())
        guardar_preferencias(self._preferencias)
        self.aplicar_tema()

    def crear_widgets(self):
        """Punto de entrada que arma toda la ventana: la cabecera arriba, y
        debajo dos columnas (panel izquierdo de configuración, panel
        derecho de ventas/facturas/registro), delegando cada parte a los
        métodos `_crear_*`."""
        container = ttk.Frame(self, padding=18)
        container.pack(fill=tk.BOTH, expand=True)
        self._crear_header(container)
        # El pie se empaqueta ANTES que el contenido central y con
        # side=BOTTOM: así reserva su franja fija en la parte inferior de
        # la ventana y el `content` de abajo (que sí se expande) solo
        # ocupa el espacio que queda en medio, sin taparlo.
        self._crear_footer(container)

        content = ttk.Frame(container)
        content.pack(fill=tk.BOTH, expand=True, pady=(16, 0))
        content.columnconfigure(0, weight=4, minsize=380)
        content.columnconfigure(1, weight=5, minsize=460)
        content.rowconfigure(0, weight=1)
        self._crear_panel_izquierdo(content)
        self._crear_panel_derecho(content)

    def _crear_footer(self, parent):
        """Pie de página fijo al fondo de la ventana: logo de marca en
        miniatura junto al aviso de derechos reservados, para dejar claro
        que la app tiene dueño y licencia y no se puede redistribuir."""
        footer = ttk.Frame(parent)
        footer.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Separator(footer, orient="horizontal").pack(fill=tk.X, pady=(0, 8))

        footer_row = ttk.Frame(footer)
        footer_row.pack(fill=tk.X)

        logo_footer = self._cargar_logo_marca(LOGO_MARCA_FOOTER_NAME)
        if logo_footer is not None:
            ttk.Label(footer_row, image=logo_footer, style="TLabel").pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(
            footer_row,
            text=obtener_aviso_derechos(),
            style="Footer.TLabel",
            wraplength=920,
            justify=tk.LEFT,
        ).pack(side=tk.LEFT, anchor=tk.W)

    def _crear_header(self, parent):
        """Cabecera de la ventana: título de la app, subtítulo, y la barra
        oscura con el estado de la licencia (o la cuenta regresiva de la
        demo), el interruptor de modo oscuro y los botones "Probar demo
        gratis" (solo si aplica, ver `_actualizar_boton_demo`), "Verificar
        licencia" / "Comprar licencia" / "Cómo usar" (este último abre el
        tutorial y también se registra como objetivo del propio tutorial)."""
        paleta = self._paleta()
        wrapper = ttk.Frame(parent)
        wrapper.pack(fill=tk.X)

        title_frame = ttk.Frame(wrapper)
        title_frame.pack(fill=tk.X)

        title_row = ttk.Frame(title_frame)
        title_row.pack(fill=tk.X, anchor=tk.W)

        logo_header = self._cargar_logo_marca(ICON_HEADER_NAME)
        if logo_header is not None:
            ttk.Label(title_row, image=logo_header, style="TLabel").pack(side=tk.LEFT, padx=(0, 12))

        title_textos = ttk.Frame(title_row)
        title_textos.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(title_textos, text=f"{APP_NAME} {APP_VERSION}", style="Titulo.TLabel").pack(anchor=tk.W)
        ttk.Label(
            title_textos,
            text="Organiza tus archivos por categorías, fechas y reglas inteligentes.",
            style="Subtitulo.TLabel",
        ).pack(anchor=tk.W, pady=(4, 0))

        license_bar = tk.Frame(wrapper, bg=paleta["bg_header"], padx=16, pady=12)
        license_bar.pack(fill=tk.X, pady=(14, 0))
        self._license_bar = license_bar
        self._license_label = tk.Label(
            license_bar,
            textvariable=self.status_text,
            bg=paleta["bg_header"],
            fg=paleta["fg_header"],
            font=(FONT_UI, _fs(10), "bold"),
        )
        self._license_label.pack(side=tk.LEFT)

        for text, command in [
            ("Verificar licencia", self.verificar_licencia),
            ("Comprar licencia", self.comprar_licencia),
            ("Cómo usar", self.iniciar_tutorial),
        ]:
            btn = ttk.Button(license_bar, text=text, command=command, style="Secondary.TButton")
            btn.pack(side=tk.RIGHT, padx=(8, 0))
            if text == "Cómo usar":
                self._tutorial_targets["ayuda"] = (btn, None)
                self._btn_como_usar = btn
            else:
                self._buttons.append(btn)

        # "Probar demo gratis": solo se muestra si no hay licencia y este equipo nunca usó
        # la demo (`_actualizar_boton_demo` lo muestra u oculta cuando cambia la licencia).
        self._btn_demo = ttk.Button(
            license_bar, text="🎁 Probar demo gratis", command=self.iniciar_demo, style="Accent.TButton"
        )
        self._buttons.append(self._btn_demo)

        modo_oscuro_check = ttk.Checkbutton(
            license_bar,
            text="🌙 Modo oscuro",
            variable=self.modo_oscuro,
            command=self._cambiar_tema,
            style="HeaderCheck.TCheckbutton",
        )
        modo_oscuro_check.pack(side=tk.RIGHT, padx=(8, 0))

    def _crear_panel_izquierdo(self, parent):
        """Columna izquierda: selectores de carpeta origen/destino, las
        casillas de opciones (por categoría, por fecha, detectar recibos,
        eliminar duplicados, mover en vez de copiar, eliminar carpetas
        vacías del origen), el filtro por tipo de archivo, la tarjeta
        "Cuarentena de duplicados" y las tarjetas de estadísticas. Todo va
        dentro de un
        `Canvas` con scroll propio, porque en pantallas pequeñas el
        contenido puede no caber completo."""
        paleta = self._paleta()
        left_host = ttk.Frame(parent, style="ScrollHost.TFrame")
        left_host.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left_host.columnconfigure(0, weight=1)
        left_host.rowconfigure(0, weight=1)

        self._left_scroll_canvas = tk.Canvas(
            left_host, highlightthickness=0, background=paleta["bg_app"], yscrollincrement=self._scroll_unit_px()
        )
        left_scrollbar = ttk.Scrollbar(left_host, orient="vertical", command=self._left_scroll_canvas.yview)
        self._left_scroll_canvas.configure(yscrollcommand=left_scrollbar.set)
        self._left_scroll_canvas.grid(row=0, column=0, sticky="nsew")
        left_scrollbar.grid(row=0, column=1, sticky="ns", padx=(8, 0))

        scroll_body = ttk.Frame(self._left_scroll_canvas)
        self._left_scroll_window = self._left_scroll_canvas.create_window((0, 0), window=scroll_body, anchor="nw")
        scroll_body.bind("<Configure>", self._actualizar_scroll_panel_izquierdo)
        self._left_scroll_canvas.bind("<Configure>", self._ajustar_ancho_panel_izquierdo)
        self._left_scroll_canvas.bind("<Enter>", self._activar_scroll_panel_izquierdo)
        self._left_scroll_canvas.bind("<Leave>", self._desactivar_scroll_panel_izquierdo)

        left_panel = ttk.LabelFrame(scroll_body, text="Configuración", padding=18, style="Card.TLabelframe")
        left_panel.pack(fill=tk.X, expand=True)

        dir_frame = ttk.Frame(left_panel)
        dir_frame.pack(fill=tk.X, pady=(0, 18))
        self._crear_selector_directorio(
            dir_frame, "Directorio de origen", self.directorio_origen, self.seleccionar_origen, "origen"
        )
        self._crear_selector_directorio(
            dir_frame, "Directorio de destino", self.directorio_destino, self.seleccionar_destino, "destino"
        )

        opts_frame = ttk.LabelFrame(left_panel, text="Opciones", padding=14, style="Card.TLabelframe")
        opts_frame.pack(fill=tk.X, pady=(0, 18))
        self._tutorial_targets["opciones"] = (opts_frame, "left")
        for text, variable in [
            ("Organizar por categorías", self.organizar_por_categoria),
            ("Crear carpetas por a\u00f1o y mes", self.organizar_por_fecha),
            ("Detectar recibos en imágenes", self.detectar_recibos),
            ("Eliminar archivos duplicados", self.eliminar_duplicados),
            ("Mover archivos en lugar de copiar", self.mover_en_vez_de_copiar),
            ("Eliminar carpetas vacías del origen (solo al mover)", self.eliminar_carpetas_vacias),
        ]:
            widget = ttk.Checkbutton(opts_frame, text=text, variable=variable)
            widget.pack(anchor=tk.W, pady=3)
            if variable is self.eliminar_duplicados:
                self._feature_controls["remove_duplicates"] = widget
            elif variable is self.mover_en_vez_de_copiar:
                self._feature_controls["move_files"] = widget

        tipo_frame = ttk.LabelFrame(opts_frame, text="Filtro de archivos", padding=10, style="Card.TLabelframe")
        tipo_frame.pack(fill=tk.X, pady=(12, 0))
        self._tutorial_targets["filtro"] = (tipo_frame, "left")
        self._feature_controls["type_filter"] = ttk.Checkbutton(
            tipo_frame,
            text="Organizar todos los tipos de archivo",
            variable=self.organizar_todos,
            command=self.actualizar_disponibilidad_tipo,
        )
        self._feature_controls["type_filter"].pack(anchor=tk.W)

        selector = ttk.Frame(tipo_frame)
        selector.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(selector, text="Solo esta extensión:").pack(side=tk.LEFT, padx=(18, 8))
        self.combo_tipo = ttk.Combobox(selector, textvariable=self.tipo_archivo_seleccionado, state="readonly", width=14)
        self.combo_tipo["values"] = self.organizador.obtener_todas_extensiones()
        if self.combo_tipo["values"]:
            self.combo_tipo.set(self.combo_tipo["values"][0])
        self.combo_tipo.pack(side=tk.LEFT)
        self.actualizar_disponibilidad_tipo()

        # --- Cuarentena de duplicados: borrado automático + botón para vaciarla ---
        cuarentena_frame = ttk.LabelFrame(
            left_panel, text="Cuarentena de duplicados", padding=14, style="Card.TLabelframe"
        )
        cuarentena_frame.pack(fill=tk.X, pady=(0, 18))
        ttk.Label(
            cuarentena_frame,
            text="Los duplicados que la app aparta al mover archivos se guardan aquí y ocupan espacio en disco.",
            wraplength=380,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 8))
        ttk.Checkbutton(
            cuarentena_frame,
            text=f"Borrar automáticamente lo de más de {CUARENTENA_DIAS_MAX} días",
            variable=self.purga_automatica_cuarentena,
            command=self._guardar_preferencia_purga_cuarentena,
        ).pack(anchor=tk.W, pady=(0, 8))
        btn_vaciar_cuarentena = ttk.Button(
            cuarentena_frame,
            text="Vaciar cuarentena ahora",
            command=self.vaciar_cuarentena,
            style="Secondary.TButton",
        )
        btn_vaciar_cuarentena.pack(anchor=tk.W)
        self._buttons.append(btn_vaciar_cuarentena)

        stats_frame = ttk.LabelFrame(left_panel, text="Estadísticas", padding=14, style="Card.TLabelframe")
        stats_frame.pack(fill=tk.X)
        stats_grid = ttk.Frame(stats_frame)
        stats_grid.pack(fill=tk.X)
        stats_grid.columnconfigure(0, weight=1)
        stats_grid.columnconfigure(1, weight=1)
        self._crear_stat_card(stats_grid, 0, 0, "Archivos totales", self.estadisticas["total"])
        self._crear_stat_card(stats_grid, 0, 1, "Procesados", self.estadisticas["procesados"])
        self._crear_stat_card(stats_grid, 1, 0, "Duplicados", self.estadisticas["duplicados"])
        self._crear_stat_card(stats_grid, 1, 1, "Categorías", self.estadisticas["categorias"])

    def _crear_panel_derecho(self, parent):
        """Columna derecha: aviso de ventas/activación, el panel de
        facturas (`_crear_panel_facturas`), el registro de actividad con
        colores por tipo de mensaje, la barra de progreso, y los botones
        de acción principales (iniciar, analizar, cancelar, deshacer,
        limpiar registro, salir). También con scroll propio."""
        paleta = self._paleta()
        right_host = ttk.Frame(parent, style="ScrollHost.TFrame")
        right_host.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right_host.columnconfigure(0, weight=1)
        right_host.rowconfigure(0, weight=1)

        self._right_scroll_canvas = tk.Canvas(
            right_host, highlightthickness=0, background=paleta["bg_app"], yscrollincrement=self._scroll_unit_px()
        )
        right_scrollbar = ttk.Scrollbar(right_host, orient="vertical", command=self._right_scroll_canvas.yview)
        self._right_scroll_canvas.configure(yscrollcommand=right_scrollbar.set)
        self._right_scroll_canvas.grid(row=0, column=0, sticky="nsew")
        right_scrollbar.grid(row=0, column=1, sticky="ns", padx=(8, 0))

        scroll_body = ttk.Frame(self._right_scroll_canvas)
        self._right_scroll_window = self._right_scroll_canvas.create_window((0, 0), window=scroll_body, anchor="nw")
        scroll_body.bind("<Configure>", self._actualizar_scroll_panel_derecho)
        self._right_scroll_canvas.bind("<Configure>", self._ajustar_ancho_panel_derecho)
        self._right_scroll_canvas.bind("<Enter>", self._activar_scroll_panel_derecho)
        self._right_scroll_canvas.bind("<Leave>", self._desactivar_scroll_panel_derecho)

        right_panel = scroll_body

        checkout_frame = ttk.LabelFrame(right_panel, text="Ventas y activación", padding=14, style="Card.TLabelframe")
        checkout_frame.pack(fill=tk.X, pady=(0, 14))
        ttk.Label(
            checkout_frame,
            text="Selecciona la licencia que prefieras y completa tu compra para desbloquear la app.",
            wraplength=620,
            justify=tk.LEFT,
        ).pack(anchor=tk.W)

        self._crear_panel_facturas(right_panel)

        log_frame = ttk.LabelFrame(right_panel, text="Registro de actividad", padding=14, style="Card.TLabelframe")
        log_frame.pack(fill=tk.BOTH, expand=True)
        self.texto_log = scrolledtext.ScrolledText(
            log_frame,
            height=14,
            font=(FONT_MONO, _fs(9)),
            wrap=tk.WORD,
            bg=paleta["log_bg"],
            fg=paleta["text_primary"],
            insertbackground=paleta["text_primary"],
        )
        self.texto_log.pack(fill=tk.BOTH, expand=True)
        self.texto_log.tag_config("exito", foreground=paleta["log_exito"])
        self.texto_log.tag_config("error", foreground=paleta["log_error"])
        self.texto_log.tag_config("advertencia", foreground=paleta["log_advertencia"])
        self.texto_log.tag_config("info", foreground=paleta["log_info"])
        self.texto_log.tag_config("subtitulo", font=(FONT_MONO, _fs(9), "bold"))
        self._tutorial_targets["registro"] = (log_frame, "right")

        self.progreso = ttk.Progressbar(right_panel, mode="determinate")
        self.progreso.pack(fill=tk.X, pady=(14, 14))

        btn_frame = ttk.Frame(right_panel)
        btn_frame.pack(fill=tk.X, pady=(0, 6))
        btn_frame.columnconfigure(0, weight=1)
        btn_frame.columnconfigure(1, weight=1)
        button_specs = [
            ("Iniciar organización", self.iniciar_organizacion, "Primary.TButton", 0, 0),
            ("Analizar directorio", self.analizar_directorio, "Secondary.TButton", 0, 1),
            ("Limpiar registro", self.limpiar_log, "Secondary.TButton", 1, 0),
            ("Salir", self.salir, "Secondary.TButton", 1, 1),
        ]
        for text, command, style_name, row, column in button_specs:
            btn = ttk.Button(btn_frame, text=text, command=command, style=style_name, width=24)
            btn.grid(row=row, column=column, sticky="ew", padx=6, pady=6)
            self._buttons.append(btn)
            if text == "Analizar directorio":
                self._tutorial_targets["analizar"] = (btn, "right")
            elif text == "Iniciar organización":
                self._tutorial_targets["iniciar"] = (btn, "right")

        self._cancel_button = ttk.Button(
            btn_frame, text="Cancelar proceso", command=self.cancelar_organizacion,
            style="Secondary.TButton", width=24,
        )
        self._cancel_button.grid(row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=(0, 6))
        self._cancel_button.state(["disabled"])

        btn_deshacer = ttk.Button(
            btn_frame,
            text="Deshacer última organización",
            command=self.deshacer_ultima_organizacion,
            style="Secondary.TButton",
            width=24,
        )
        btn_deshacer.grid(row=3, column=0, columnspan=2, sticky="ew", padx=6, pady=(0, 6))
        self._buttons.append(btn_deshacer)
        self._feature_controls["undo_organization"] = btn_deshacer

        extras = [
            ("Vista previa", self.vista_previa, 4, 0),
            ("Historial", self.mostrar_historial, 4, 1),
            ("Reglas propias", self.editar_reglas, 5, 0),
        ]
        for text, command, row, column in extras:
            btn = ttk.Button(btn_frame, text=text, command=command, style="Secondary.TButton", width=24)
            btn.grid(row=row, column=column, sticky="ew", padx=6, pady=(0, 6))
            self._buttons.append(btn)
        self._boton_vigilancia = ttk.Button(
            btn_frame, text="Vigilar carpeta: no", command=self.alternar_vigilancia, style="Secondary.TButton", width=24
        )
        self._boton_vigilancia.grid(row=5, column=1, sticky="ew", padx=6, pady=(0, 6))
        self._buttons.append(self._boton_vigilancia)

    def _crear_panel_facturas(self, parent):
        """Panel "Extractor de facturas": botones para elegir facturas
        sueltas o una carpeta completa, exportar a CSV y limpiar
        resultados, más una tabla (`Treeview`) que muestra cada factura
        procesada con sus campos extraídos. Doble clic en una fila abre el
        detalle completo (`_mostrar_detalle_factura`)."""
        invoice_frame = ttk.LabelFrame(parent, text="Extractor de facturas", padding=14, style="Card.TLabelframe")
        invoice_frame.pack(fill=tk.BOTH, expand=False, pady=(0, 14))
        invoice_frame.columnconfigure(0, weight=1)
        invoice_frame.rowconfigure(1, weight=1)

        actions = ttk.Frame(invoice_frame)
        actions.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        for text, command in [
            ("Seleccionar facturas", self.seleccionar_facturas),
            ("Analizar carpeta", self.seleccionar_carpeta_facturas),
            ("Exportar CSV", self.exportar_facturas_csv),
            ("Exportar Excel", self.exportar_facturas_excel),
            ("Limpiar", self.limpiar_facturas_extraidas),
        ]:
            button = ttk.Button(actions, text=text, command=command, style="Secondary.TButton")
            button.pack(side=tk.LEFT, padx=(0, 8))
            self._buttons.append(button)
            self._invoice_buttons.append(button)

        columns = ("archivo", "proveedor", "numero", "fecha", "nit", "nit_verificacion", "total", "estado")
        table_frame = ttk.Frame(invoice_frame)
        table_frame.grid(row=1, column=0, sticky="nsew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

        self.invoice_tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=7)
        headings = {
            "archivo": "Archivo",
            "proveedor": "Proveedor",
            "numero": "Factura",
            "fecha": "Fecha",
            "nit": "NIT/ID",
            "nit_verificacion": "Dígito NIT",
            "total": "Total",
            "estado": "Estado",
        }
        widths = {
            "archivo": 150,
            "proveedor": 160,
            "numero": 90,
            "fecha": 80,
            "nit": 110,
            "nit_verificacion": 80,
            "total": 100,
            "estado": 80,
        }
        for column in columns:
            self.invoice_tree.heading(column, text=headings[column])
            # Columnas ajustables con el mouse; el ancho mínimo evita que se oculten.
            self.invoice_tree.column(column, width=widths[column], minwidth=60, stretch=column in {"archivo", "proveedor"})
        self.invoice_tree.grid(row=0, column=0, sticky="nsew")
        self.invoice_tree.bind("<Double-1>", self._mostrar_detalle_factura)
        self.invoice_tree.tag_configure("revisar", foreground=self._paleta()["log_advertencia"])
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.invoice_tree.yview)
        scroll_x = ttk.Scrollbar(table_frame, orient="horizontal", command=self.invoice_tree.xview)
        self.invoice_tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=scroll_x.set)
        scrollbar.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        # Texto completo de la celda al pasar el mouse (las columnas angostas lo cortan).
        self._tooltip_facturas = TooltipCelda(self.invoice_tree, self._paleta)

    def _crear_selector_directorio(self, parent, label, variable, command, tutorial_key=None):
        """Widget reutilizable: una etiqueta, un campo de texto (con la
        ruta elegida) y un botón "Examinar" que abre el diálogo del
        sistema. Se usa tanto para el origen como para el destino."""
        ttk.Label(parent, text=label, font=(FONT_UI, _fs(10), "bold")).pack(anchor=tk.W, pady=(0, 6))
        row = ttk.Frame(parent)
        row.pack(fill=tk.X, pady=(0, 10))
        ttk.Entry(row, textvariable=variable).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        button = ttk.Button(row, text="Examinar", command=command, style="Secondary.TButton")
        button.pack(side=tk.RIGHT)
        if tutorial_key:
            self._tutorial_targets[tutorial_key] = (row, "left")

    def iniciar_tutorial(self):
        """Abre una guía visual paso a paso sin modificar ninguna configuración."""
        try:
            if self._tutorial_overlay is not None:
                self._cerrar_tutorial()
            self._tutorial_step_index = 0
            self._mostrar_paso_tutorial()
        except tk.TclError as exc:
            self._cerrar_tutorial()
            DialogosTema.showerror(
                "No se pudo abrir el tutorial",
                f"Ocurrió un problema al mostrar la guía: {exc}",
                parent=self,
            )

    def _pasos_tutorial(self):
        """Contenido del tutorial: una lista de pasos, cada uno con la
        clave del control al que apunta (debe existir en
        `self._tutorial_targets`, registrado al construir los widgets),
        un título y el texto explicativo. Para agregar o editar un paso
        del tutorial, se edita esta lista."""
        return [
            (
                "ayuda",
                "Guía de uso",
                "Este recorrido explica el flujo completo. Puedes abrirlo cuando quieras desde «Cómo usar» o con F1. "
                "No cambiará tus archivos ni tu configuración.",
            ),
            (
                "origen",
                "1. Elige la carpeta de origen",
                "Pulsa «Examinar» y selecciona la carpeta que contiene los archivos por ordenar. "
                "La aplicación revisa también sus subcarpetas.",
            ),
            (
                "destino",
                "2. Indica el destino",
                "Puedes seleccionar la misma carpeta de origen para organizar sus archivos en subcarpetas, "
                "o una carpeta independiente para conservarlos separados. Las carpetas no pueden contenerse entre sí.",
            ),
            (
                "opciones",
                "3. Ajusta las reglas",
                "Marca las reglas que necesites: categorías, carpetas por año y mes, detección de recibos, "
                "duplicados o mover en lugar de copiar. Si no estás seguro, deja los valores iniciales.",
            ),
            (
                "filtro",
                "4. Filtra por tipo si hace falta",
                "Por defecto se organizan todos los tipos. Desmarca esa opción para elegir una única extensión, "
                "por ejemplo .pdf o .jpg.",
            ),
            (
                "analizar",
                "5. Analiza antes de ejecutar",
                "«Analizar directorio» cuenta y revisa los archivos sin organizarlos. Úsalo para confirmar que "
                "elegiste la carpeta correcta y revisar el registro.",
            ),
            (
                "iniciar",
                "6. Inicia la organización",
                "Cuando estés conforme, pulsa «Iniciar organización». Sigue el progreso y usa «Cancelar proceso» "
                "si necesitas detener la tarea. La opción de deshacer permite revertir la última organización "
                "cuando está disponible.",
            ),
            (
                "registro",
                "7. Revisa el resultado",
                "El registro muestra cada acción, advertencia o error. Al terminar, verifica aquí el resumen "
                "antes de cerrar la aplicación.",
            ),
        ]

    def _revelar_objetivo_tutorial(self, widget, panel):
        """Si el control que este paso del tutorial señala está en un
        panel con scroll (izquierdo o derecho) y no es visible en este
        momento, desplaza ese panel para dejarlo a la vista antes de
        mostrar el globo de ayuda."""
        canvas = None
        if panel == "left":
            canvas = self._left_scroll_canvas
        elif panel == "right":
            canvas = self._right_scroll_canvas
        if canvas is None:
            return
        self.update_idletasks()
        visible_top = canvas.winfo_rooty()
        visible_bottom = visible_top + canvas.winfo_height()
        if widget.winfo_rooty() < visible_top or widget.winfo_rooty() + widget.winfo_height() > visible_bottom:
            region = canvas.bbox("all")
            if region and region[3] > canvas.winfo_height():
                relative_y = widget.winfo_rooty() - visible_top + canvas.canvasy(0)
                fraction = max(0, min(1, (relative_y - canvas.winfo_height() * 0.2) / region[3]))
                canvas.yview_moveto(fraction)
                self.update_idletasks()

    def _mostrar_paso_tutorial(self):
        """Dibuja el paso actual del tutorial: se asegura de que el
        control señalado esté visible, lo resalta con un borde especial,
        y abre (o reemplaza) una ventana flotante con el título, la
        explicación y los botones Anterior/Siguiente, posicionada junto al
        control (a su derecha, o a la izquierda si no cabe a la derecha)."""
        pasos = self._pasos_tutorial()
        key, title, message = pasos[self._tutorial_step_index]
        target, panel = self._tutorial_targets.get(key, (self, None))
        self._revelar_objetivo_tutorial(target, panel)
        self.update_idletasks()

        if self._tutorial_overlay is not None:
            self._tutorial_overlay.destroy()
        self._restaurar_resaltado_tutorial()
        self._resaltar_objetivo_tutorial(target)

        paleta = self._paleta()
        overlay = tk.Toplevel(self)
        self._tutorial_overlay = overlay
        overlay.title("Tutorial de FileSync Pro")
        overlay.transient(self)
        overlay.resizable(False, False)
        overlay.configure(background=paleta["bg_card"])
        aplicar_barra_titulo(overlay, self._paleta() is TEMA_OSCURO)
        overlay.protocol("WM_DELETE_WINDOW", self._cerrar_tutorial)
        overlay.bind("<Escape>", lambda _: self._cerrar_tutorial())

        content = tk.Frame(overlay, background=paleta["bg_card"], padx=18, pady=16)
        content.pack(fill=tk.BOTH, expand=True)
        tk.Label(
            content,
            text="➜  Control señalado",
            background=paleta["bg_card"],
            foreground=paleta["accent"],
            font=(FONT_UI, _fs(9), "bold"),
        ).pack(anchor=tk.W)
        tk.Label(
            content,
            text=title,
            background=paleta["bg_card"],
            foreground=paleta["text_primary"],
            font=(FONT_UI, _fs(13), "bold"),
        ).pack(anchor=tk.W, pady=(6, 8))
        tk.Label(
            content,
            text=message,
            background=paleta["bg_card"],
            foreground=paleta["text_muted"],
            font=(FONT_UI, _fs(10)),
            wraplength=390,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, fill=tk.X)

        actions = tk.Frame(content, background=paleta["bg_card"])
        actions.pack(fill=tk.X, pady=(16, 0))
        tk.Label(
            actions,
            text=f"Paso {self._tutorial_step_index + 1} de {len(pasos)}",
            background=paleta["bg_card"],
            foreground=paleta["text_secondary"],
            font=(FONT_UI, _fs(9), "bold"),
        ).pack(side=tk.LEFT)
        boton_opciones = {
            "bg": paleta["btn_bg"],
            "fg": paleta["text_primary"],
            "activebackground": paleta["btn_bg_hover"],
            "activeforeground": paleta["text_primary"],
            "highlightbackground": paleta["border"],
            "relief": "flat",
            "borderwidth": 1,
        }
        def crear_boton(texto, comando):
            if IS_MAC:
                # El `tk.Button` clásico de macOS (Aqua) ignora los colores de
                # fondo y deja el texto ilegible en modo oscuro: se usa el
                # botón ttk (tema clam) que ya respeta la paleta de la app.
                return ttk.Button(actions, text=texto, command=comando, style="Secondary.TButton")
            return tk.Button(actions, text=texto, command=comando, **boton_opciones)

        if self._tutorial_step_index > 0:
            crear_boton("‹ Anterior", lambda: self._cambiar_paso_tutorial(-1)).pack(side=tk.RIGHT)
        next_label = "Finalizar" if self._tutorial_step_index == len(pasos) - 1 else "Siguiente ›"
        crear_boton(next_label, lambda: self._cambiar_paso_tutorial(1)).pack(side=tk.RIGHT, padx=(0, 8))

        overlay.update_idletasks()
        target_x, target_y = target.winfo_rootx(), target.winfo_rooty()
        popup_width, popup_height = overlay.winfo_reqwidth(), overlay.winfo_reqheight()
        screen_width, screen_height = overlay.winfo_screenwidth(), overlay.winfo_screenheight()
        preferred_x = target_x + target.winfo_width() + 16
        if preferred_x + popup_width > screen_width - 16:
            preferred_x = target_x - popup_width - 16
        popup_x = max(16, min(screen_width - popup_width - 16, preferred_x))
        popup_y = max(16, min(screen_height - popup_height - 48, target_y))
        overlay.geometry(f"+{popup_x}+{popup_y}")
        overlay.lift()
        overlay.focus_set()

    def _resaltar_objetivo_tutorial(self, target):
        """Cambia el estilo visual del control señalado para que resalte
        (borde de color), recordando su estilo original para poder
        restaurarlo después con `_restaurar_resaltado_tutorial`."""
        try:
            previous_style = target.cget("style")
            widget_class = target.winfo_class()
            if widget_class == "TButton":
                tutorial_style = "TutorialFocus.TButton"
            elif widget_class == "TLabelframe":
                tutorial_style = "TutorialFocus.TLabelframe"
            else:
                tutorial_style = "TutorialFocus.TFrame"
            target.configure(style=tutorial_style)
            self._tutorial_target_style = (target, previous_style)
        except tk.TclError:
            self._tutorial_target_style = None

    def _restaurar_resaltado_tutorial(self):
        """Quita el resaltado del control anteriormente señalado,
        devolviéndole su estilo original."""
        if self._tutorial_target_style is None:
            return
        target, previous_style = self._tutorial_target_style
        try:
            target.configure(style=previous_style)
        except tk.TclError:
            pass
        self._tutorial_target_style = None

    def _cambiar_paso_tutorial(self, direction):
        """Avanza (+1) o retrocede (-1) un paso del tutorial. Si se avanza
        más allá del último paso, se cierra el tutorial en vez de fallar."""
        next_index = self._tutorial_step_index + direction
        if next_index >= len(self._pasos_tutorial()):
            self._cerrar_tutorial()
            return
        if next_index >= 0:
            self._tutorial_step_index = next_index
            self._mostrar_paso_tutorial()

    def _cerrar_tutorial(self):
        """Cierra la ventana flotante del tutorial (si está abierta) y
        quita cualquier resaltado que hubiera quedado activo."""
        if self._tutorial_overlay is not None:
            self._tutorial_overlay.destroy()
            self._tutorial_overlay = None
        self._restaurar_resaltado_tutorial()

    @staticmethod
    def _crear_stat_card(parent, row, column, label, variable):
        """Tarjeta pequeña con una etiqueta y un valor grande, usada en la
        sección de "Estadísticas" (total, procesados, duplicados, categorías)."""
        card = ttk.Frame(parent, padding=(12, 10), style="StatCard.TFrame")
        card.grid(row=row, column=column, sticky="ew", padx=6, pady=6)
        ttk.Label(card, text=label, style="StatLabel.TLabel").pack(anchor=tk.W)
        ttk.Label(card, textvariable=variable, style="StatValue.TLabel").pack(anchor=tk.W, pady=(6, 0))

    # --- Mecánica de scroll de los paneles izquierdo/derecho ---
    # Cada panel es un Canvas con una sola "ventana" adentro (el contenido
    # real). Estos métodos, repetidos en pareja para cada panel, mantienen
    # el área de scroll actualizada cuando cambia el contenido
    # (_actualizar_scroll_*), hacen que el contenido ocupe todo el ancho
    # disponible (_ajustar_ancho_*), y activan/desactivan el scroll con la
    # rueda del mouse solo cuando el cursor está sobre ese panel en
    # concreto (_activar_/_desactivar_scroll_*), para que mover la rueda
    # sobre el panel izquierdo no desplace por accidente el derecho.
    def _actualizar_scroll_panel_izquierdo(self, _event=None):
        """Recalcula el área desplazable del panel izquierdo cuando cambia su contenido."""
        if self._left_scroll_canvas is None:
            return
        self._left_scroll_canvas.configure(scrollregion=self._left_scroll_canvas.bbox("all"))

    def _ajustar_ancho_panel_izquierdo(self, event):
        """Hace que el contenido del panel izquierdo ocupe todo el ancho del canvas al redimensionar."""
        if self._left_scroll_canvas is None or self._left_scroll_window is None:
            return
        self._left_scroll_canvas.itemconfigure(self._left_scroll_window, width=event.width)

    def _activar_scroll_panel_izquierdo(self, _event=None):
        """El cursor entró al panel izquierdo: la rueda del mouse pasa a desplazarlo a él."""
        self._scroll_activo_canvas = self._left_scroll_canvas
        self.bind_all("<MouseWheel>", self._scroll_panel_mousewheel)

    def _desactivar_scroll_panel_izquierdo(self, _event=None):
        """El cursor salió del panel izquierdo: la rueda deja de desplazarlo."""
        self._scroll_activo_canvas = None
        self.unbind_all("<MouseWheel>")

    def _actualizar_scroll_panel_derecho(self, _event=None):
        """Recalcula el área desplazable del panel derecho cuando cambia su contenido."""
        if self._right_scroll_canvas is None:
            return
        self._right_scroll_canvas.configure(scrollregion=self._right_scroll_canvas.bbox("all"))

    def _ajustar_ancho_panel_derecho(self, event):
        """Hace que el contenido del panel derecho ocupe todo el ancho del canvas al redimensionar."""
        if self._right_scroll_canvas is None or self._right_scroll_window is None:
            return
        self._right_scroll_canvas.itemconfigure(self._right_scroll_window, width=event.width)

    def _activar_scroll_panel_derecho(self, _event=None):
        """El cursor entró al panel derecho: la rueda del mouse pasa a desplazarlo a él."""
        self._scroll_activo_canvas = self._right_scroll_canvas
        self.bind_all("<MouseWheel>", self._scroll_panel_mousewheel)

    def _desactivar_scroll_panel_derecho(self, _event=None):
        """El cursor salió del panel derecho: la rueda deja de desplazarlo."""
        self._scroll_activo_canvas = None
        self.unbind_all("<MouseWheel>")

    @staticmethod
    def _scroll_unit_px():
        """Píxeles que mide una "unidad" de scroll en los dos paneles con
        scroll. En Windows es 0, que en Tk significa "un décimo del alto
        visible" (lo que siempre se usó); en macOS se fija a un valor pequeño
        porque el trackpad genera muchos eventos seguidos (ver
        `_scroll_panel_mousewheel`)."""
        return MAC_SCROLL_UNIT_PX if IS_MAC else 0

    def _scroll_panel_mousewheel(self, event):
        """Desplaza con la rueda del mouse el panel que esté "activo" en
        este momento (sobre el que está el cursor)."""
        canvas = self._scroll_activo_canvas
        if canvas is None:
            return
        if IS_MAC:
            # macOS entrega deltas pequeños y proporcionales a la velocidad del
            # gesto: se usa el delta tal cual (sobre unidades de
            # `_scroll_unit_px` píxeles) en vez de un paso fijo por evento.
            canvas.yview_scroll(-event.delta, "units")
            return
        delta = -1 if event.delta > 0 else 1
        canvas.yview_scroll(delta, "units")

    def actualizar_estado_licencia(self):
        """Refresca el texto de la barra de licencia (en la cabecera) y
        vuelve a aplicar las restricciones del plan actual sobre los
        controles de la interfaz. Se llama cada vez que el estado de la
        licencia pudo haber cambiado (al iniciar, tras activar/verificar,
        tras consultar a Make, al empezar o gastar la demo...). Con la demo
        en curso muestra lo que le queda (archivos, facturas y tiempo).
        También corrige de una vez
        el estado si la suscripción ya venció pero seguía marcada como
        activa."""
        state = self.license_manager.state
        if state.get("status") == "active" and self.license_manager.is_subscription_expired():
            self.license_manager.set_validation_status("inactive")
            state = self.license_manager.state
        self.subscription_id.set(state.get("subscription_id", ""))
        self.subscription_email.set(state.get("subscription_email", ""))
        self.subscription_plan_code.set(state.get("subscription_plan_code", ""))
        access_mode = self.license_manager.local_unrestricted_access_mode()
        if access_mode == "developer":
            text = "Modo desarrollador activo | Pruebas locales"
        elif state.get("status") == "active":
            plan_name = self._nombre_plan(self._plan_code_activo())
            days_left = self.license_manager.days_until_block()
            if days_left is not None:
                text = f"{plan_name} activa | Se bloquea en {max(days_left, 0)} día(s)"
            else:
                text = f"{plan_name} activa | Dispositivo validado"
            text += self._monthly_quota_text()
        elif self.license_manager.is_demo_active():
            self._demo_estaba_activa = True
            demo = self.license_manager.demo_info()
            text = (
                f"Demo: todas las funciones | Quedan {demo['files_left']} de {DEMO_ARCHIVOS} archivos "
                f"y {demo['invoices_left']} de {DEMO_FACTURAS} facturas | {self._texto_tiempo_demo(demo)}"
            )
        elif state.get("subscription_email"):
            text = f"Compra en proceso | Licencia {self._nombre_plan(self._plan_code_activo())}"
        elif self.license_manager.demo_info()["status"] == "exhausted":
            text = "Tu demo terminó | Compra una licencia para seguir usando la app"
            if (
                self.license_manager.demo_info()["expired"]
                and not getattr(self, "_aviso_demo_vencida_mostrado", False)
                and getattr(self, "_demo_estaba_activa", False)
            ):
                # Venció mientras la app estaba abierta: se avisa una vez (después de pintar).
                self._aviso_demo_vencida_mostrado = True
                self.after(200, self._avisar_demo_vencida)
        else:
            text = "Prueba la demo gratis o compra una licencia para desbloquear la app"
        self.status_text.set(text)
        self._actualizar_boton_demo()
        self._aplicar_restricciones_plan()
        self._programar_revision_demo()

    @staticmethod
    def _texto_tiempo_demo(demo):
        """"Termina en 5 h 20 min" a partir de los segundos que le quedan a la demo."""
        minutos = max(demo.get("seconds_left", 0), 0) // 60
        horas, minutos = divmod(minutos, 60)
        if horas:
            return f"Termina en {horas} h {minutos:02d} min"
        return f"Termina en {max(minutos, 1)} min"

    def _programar_revision_demo(self):
        """Con la demo en curso, refresca la barra cada minuto (cuenta regresiva) y,
        cuando se cumplen las 24 horas, la da por terminada aunque la app siga abierta
        (si hay una organización en curso, se espera a que termine)."""
        if getattr(self, "_revision_demo_programada", False):
            return
        if not self.license_manager.is_demo_active():
            return
        self._revision_demo_programada = True

        def _revisar():
            self._revision_demo_programada = False
            if self._run_in_progress:
                self._programar_revision_demo()
                return
            # Si ya se cumplieron las 24 horas, esto la da por terminada y avisa una vez.
            self.actualizar_estado_licencia()

        self.after(60_000, _revisar)

    def _avisar_demo_vencida(self):
        """Aviso único de que las 24 horas de la demo se cumplieron."""
        if self._dialogo_opciones(
            "Demo",
            "Tu demo de 24 horas terminó",
            "Esperamos que hayas podido ver todo lo que hace FileSync Pro.\n\n"
            "Si organizaste archivos con la demo, todavía puedes deshacer esa organización.\n\n"
            "Con una licencia sigues usando todas las funciones sin límite de tiempo.",
            [("comprar", "Ver licencias", True), ("cerrar", "Cerrar", False)],
        ) == "comprar":
            self.comprar_licencia()

    def _actualizar_boton_demo(self):
        """Muestra el botón "Probar demo gratis" solo a quien no tiene licencia y nunca
        usó la demo en este equipo; en cualquier otro caso lo oculta."""
        if self._btn_demo is None:
            return
        if self.license_manager.demo_disponible():
            if not self._btn_demo.winfo_manager():
                opciones = {"side": tk.RIGHT, "padx": (8, 0)}
                if self._btn_como_usar is not None:
                    opciones["after"] = self._btn_como_usar
                self._btn_demo.pack(**opciones)
        else:
            self._btn_demo.pack_forget()

    def _mostrar_avisos_licencia(self):
        """Muestra, como mucho una vez por cada fecha de vencimiento (para
        no repetir el mismo aviso cada vez que se abre la app), una
        ventana de advertencia cuando quedan entre 4-7 días o 0-3 días
        para que la suscripción se bloquee. Se llama poco después de
        arrancar (ver `after(700, ...)` en `__init__`)."""
        if self.license_manager.has_local_unrestricted_access():
            return
        if self.license_manager.state.get("status") != "active":
            return

        expires_at = self.license_manager.state.get("subscription_expires_at", "").strip()
        days_left = self.license_manager.days_until_block()
        if not expires_at or days_left is None:
            return

        plan_name = self._nombre_plan(self.license_manager.state.get("subscription_plan_code", ""))
        email = self.license_manager.state.get("email", "tu cuenta")

        if 4 <= days_left <= 7 and self.license_manager.state.get("subscription_warning_7_for") != expires_at:
            self.license_manager.state["subscription_warning_7_for"] = expires_at
            self.license_manager._save_state()
            DialogosTema.showwarning(
                "Aviso de licencia",
                f"A la {plan_name} de {email} le quedan {days_left} días.\n\n"
                "Cuando se cumplan los 30 días sin renovar, se bloquearán las funciones de esa licencia.",
            )
            return

        if 0 <= days_left <= 3 and self.license_manager.state.get("subscription_warning_3_for") != expires_at:
            self.license_manager.state["subscription_warning_3_for"] = expires_at
            self.license_manager._save_state()
            DialogosTema.showwarning(
                "Aviso de licencia",
                f"A la {plan_name} de {email} le quedan {days_left} días.\n\n"
                "Faltan 3 días o menos para que se bloqueen las funciones de esa licencia si no se renueva el pago.",
            )

    # Mínimo entre dos revisiones automáticas de la licencia, salgan bien o mal.
    # Sin esta espera, sin internet cada cambio de foco volvía a intentar
    # (congelando la ventana hasta 15 s y gastando créditos de Make).
    INTERVALO_SYNC_LICENCIA = 12 * 60 * 60

    def _al_enfocar_ventana(self, event):
        """`<FocusIn>` llega por cada widget que recibe el foco; solo interesa
        cuando la ventana principal vuelve a primer plano."""
        if event.widget is self:
            self._sincronizar_licencia_silenciosa()

    def _sincronizar_licencia_silenciosa(self, forzar_intento=False):
        """Revisión automática de la licencia (al abrir la app y al volver a
        la ventana), sin bloquear la interfaz.

        - Corre la consulta en un hilo; la ventana sigue respondiendo.
        - Espera al menos `INTERVALO_SYNC_LICENCIA` entre intentos, fallen o no.
        - Consulta a Make solo si hace falta: cerca del vencimiento (lo decide
          `validate_license`) o si la licencia guardada no tiene respaldo
          firmado o el reloj se atrasó (`needs_online_check`)."""
        if self.license_manager.has_local_unrestricted_access():
            self.actualizar_estado_licencia()
            return
        state = self.license_manager.state
        if not (state.get("license_key") and state.get("email")):
            return
        if self.__dict__.get("_sync_licencia_en_curso"):
            return
        ahora = time.monotonic()
        ultimo = self.__dict__.get("_ultimo_sync_licencia")
        if not forzar_intento and ultimo is not None and ahora - ultimo < self.INTERVALO_SYNC_LICENCIA:
            return
        self._ultimo_sync_licencia = ahora
        self._sync_licencia_en_curso = True
        email, license_key = state["email"], state["license_key"]
        forzar = self.license_manager.needs_online_check()
        device_id = self.license_manager.get_device_id()

        def trabajo():
            return self.api_client.validate_license(email, license_key, device_id, force=forzar)

        self._en_segundo_plano(trabajo, self._aplicar_sync_licencia, self._fallo_sync_licencia)

    def _fallo_sync_licencia(self, exc):
        """Sin conexión u otra falla: se deja todo como estaba y se reintenta
        en la próxima ventana de revisión."""
        self._sync_licencia_en_curso = False
        LOGGER.info("Revisión automática de licencia sin éxito: %s", exc)
        self.actualizar_estado_licencia()

    def _aplicar_sync_licencia(self, response):
        """Guarda el resultado de la revisión automática (hilo de la ventana)."""
        self._sync_licencia_en_curso = False
        state = self.license_manager.state
        if response.get("status") == "active":
            self.license_manager.activate_local(
                state.get("email", ""),
                response.get("license_key", state.get("license_key", "")),
                subscription_id=response.get("subscription_id", state.get("subscription_id", "")),
                subscription_plan_code=response.get("plan_code", state.get("subscription_plan_code", "")),
                subscription_expires_at=response.get("next_payment_date", state.get("subscription_expires_at", "")),
                proof=response.get("proof"),
            )
        else:
            self.license_manager.set_validation_status("inactive")
        self.actualizar_estado_licencia()

    def _registrar_licencia_confirmada(
        self,
        email,
        license_key,
        subscription_id="",
        subscription_plan_code="",
        subscription_expires_at="",
    ):
        """Activa formalmente una licencia en Make (canjea el código y lo
        liga a este equipo; con `MakeCodeLicenseClient`, `license_key` es el
        código de activación) y, si sale bien, guarda el resultado
        localmente. Devuelve `(True, "")` si se activó, o
        `(False, mensaje_de_error)` si no."""
        activation = self.api_client.activate_license(email, license_key, self.license_manager.get_device_id())
        if activation.get("status") != "active":
            return False, activation.get("message", "No se pudo activar la licencia en este equipo.")
        self.license_manager.activate_local(
            email,
            activation.get("license_key", license_key),
            subscription_id=activation.get("subscription_id", subscription_id),
            subscription_plan_code=activation.get("plan_code", subscription_plan_code),
            subscription_expires_at=activation.get("next_payment_date", subscription_expires_at),
            proof=activation.get("proof"),
        )
        return True, ""

    def actualizar_disponibilidad_tipo(self):
        """Habilita el selector de "solo esta extensión" únicamente
        cuando el plan lo permite y el usuario desmarcó "organizar todos
        los tipos"."""
        features = self._plan_features(self._plan_code_activo())
        if not features["type_filter"]:
            self.combo_tipo.configure(state="disabled")
            return
        self.combo_tipo.configure(state="disabled" if self.organizar_todos.get() else "readonly")

    def _cargar_configuracion_guardada(self, state):
        """Restaura en los controles de la interfaz la configuración
        (origen, destino, opciones) guardada de una corrida anterior que
        se está reanudando."""
        self.directorio_origen.set(str(state.get("origen", "")).strip())
        self.directorio_destino.set(str(state.get("destino", "")).strip())
        self.organizar_por_categoria.set(bool(state.get("organizar_por_categoria", True)))
        self.organizar_por_fecha.set(bool(state.get("organizar_por_fecha", True)))
        self.detectar_recibos.set(bool(state.get("detectar_recibos", True)))
        self.eliminar_duplicados.set(bool(state.get("eliminar_duplicados", True)))
        self.mover_en_vez_de_copiar.set(bool(state.get("mover_en_vez_de_copiar", True)))
        self.eliminar_carpetas_vacias.set(bool(state.get("eliminar_carpetas_vacias", False)))
        self.organizar_todos.set(bool(state.get("organizar_todos", True)))
        self.tipo_archivo_seleccionado.set(str(state.get("tipo_archivo", "")).strip())
        self.actualizar_disponibilidad_tipo()

    def _preparar_estado_visual_ejecucion(self, total_archivos, revisados=0, procesados=0, duplicados=0, categorias=0):
        """Actualiza las tarjetas de estadísticas y la barra de progreso
        con los números dados (se usa tanto al empezar una corrida nueva
        como al reanudar una, con los contadores ya avanzados)."""
        self.estadisticas["total"].set(str(total_archivos))
        self.estadisticas["procesados"].set(str(procesados))
        self.estadisticas["duplicados"].set(str(duplicados))
        self.estadisticas["categorias"].set(str(categorias))
        self.progreso.configure(maximum=max(total_archivos, 1), value=min(revisados, total_archivos))

    def _registrar_evento_recuperacion(
        self, journal_buffer, index, status, origen, destino="", categoria="", file_hash="", **extra
    ):
        """Agrega una línea al "diario" en memoria (`journal_buffer`) por
        cada archivo procesado, sin escribir a disco todavía (eso lo hace
        `_vaciar_buffer_recuperacion` en lotes, para no golpear el disco
        con cada archivo individual)."""
        payload = {
            "index": index,
            "status": status,
            "origen": str(origen),
            "destino": str(destino),
            "categoria": categoria,
            "hash": file_hash,
            "timestamp": dt.datetime.now(dt.UTC).replace(tzinfo=None).isoformat(),
        }
        payload.update(extra)
        journal_buffer.append(json.dumps(payload, ensure_ascii=False) + "\n")

    @staticmethod
    def _vaciar_buffer_recuperacion(journal_handle, journal_buffer, sincronizar=False):
        """Escribe a disco lo acumulado en el buffer del diario y lo vacía.

        Con `sincronizar=True` además fuerza la escritura física (`fsync`), de
        modo que ni un apagón borra esas líneas. Se sincroniza por lotes (y al
        terminar), porque hacerlo con cada archivo haría lentas las carpetas
        grandes; la línea "pending" previa a cada movimiento cubre el resto."""
        if journal_buffer:
            journal_handle.writelines(journal_buffer)
            journal_buffer.clear()
        journal_handle.flush()
        if sincronizar:
            try:
                os.fsync(journal_handle.fileno())
            except (OSError, ValueError):
                pass

    def _persistir_resumen_parcial(self, revisados):
        """Guarda el progreso general (`process_state.json`) cada cierto
        número de archivos o cada segundo como mucho (lo que ocurra
        primero), para no perder demasiado avance si la app se cierra a
        mitad de camino, sin tampoco escribir a disco constantemente."""
        if revisados <= 0:
            return
        ahora = time.monotonic()
        if revisados % self._recovery_batch_size != 0 and (ahora - self._last_recovery_update) < 1.0:
            return
        stats = self.organizador.estadisticas
        self.process_recovery.update_state(
            next_index=revisados,
            procesados=stats["procesados"],
            duplicados=stats["duplicados"],
            errores=stats["errores"],
            categorias_usadas=sorted(stats["categorias_usadas"]),
        )
        self._last_recovery_update = ahora

    def _ofrecer_reanudar_proceso(self):
        """Se llama poco después de abrir la app: si quedó guardada una
        organización que no terminó (interrumpida o en curso cuando se
        cerró la app), le pregunta al usuario si quiere continuarla,
        mostrando un resumen (origen, destino, cuánto ya se procesó,
        cuánto falta). Si acepta, delega en `_reanudar_organizacion_guardada`."""
        if self._run_in_progress:
            return
        state = self.process_recovery.load_state()
        if not state or state.get("status") not in {"running", "interrupted"}:
            return

        files = self.process_recovery.get_manifest_files(state)
        if not files:
            self.process_recovery.clear()
            return

        snapshot = self.process_recovery.rebuild_runtime_state(state)
        pendientes = max(len(files) - snapshot["next_index"], 0)
        if pendientes <= 0:
            self.process_recovery.clear()
            return

        tipo = "Todos" if state.get("organizar_todos", True) else (state.get("tipo_archivo") or "Filtro")
        mensaje = (
            "Encontramos una organización pendiente de la sesión anterior.\n\n"
            f"Origen: {state.get('origen', '')}\n"
            f"Destino: {state.get('destino', '')}\n"
            f"Tipo: {tipo}\n"
            f"Procesados antes del cierre: {snapshot['procesados']}\n"
            f"Pendientes por revisar: {pendientes}\n\n"
            "¿Deseas continuar desde el último punto guardado?"
        )
        if not DialogosTema.askyesno("Continuar organización", mensaje):
            self.process_recovery.clear()
            self.log("Se descartó la organización pendiente guardada.", "info")
            return

        self._reanudar_organizacion_guardada(state, files, snapshot)

    def _reanudar_organizacion_guardada(self, state, files=None, snapshot=None):
        """Restaura toda la configuración y el progreso de una corrida
        guardada (opciones elegidas, hashes ya vistos para seguir
        detectando duplicados, contadores) y arranca el hilo de
        organización empezando justo después del último archivo ya
        procesado, en vez de desde cero."""
        if not self._asegurar_acceso_funcion("organizar"):
            return

        files = files or self.process_recovery.get_manifest_files(state)
        if not files:
            self.process_recovery.clear()
            DialogosTema.showwarning("No se pudo reanudar", "No encontramos la lista de archivos de la ejecución pendiente.")
            return

        snapshot = snapshot or self.process_recovery.rebuild_runtime_state(state)
        next_index = min(snapshot["next_index"], len(files))
        if next_index >= len(files):
            self.process_recovery.clear()
            DialogosTema.showinfo("Nada pendiente", "La organización guardada ya no tiene archivos pendientes.")
            return

        self._cargar_configuracion_guardada(state)
        self._current_run_limit = state.get("limite_ejecucion")
        self.organizador.reset()
        self.organizador.hashes_archivos = dict(snapshot["hashes"])
        self.organizador.estadisticas["total_archivos"] = len(files)
        self.organizador.estadisticas["procesados"] = snapshot["procesados"]
        self.organizador.estadisticas["duplicados"] = snapshot["duplicados"]
        self.organizador.estadisticas["errores"] = snapshot["errores"]
        self.organizador.estadisticas["ya_organizados"] = snapshot.get("ya_organizados", 0)
        self.organizador.estadisticas["categorias_usadas"] = set(snapshot["categorias_usadas"])
        self._preparar_estado_visual_ejecucion(
            len(files),
            revisados=next_index,
            procesados=snapshot["procesados"],
            duplicados=snapshot["duplicados"],
            categorias=len(snapshot["categorias_usadas"]),
        )
        self.log(
            f"Se reanuda una organización pendiente. Revisados: {next_index}/{len(files)} | Procesados: {snapshot['procesados']}.",
            "info",
        )
        self._iniciar_hilo_organizacion(files, state, start_index=next_index)

    def seleccionar_origen(self):
        """Abre el diálogo del sistema para elegir la carpeta de origen.
        Si es una carpeta protegida (sistema, programas, la carpeta de usuario
        completa o los datos de la app), avisa en el momento y no la toma."""
        seleccionado = filedialog.askdirectory(title="Seleccionar directorio de origen")
        if seleccionado:
            motivo = protected_folder_reason(seleccionado, app_storage=get_app_storage_dir(), as_source=True)
            if motivo:
                DialogosTema.showwarning("Carpeta no permitida", motivo)
                return
            self.directorio_origen.set(seleccionado)
            self.log("Directorio de origen seleccionado.", "info")

    def seleccionar_destino(self):
        """Abre el diálogo del sistema para elegir la carpeta de destino
        (con la misma protección de carpetas del sistema que el origen)."""
        seleccionado = filedialog.askdirectory(title="Seleccionar directorio de destino")
        if seleccionado:
            motivo = protected_folder_reason(seleccionado, app_storage=get_app_storage_dir(), as_source=False)
            if motivo:
                DialogosTema.showwarning("Carpeta no permitida", motivo)
                return
            self.directorio_destino.set(seleccionado)
            self.log("Directorio de destino seleccionado.", "info")

    def log(self, mensaje, tipo="normal"):
        """Agrega una línea con hora al panel de "Registro de actividad",
        coloreada según el tipo (éxito/error/advertencia/info), y también
        la manda al archivo de log (`filesync_pro.log`) con el nivel que
        corresponda."""
        timestamp = dt.datetime.now().strftime("%H:%M:%S")
        prefijos = {"exito": "[OK] ", "error": "[ERROR] ", "advertencia": "[WARN] ", "info": "[INFO] ", "subtitulo": ""}
        linea = f"[{timestamp}] {prefijos.get(tipo, '')}{mensaje}\n"
        getattr(LOGGER, {"error": "error", "advertencia": "warning"}.get(tipo, "info"))(mensaje)
        self.texto_log.insert(tk.END, linea)
        if tipo != "normal":
            self.texto_log.tag_add(tipo, "end-2l linestart", "end-2l lineend")
        self.texto_log.see(tk.END)

    def limpiar_log(self):
        """Borra todo el contenido del panel de registro."""
        self.texto_log.delete("1.0", tk.END)
        self.log("Registro limpiado.", "info")

    def seleccionar_facturas(self):
        """Deja elegir una o varias facturas sueltas (imagen, PDF o texto)
        y lanza su extracción."""
        if not self._asegurar_acceso_funcion("facturas"):
            return
        paths = filedialog.askopenfilenames(
            title="Seleccionar facturas",
            filetypes=[
                ("Facturas e imágenes", "*.pdf *.png *.jpg *.jpeg *.bmp *.tiff *.webp *.txt *.csv *.xml"),
                ("Todos los archivos", "*.*"),
            ],
        )
        if paths:
            self._iniciar_extraccion_facturas([Path(path) for path in paths])

    def seleccionar_carpeta_facturas(self):
        """Deja elegir una carpeta completa, busca dentro (y en
        subcarpetas) todos los archivos que la app sabe leer como
        factura, y lanza su extracción en conjunto."""
        if not self._asegurar_acceso_funcion("facturas"):
            return
        folder = filedialog.askdirectory(title="Seleccionar carpeta de facturas")
        if not folder:
            return
        files = []
        for root, _dirnames, filenames in walk_files(folder):
            for filename in filenames:
                path = Path(root) / filename
                if self.invoice_extractor.is_supported(path):
                    files.append(path)
        files.sort(key=lambda path: str(path).lower())
        if not files:
            DialogosTema.showinfo("Sin facturas", "No se encontraron archivos compatibles en esa carpeta.")
            return
        self._iniciar_extraccion_facturas(files)

    def _iniciar_extraccion_facturas(self, paths):
        """Filtra a solo los archivos soportados, comprueba que quede uso
        mensual disponible, limpia resultados previos, y lanza el trabajo
        pesado (OCR/lectura de PDF) en un hilo aparte para no congelar la
        interfaz mientras procesa."""
        supported_paths = [Path(path) for path in paths if self.invoice_extractor.is_supported(path)]
        if not supported_paths:
            DialogosTema.showinfo("Sin archivos compatibles", "Selecciona facturas en PDF digital, imagen o texto.")
            return
        if not self._asegurar_uso_mensual_disponible():
            return

        es_demo = self.license_manager.is_demo_active()
        if es_demo:
            quedan = self.license_manager.demo_info()["invoices_left"]
            if len(supported_paths) > quedan and not DialogosTema.askyesno(
                "Demo",
                f"Seleccionaste {len(supported_paths)} facturas y a tu demo le quedan {quedan}.\n\n"
                f"Se van a extraer hasta {quedan} factura(s) y las demás no se procesarán. "
                "Las facturas que no se puedan leer no gastan la demo: en ese caso se sigue con la siguiente.\n\n"
                "¿Continuar?",
            ):
                return

        self.limpiar_facturas_extraidas(confirm=False)
        self.progreso["maximum"] = len(supported_paths)
        self.progreso["value"] = 0
        self._cambiar_estado_botones_facturas("disabled")
        self.log(f"Extractor de facturas: {len(supported_paths)} archivo(s) en cola.", "info")
        thread = threading.Thread(
            target=self._ejecutar_extraccion_facturas, args=(supported_paths, es_demo), daemon=True
        )
        thread.start()

    @staticmethod
    def _factura_cuenta_para_demo(result):
        """¿Esta factura gasta la demo? Solo si se leyó de verdad: estado "ok" o
        "parcial" con al menos `DEMO_MIN_CONFIANZA` % de los campos. Las que salen
        "sin_texto", con error de lectura/OCR o casi vacías no cuentan."""
        if result.get("estado") not in {"ok", "parcial"}:
            return False
        try:
            confianza = int(str(result.get("confianza", "0")).rstrip("%") or 0)
        except ValueError:
            confianza = 0
        return confianza >= DEMO_MIN_CONFIANZA

    def _ejecutar_extraccion_facturas(self, paths, es_demo=False):
        """Corre en un hilo aparte (`threading.Thread`, ver
        `_iniciar_extraccion_facturas`): procesa cada factura una por una.
        Tkinter no es seguro de tocar desde otro hilo, así que cada
        actualización de la interfaz (agregar fila, mover progreso) se
        programa con `self._post_ui(...)`, que la ejecuta en el hilo
        principal en cuanto pueda.

        Con la demo, cada factura leída bien descuenta una de la demo y, al
        llegar al tope, las demás se dejan sin procesar."""
        revisadas = 0
        for index, path in enumerate(paths, start=1):
            result = self.invoice_extractor.extract(path)
            revisadas = index
            self._post_ui(self._agregar_factura_extraida, result)
            self._post_ui(self._actualizar_progreso_facturas, index)
            if es_demo and self._factura_cuenta_para_demo(result):
                if self.license_manager.consume_demo("invoices", 1) <= 0:
                    break
        self._post_ui(self._finalizar_extraccion_facturas, revisadas, es_demo, len(paths) - revisadas)

    def _agregar_factura_extraida(self, result):
        """Agrega una fila a la tabla de facturas con el resultado de una
        extracción."""
        self.invoice_results.append(result)
        if self.invoice_tree is None:
            return
        iid = str(len(self.invoice_results) - 1)
        self.invoice_tree.insert(
            "",
            tk.END,
            iid=iid,
            values=(
                result.get("archivo", ""),
                result.get("proveedor", ""),
                result.get("numero", ""),
                result.get("fecha", ""),
                result.get("nit", ""),
                result.get("nit_verificacion", ""),
                result.get("total", ""),
                result.get("estado", ""),
            ),
            tags=("revisar",) if result.get("nit_verificacion") == "revisar" else (),
        )

    def _actualizar_progreso_facturas(self, value):
        """Mueve la barra de progreso durante la extracción de facturas (se llama vía `after`)."""
        self.progreso["value"] = value

    def _finalizar_extraccion_facturas(self, total, es_demo=False, sin_procesar=0):
        """Al terminar de procesar todas las facturas de la cola: cuenta
        cuántas quedaron completas/parciales/con error, registra un uso
        mensual (una sola vez por lote, no por factura), reactiva los
        botones y muestra un resumen final."""
        ok_count = sum(1 for result in self.invoice_results if result.get("estado") == "ok")
        partial_count = sum(1 for result in self.invoice_results if result.get("estado") == "parcial")
        error_count = max(total - ok_count - partial_count, 0)
        if total > 0 and not es_demo:
            self._registrar_uso_mensual("extractor de facturas")
        self.actualizar_estado_licencia()
        self._cambiar_estado_botones_facturas("normal")
        self.log(
            f"Extractor finalizado: {ok_count} ok, {partial_count} parcial(es), {error_count} sin texto/error.",
            "exito" if ok_count else "advertencia",
        )
        mensaje = (
            f"Facturas revisadas: {total}\n"
            f"Completas: {ok_count}\n"
            f"Parciales: {partial_count}\n"
            f"Sin texto o error: {error_count}"
        )
        if not es_demo:
            DialogosTema.showinfo("Extracción finalizada", mensaje)
            return

        quedan = self.license_manager.demo_info()["invoices_left"]
        self.log(f"Demo: te quedan {quedan} de {DEMO_FACTURAS} facturas por extraer.", "info")
        if sin_procesar:
            mensaje += f"\n\nSe alcanzó el límite de la demo: {sin_procesar} factura(s) no se procesaron."
        if quedan > 0:
            mensaje += f"\n\nDemo: te quedan {quedan} factura(s). Las que no se pudieron leer no se descontaron."
            DialogosTema.showinfo("Extracción finalizada", mensaje)
            return
        if self._dialogo_opciones(
            "Extracción finalizada",
            "Usaste las facturas de la demo",
            mensaje + "\n\nCon una licencia extraes todas las facturas que necesites y las exportas a CSV.",
            [("comprar", "Ver licencias", True), ("cerrar", "Cerrar", False)],
        ) == "comprar":
            self.comprar_licencia()

    def exportar_facturas_csv(self):
        """Guarda los resultados en un CSV (UTF-8 con BOM, para que Excel en
        Windows lea bien tildes y ñ). Ningún texto de una factura puede
        convertirse en fórmula al abrirlo (ver `csv_safe`)."""
        self._exportar_facturas("CSV", ".csv", write_csv)

    def exportar_facturas_excel(self):
        """Guarda los resultados en un libro de Excel (.xlsx) con montos como
        números y una fila de totales."""
        self._exportar_facturas("Excel", ".xlsx", write_xlsx)

    def _exportar_facturas(self, nombre, extension, escribir):
        if not self.invoice_results:
            DialogosTema.showinfo("Sin datos", "Primero extrae la información de una o varias facturas.")
            return
        output_path = filedialog.asksaveasfilename(
            title=f"Exportar facturas a {nombre}",
            defaultextension=extension,
            filetypes=[(nombre, f"*{extension}")],
        )
        if not output_path:
            return
        try:
            escribir(self.invoice_results, output_path)
        except (OSError, ImportError) as exc:
            DialogosTema.showerror(
                "No se pudo exportar",
                f"{exc}\n\nSi el archivo está abierto en Excel, ciérralo e inténtalo de nuevo.",
            )
            return
        self.log(f"Facturas exportadas a {nombre}: {output_path}", "exito")
        DialogosTema.showinfo(f"{nombre} exportado", "La información extraída se exportó correctamente.")

    def limpiar_facturas_extraidas(self, confirm=True):
        """Vacía la tabla de facturas y la barra de progreso. Pide
        confirmación salvo que `confirm=False` (se usa así internamente,
        por ejemplo antes de empezar una extracción nueva)."""
        if confirm and self.invoice_results and not DialogosTema.askyesno("Limpiar facturas", "¿Deseas limpiar los resultados extraídos?"):
            return
        self.invoice_results = []
        if self.invoice_tree is not None:
            for item in self.invoice_tree.get_children():
                self.invoice_tree.delete(item)
        if hasattr(self, "progreso"):
            self.progreso["value"] = 0

    def _mostrar_detalle_factura(self, _event=None):
        """Al hacer doble clic en una fila de la tabla de facturas, abre
        una ventana con todos los campos extraídos y el texto completo
        reconocido (OCR/PDF), para que el usuario pueda verificar o
        corregir manualmente lo que la app detectó."""
        if self.invoice_tree is None:
            return
        selected = self.invoice_tree.selection()
        if not selected:
            return
        try:
            result = self.invoice_results[int(selected[0])]
        except (ValueError, IndexError):
            return

        paleta = self._paleta()
        dialog = tk.Toplevel(self)
        dialog.title("Detalle de factura")
        dialog.transient(self)
        dialog.configure(bg=paleta["bg_app"])
        aplicar_barra_titulo(dialog, self._paleta() is TEMA_OSCURO)
        dialog.geometry(f"760x520+{self.winfo_rootx() + 90}+{self.winfo_rooty() + 70}")
        wrapper = ttk.Frame(dialog, padding=14)
        wrapper.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            wrapper,
            text=f"{result.get('archivo', '')}  ·  Confianza {result.get('confianza', '')}  ·  {result.get('origen', '') or 'Sin origen'}",
            font=(FONT_UI, _fs(10), "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            wrapper,
            text="Corrige aquí lo que la lectura automática haya detectado mal; los cambios se usan al exportar.",
            style="Muted.TLabel",
            wraplength=720,
        ).pack(anchor=tk.W, pady=(2, 8))
        form = ttk.Frame(wrapper)
        form.pack(fill=tk.X)
        campos = (
            ("proveedor", "Proveedor"), ("numero", "Factura"), ("fecha", "Fecha"), ("nit", "NIT/ID"),
            ("email", "Correo"), ("subtotal", "Subtotal"), ("iva", "IVA"), ("total", "Total"),
        )
        variables = {}
        for indice, (clave, etiqueta) in enumerate(campos):
            fila, columna = divmod(indice, 2)
            ttk.Label(form, text=etiqueta).grid(row=fila, column=columna * 2, sticky=tk.W, padx=(0, 6), pady=3)
            variables[clave] = tk.StringVar(value=str(result.get(clave, "")))
            ttk.Entry(form, textvariable=variables[clave], width=34).grid(
                row=fila, column=columna * 2 + 1, sticky="ew", padx=(0, 16), pady=3
            )
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)
        ttk.Label(wrapper, text=f"Ruta: {result.get('ruta', '')}", style="Muted.TLabel", wraplength=720).pack(
            anchor=tk.W, pady=(6, 6)
        )
        text_box = scrolledtext.ScrolledText(
            wrapper,
            height=10,
            font=(FONT_MONO, _fs(9)),
            wrap=tk.WORD,
            bg=paleta["log_bg"],
            fg=paleta["text_primary"],
            insertbackground=paleta["text_primary"],
        )
        text_box.pack(fill=tk.BOTH, expand=True)
        text_box.insert(tk.END, result.get("texto", ""))
        text_box.configure(state="disabled")

        def guardar():
            self._guardar_edicion_factura(selected[0], {clave: var.get().strip() for clave, var in variables.items()})
            dialog.destroy()

        botones = ttk.Frame(wrapper)
        botones.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(botones, text="Cerrar", command=dialog.destroy, style="Secondary.TButton").pack(side=tk.RIGHT)
        ttk.Button(botones, text="Guardar cambios", command=guardar, style="Accent.TButton").pack(side=tk.RIGHT, padx=(0, 8))

    def _guardar_edicion_factura(self, iid, cambios):
        """Aplica correcciones manuales a una factura extraída y refresca su
        fila. Una factura corregida a mano queda con estado "revisada"."""
        try:
            result = self.invoice_results[int(iid)]
        except (ValueError, IndexError):
            return
        modificados = {k: v for k, v in cambios.items() if str(result.get(k, "")) != v}
        if not modificados:
            return
        result.update(modificados)
        result["nit_verificacion"] = nit_status(result.get("nit", ""))
        result["estado"] = "revisada"
        if self.invoice_tree is not None and self.invoice_tree.exists(iid):
            self.invoice_tree.item(
                iid,
                values=(
                    result.get("archivo", ""), result.get("proveedor", ""), result.get("numero", ""),
                    result.get("fecha", ""), result.get("nit", ""), result.get("nit_verificacion", ""),
                    result.get("total", ""), result.get("estado", ""),
                ),
                tags=("revisar",) if result["nit_verificacion"] == "revisar" else (),
            )
        self.log(f"Factura corregida a mano: {result.get('archivo', '')} ({', '.join(modificados)}).", "info")

    def _cambiar_estado_botones_facturas(self, estado):
        """Habilita/deshabilita todos los botones de la pestaña de
        facturas a la vez (se deshabilitan mientras hay una extracción en
        curso, para evitar iniciar dos a la vez)."""
        for button in self._invoice_buttons:
            button.state(["disabled"] if estado == "disabled" else ["!disabled"])

    def comprar_licencia(self):
        """Flujo completo de compra: pide y confirma el correo, deja
        elegir el plan, y según el tipo de acceso del equipo:
        - Modo "developer": simula la compra sin cobrar ni abrir Wompi
          (para poder probar el flujo completo en desarrollo).
        - Caso normal: guarda la intención de compra localmente
          ("pendiente") y abre el link de pago de Wompi en el navegador.
          La confirmación real llega por correo: Make registra el pago y
          envía el código de activación, que se canjea en "Verificar licencia".
        """
        plan_links = self._plan_links()
        plans = self._sort_plan_codes(plan_links.keys())
        if not plans:
            DialogosTema.showerror(
                "Compra no disponible",
                "La compra no está disponible por el momento.\n\nIntenta nuevamente en unos minutos.",
            )
            self.log("La compra no está disponible en este momento.", "error")
            return

        email = self._pedir_correo_confirmado(
            "Comprar licencia",
            "Escribe tu correo dos veces para evitar errores antes de abrir el pago en Wompi.",
        )
        if not email:
            return

        default_plan = self._default_plan_freq_code(plan_links, plans)
        plan_code = self._elegir_plan(plans, default_plan)
        if not plan_code:
            return
        if plan_code not in plan_links:
            DialogosTema.showerror(
                "Licencia no válida",
                "Esa licencia no está disponible en este momento.",
            )
            return

        plan_base, plan_freq = self._dividir_plan_frecuencia(plan_code)
        plan_name = self._nombre_plan(plan_base)
        access_mode = self.license_manager.local_unrestricted_access_mode()
        if access_mode == "developer":
            self.log(f"Simulación de compra en modo desarrollador para {email}. Licencia {plan_base} ({plan_freq}).", "info")
            DialogosTema.showinfo(
                "Modo desarrollador",
                f"Prueba local completada.\n\nCorreo: {email}\nPlan: {plan_name} ({plan_freq})\n\nNo se abrirá Wompi ni se realizará un cobro real.",
            )
            return

        checkout_url = plan_links[plan_code]
        self.license_manager.remember_pending_subscription(email, plan_base)
        self.actualizar_estado_licencia()
        self.log(f"Link de pago listo para {email}. Licencia {plan_code}.", "info")
        if checkout_url:
            webbrowser.open(checkout_url)
            DialogosTema.showinfo(
                "Suscripción iniciada",
                "Se abrió Wompi en tu navegador.\n\n"
                "Usa el mismo correo que acabas de escribir para completar tu compra.\n\n"
                "Cuando termines, te llegará un correo con tu código de activación (revisa también spam).\n\n"
                "Luego vuelve a la app, haz clic en \"Verificar licencia\", escribe ese mismo correo y pega el código.",
            )

    def verificar_licencia(self):
        """Botón "Verificar licencia": revisa el estado actual y decide
        qué hacer según el caso:
        - Modo desarrollador: informa que ya tiene acceso completo.
        - No hay licencia guardada localmente: pide el correo con el que se
          pagó en Wompi y luego el código de activación que llegó a ese
          correo (`_verificar_suscripcion_pendiente`), y lo canjea en Make.
        - Ya hay una licencia guardada: la revalida contra Make (siempre,
          porque es una acción manual del usuario) y actualiza el estado.
          Si ya venció, avisa que basta pagar el siguiente mes con el mismo
          correo: Make renueva la misma licencia sin código nuevo.
        """
        access_mode = self.license_manager.local_unrestricted_access_mode()
        if access_mode == "developer":
            self.actualizar_estado_licencia()
            self.log("Acceso de desarrollador habilitado en este equipo.", "exito")
            DialogosTema.showinfo(
                "Acceso de desarrollador",
                "Este equipo tiene acceso de desarrollador activo.\n\nLa app funciona sin limitaciones de licencia.",
            )
            return

        state = self.license_manager.state
        if not state.get("license_key") or not state.get("email"):
            # Sin licencia guardada: se pide el correo con el que se pagó en Wompi y
            # luego el código de activación que llegó a ese correo. El correo se pide
            # siempre (no se reutiliza el de una compra "pendiente"): el código solo
            # sirve con el correo exacto con el que se emitió.
            email = self._pedir_correo_confirmado(
                "Activar licencia",
                "Escribe el mismo correo con el que pagaste en Wompi (el que recibió tu código de activación).",
            )
            if not email:
                return
            self._verificar_suscripcion_pendiente(email, "")
            return

        try:
            # force=True: el botón manual siempre consulta a Make (la revisión automática no).
            response = self.api_client.validate_license(
                state["email"], state["license_key"], self.license_manager.get_device_id(), force=True
            )
        except LicensingError as exc:
            DialogosTema.showerror("No fue posible validar", str(exc))
            return

        if response.get("status") == "active":
            self.license_manager.activate_local(
                state["email"],
                response.get("license_key", state["license_key"]),
                subscription_id=response.get("subscription_id", state.get("subscription_id", "")),
                subscription_plan_code=response.get("plan_code", state.get("subscription_plan_code", "")),
                subscription_expires_at=response.get("next_payment_date", state.get("subscription_expires_at", "")),
                proof=response.get("proof"),
            )
            self.actualizar_estado_licencia()
            self._mostrar_avisos_licencia()
            if self.license_manager.is_subscription_expired():
                self.log("La licencia está vencida.", "advertencia")
                DialogosTema.showwarning(
                    "Licencia vencida",
                    "Tu licencia venció y todavía no vemos un pago nuevo.\n\n"
                    "Paga el siguiente mes en Wompi con el mismo correo (no recibirás un código nuevo): "
                    "la licencia se renueva sola. Vuelve a pulsar \"Verificar licencia\" unos minutos después de pagar.",
                )
                return
            self.log("Licencia validada correctamente.", "exito")
            DialogosTema.showinfo("Licencia válida", "La licencia sigue activa en este equipo.")
        else:
            pending_email = state.get("subscription_email", "").strip()
            pending_plan_code = state.get("subscription_plan_code", "").strip()
            if pending_email and pending_plan_code:
                self._verificar_suscripcion_pendiente(pending_email, pending_plan_code)
                return
            self.license_manager.set_validation_status("inactive")
            self.actualizar_estado_licencia()
            self.log("La licencia no fue validada.", "advertencia")
            DialogosTema.showwarning("Licencia inválida", response.get("message", "La licencia ya no es válida."))

    def _verificar_suscripcion_pendiente(self, email, plan_code):
        """Activa la licencia de `email`. Primero consulta
        `resolve_subscription`; con los clientes que resuelven la licencia
        solos (flujo antiguo del Sheet) activa sin preguntar, y con el cliente
        por código (`MakeCodeLicenseClient`, el que usa la app hoy) la respuesta
        es `activation_required`: ahí se pide el código de activación que llegó
        al correo y se canjea en Make, ligándolo a este equipo."""
        try:
            response = self.api_client.resolve_subscription(email, plan_code)
        except LicensingError as exc:
            DialogosTema.showerror("No fue posible verificar", str(exc))
            return

        status = response.get("status", "")
        license_key = response.get("license_key")

        if status in {"active", "authorized"} and license_key:
            try:
                activated, message = self._registrar_licencia_confirmada(
                    response.get("email", email),
                    license_key,
                    subscription_id=response.get("subscription_id", ""),
                    subscription_plan_code=response.get("plan_code", plan_code),
                    subscription_expires_at=response.get("next_payment_date", ""),
                )
            except LicensingError as exc:
                DialogosTema.showerror("No fue posible activar", str(exc))
                return
            if not activated:
                DialogosTema.showwarning("Licencia no activada", message)
                return
            self.actualizar_estado_licencia()
            self._mostrar_avisos_licencia()
            DialogosTema.showinfo("Licencia activada", "Tu compra fue confirmada y la app ya quedó desbloqueada.")
            return

        if status != "activation_required":
            DialogosTema.showinfo(
                "Compra no encontrada todavía",
                "Todavía no encontramos tu compra confirmada.\n\n"
                "Si acabas de pagar, espera unos minutos (la sincronización puede tardar un poco) "
                "e inténtalo de nuevo con \"Verificar licencia\".",
            )
            return

        activation_code = DialogosTema.askstring(
            "Activar licencia",
            "Pega el código de activación que te enviamos por correo tras confirmar tu pago.\n\n"
            f"Puedes usarlo en hasta {MakeCodeLicenseClient.MAX_EQUIPOS} equipos.",
            parent=self,
        )
        if not activation_code:
            return
        try:
            activated, message = self._registrar_licencia_confirmada(email, activation_code)
        except LicensingError as exc:
            DialogosTema.showerror("No fue posible activar", str(exc))
            return
        if not activated:
            DialogosTema.showwarning("Licencia no activada", message)
            return
        self.actualizar_estado_licencia()
        self._mostrar_avisos_licencia()
        DialogosTema.showinfo("Licencia activada", "La licencia fue activada correctamente en este equipo.")

    def _asegurar_acceso(self):
        """Comprobación de guardia usada al inicio de las acciones que
        requieren licencia (organizar, extraer facturas...): si no hay
        acceso desbloqueado, avisa y devuelve `False` para que la acción
        se cancele."""
        return self._asegurar_acceso_funcion(None)

    def _asegurar_acceso_funcion(self, funcion):
        """Como `_asegurar_acceso`, pero sabiendo qué se quiere hacer
        (`"organizar"` o `"facturas"`) para decidir con la demo:
        - Con licencia: pasa.
        - Con demo en curso y cupo para esa función: pasa.
        - Si no: ofrece la demo (si este equipo nunca la usó) o la compra."""
        if self.license_manager.is_feature_unlocked():
            return True
        if self.license_manager.is_demo_active():
            demo = self.license_manager.demo_info()
            cupo = {"organizar": demo["files_left"], "facturas": demo["invoices_left"]}.get(funcion, 1)
            if cupo > 0:
                return True
            que = (
                f"los {DEMO_ARCHIVOS} archivos de la demo"
                if funcion == "organizar"
                else f"las {DEMO_FACTURAS} facturas de la demo"
            )
            if self._dialogo_opciones(
                "Demo",
                "Ya usaste " + que,
                "Con una licencia sigues organizando y extrayendo facturas sin ese límite.\n\n"
                "Todavía puedes usar lo que te queda de la demo en la otra función.",
                [("comprar", "Ver licencias", True), ("cancelar", "Cerrar", False)],
            ) == "comprar":
                self.comprar_licencia()
            return False

        if self.license_manager.demo_disponible():
            eleccion = self._dialogo_opciones(
                "Licencia requerida",
                "Prueba FileSync Pro gratis",
                "Esta función requiere una licencia. Antes de comprar, puedes probar la app "
                f"completa una vez durante {DEMO_DURACION_HORAS} horas: organizar hasta {DEMO_ARCHIVOS} "
                f"archivos y extraer hasta {DEMO_FACTURAS} facturas, con todas las funciones desbloqueadas.",
                [("demo", "Probar demo gratis", True), ("comprar", "Ver licencias", False), ("cancelar", "Cancelar", False)],
            )
            if eleccion == "demo":
                return self.iniciar_demo(preguntar=False) and self._asegurar_acceso_funcion(funcion)
            if eleccion == "comprar":
                self.comprar_licencia()
            return False

        if self.license_manager.demo_info()["status"] == "exhausted":
            motivo = (
                f"Ya pasaron las {DEMO_DURACION_HORAS} horas de la demo gratis en este equipo."
                if self.license_manager.demo_info()["expired"]
                else "Ya usaste la demo gratis en este equipo."
            )
            titulo, cuerpo = (
                "Tu demo terminó",
                motivo + "\n\nCompra o activa una licencia para seguir usando la app.",
            )
        else:
            titulo, cuerpo = (
                "Licencia requerida",
                "Esta función requiere una licencia activa.\n\nCompra o activa una licencia para continuar.",
            )
        if self._dialogo_opciones(
            "Licencia requerida", titulo, cuerpo,
            [("comprar", "Ver licencias", True), ("cancelar", "Cerrar", False)],
        ) == "comprar":
            self.comprar_licencia()
        return False

    def _dialogo_opciones(self, titulo_ventana, encabezado, cuerpo, botones):
        """Ventana modal con un encabezado, un texto y varios botones. `botones` es una
        lista de `(clave, texto, destacado)`; devuelve la clave del botón elegido
        ("cancelar" si se cierra la ventana)."""
        resultado = {"valor": "cancelar"}
        dialogo = tk.Toplevel(self)
        dialogo.title(titulo_ventana)
        dialogo.resizable(False, False)
        dialogo.configure(bg=self._paleta()["bg_app"])
        aplicar_barra_titulo(dialogo, self._paleta() is TEMA_OSCURO)
        dialogo.transient(self)

        frame = ttk.Frame(dialogo, padding=24)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text=encabezado, font=(FONT_UI, _fs(12), "bold")).pack(anchor="w", pady=(0, 8))
        ttk.Label(frame, text=cuerpo, wraplength=400, justify="left").pack(anchor="w", pady=(0, 16))

        fila = ttk.Frame(frame)
        fila.pack(fill=tk.X)

        def _elegir(clave):
            resultado["valor"] = clave
            dialogo.destroy()

        for clave, texto, destacado in botones:
            ttk.Button(
                fila, text=texto, command=lambda c=clave: _elegir(c),
                style="Accent.TButton" if destacado else "Secondary.TButton",
            ).pack(side=tk.LEFT, padx=(0, 8))

        dialogo.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dialogo.winfo_reqwidth()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dialogo.winfo_reqheight()) // 3
        dialogo.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        dialogo.protocol("WM_DELETE_WINDOW", lambda: _elegir("cancelar"))
        dialogo.grab_set()
        self.wait_window(dialogo)
        return resultado["valor"]

    def iniciar_demo(self, preguntar=True):
        """Botón "Probar demo gratis": pide la demo a Make (hace falta internet esta
        única vez) y, si este equipo nunca la usó, desbloquea todas las funciones con
        el tope de archivos y facturas de la demo. Devuelve True si quedó activa."""
        if self.license_manager.is_feature_unlocked():
            DialogosTema.showinfo("Demo", "Ya tienes una licencia activa: todas las funciones de tu licencia están disponibles.")
            return False
        if self.license_manager.is_demo_active():
            return True
        if not self.license_manager.demo_disponible():
            DialogosTema.showinfo("Demo", "Ya usaste la demo gratis en este equipo.\n\nCompra una licencia para seguir usando la app.")
            return False
        if preguntar and not DialogosTema.askyesno(
            "Probar demo gratis",
            f"La demo desbloquea TODAS las funciones de FileSync Pro una sola vez en este equipo, "
            f"durante {DEMO_DURACION_HORAS} horas desde que la empiezas:\n\n"
            f"• Organizar hasta {DEMO_ARCHIVOS} archivos (duplicados, mover/copiar, filtro por tipo, deshacer).\n"
            f"• Extraer los datos de hasta {DEMO_FACTURAS} facturas.\n\n"
            "Solo cuenta lo que salga bien: los duplicados, errores y facturas que no se puedan leer no gastan la demo.\n\n"
            "Necesitas internet para empezarla. ¿Empezamos?",
        ):
            return False

        self.config(cursor="watch")
        self.update_idletasks()
        try:
            estado = self.api_client.request_demo(self.license_manager.get_demo_device_id())
        except LicensingError as exc:
            DialogosTema.showwarning("No se pudo iniciar la demo", str(exc))
            return False
        finally:
            self.config(cursor="")

        if estado == "used":
            self.license_manager.mark_demo_used()
            self.actualizar_estado_licencia()
            DialogosTema.showinfo(
                "Demo ya usada",
                "Este equipo ya usó la demo gratis de FileSync Pro.\n\nCompra una licencia para seguir usando la app.",
            )
            return False

        self.license_manager.start_demo_local()
        self.actualizar_estado_licencia()
        self.log(
            f"Demo activada por {DEMO_DURACION_HORAS} horas: todas las funciones desbloqueadas para "
            f"{DEMO_ARCHIVOS} archivos y {DEMO_FACTURAS} facturas.",
            "exito",
        )
        DialogosTema.showinfo(
            "Demo activada",
            "¡Listo! Todas las funciones están desbloqueadas.\n\n"
            f"Durante las próximas {DEMO_DURACION_HORAS} horas puedes organizar hasta {DEMO_ARCHIVOS} archivos "
            f"y extraer hasta {DEMO_FACTURAS} facturas. En la barra de arriba verás cuánto te queda.",
        )
        return True

    def analizar_directorio(self):
        """Botón "Analizar directorio": recorre el origen SIN mover ni
        copiar nada y cuenta cuántos archivos hay por categoría (y cuántos
        están vacíos). El recorrido corre en segundo plano, así que la
        ventana no se congela con carpetas enormes."""
        origen = self.directorio_origen.get()
        if not origen or not os.path.exists(origen):
            DialogosTema.showwarning("Directorio inválido", "Selecciona un directorio de origen válido.")
            return
        motivo = protected_folder_reason(origen, app_storage=get_app_storage_dir(), as_source=True)
        if motivo:
            DialogosTema.showwarning("Carpeta no permitida", motivo)
            return
        if self.__dict__.get("_escaneo_en_curso"):
            return
        self._escaneo_en_curso = True
        self._cambiar_estado_botones("disabled")
        self.log("Analizando directorio...", "info")
        self._en_segundo_plano(
            lambda: self._contar_por_categoria(origen),
            self._mostrar_analisis,
            self._fallo_escaneo,
        )

    def _contar_por_categoria(self, origen):
        """Cuenta archivos por categoría (corre en un hilo; no toca Tkinter)."""
        categorias_count = {}
        archivos_vacios = 0
        total_archivos = 0
        for ruta in self._iterar_archivos_elegibles(origen, "", organizar_todos=True):
            total_archivos += 1
            try:
                if os.path.getsize(ruta) == 0:
                    archivos_vacios += 1
            except OSError:
                pass
            nombre = Path(ruta).name
            categoria = self.organizador.obtener_categoria(Path(nombre).suffix, nombre)
            categorias_count[categoria] = categorias_count.get(categoria, 0) + 1
        return total_archivos, archivos_vacios, categorias_count

    def _fallo_escaneo(self, exc):
        """El recorrido de la carpeta falló (permisos, disco desconectado...)."""
        self._escaneo_en_curso = False
        self._cambiar_estado_botones("normal")
        self.log(f"No se pudo revisar la carpeta: {exc}", "error")
        DialogosTema.showerror("No se pudo revisar la carpeta", str(exc))

    def _mostrar_analisis(self, resultado):
        """Muestra en el registro el conteo de `_contar_por_categoria`."""
        self._escaneo_en_curso = False
        self._cambiar_estado_botones("normal")
        total_archivos, archivos_vacios, categorias_count = resultado
        self.estadisticas["total"].set(str(total_archivos))
        self.estadisticas["categorias"].set(str(len(categorias_count)))
        self.log("=" * 50, "subtitulo")
        self.log("Análisis completado", "subtitulo")
        self.log(f"Archivos encontrados: {total_archivos}", "info")
        self.log(f"Categorías detectadas: {len(categorias_count)}", "info")
        if archivos_vacios:
            self.log(
                f"Archivos vacíos (0 bytes, sin contenido): {archivos_vacios}. "
                "No se comparan como duplicados.",
                "advertencia",
            )
        for categoria, cantidad in sorted(categorias_count.items()):
            porcentaje = (cantidad / total_archivos * 100) if total_archivos else 0
            categoria_ui = self.organizador.obtener_nombre_categoria_ui(categoria)
            self.log(f"{categoria_ui}: {cantidad} archivo(s) ({porcentaje:.1f}%)")
        self.log("=" * 50, "subtitulo")

    def _estimar_duracion(self, archivos, detectar_recibos):
        """Texto con el tiempo aproximado de la organización.

        Mover o copiar suele tomar centésimas de segundo por archivo; lo que
        dispara el tiempo es el OCR de recibos (~1,5 s por imagen)."""
        segundos = len(archivos) * 0.02
        if detectar_recibos:
            imagenes = sum(1 for ruta in archivos if self.organizador.es_imagen(Path(ruta).suffix))
            segundos += imagenes * ModernOrganizadorArchivos.SEGUNDOS_OCR_POR_IMAGEN
        if segundos < 60:
            return "menos de 1 minuto"
        minutos = round(segundos / 60)
        return f"unos {minutos} minutos" if minutos < 90 else f"unas {round(minutos / 60, 1):g} horas"

    def _describir_estructura(self):
        """Cómo quedará el destino, según las opciones marcadas."""
        partes = []
        if self.organizar_por_fecha.get():
            partes += ["Año", "Mes"]
        if self.organizar_por_categoria.get():
            partes.append("Tipo de archivo")
        return " / ".join(partes) if partes else "todo en la carpeta de destino, sin subcarpetas"

    def iniciar_organizacion(self):
        """Botón "Iniciar organización": valida todo lo necesario (acceso,
        rutas, filtro de tipo, uso mensual disponible) y arma la lista de
        archivos EN SEGUNDO PLANO (una sola pasada por la carpeta). Con la
        lista lista, `_confirmar_organizacion` muestra el resumen y, si el
        usuario acepta, arranca el hilo que mueve/copia los archivos.

        La lista se calcula UNA VEZ y no se vuelve a escanear la carpeta
        después; así, si se crean archivos nuevos en el origen mientras se
        organiza, no se procesan en esa misma corrida.
        """
        if not self._asegurar_acceso_funcion("organizar"):
            return
        if self.__dict__.get("_escaneo_en_curso") or self.__dict__.get("_run_in_progress"):
            return

        origen = self.directorio_origen.get()
        destino = self.directorio_destino.get()
        extension_filtrada = self.tipo_archivo_seleccionado.get().lower()
        if not origen or not os.path.exists(origen):
            DialogosTema.showerror("Error", "Selecciona un directorio de origen válido.")
            return
        if not destino:
            DialogosTema.showerror("Error", "Selecciona un directorio de destino.")
            return
        try:
            origen_path, destino_path = validate_source_destination(
                origen, destino, app_storage=get_app_storage_dir()
            )
        except PathSafetyError as exc:
            DialogosTema.showerror("Rutas no seguras", str(exc))
            return
        origen, destino = str(origen_path), str(destino_path)
        organizar_todos = self.organizar_todos.get()
        if not organizar_todos and not self.tipo_archivo_seleccionado.get():
            DialogosTema.showerror("Error", "Selecciona una extensión para filtrar.")
            return
        if not self._asegurar_uso_mensual_disponible():
            return

        self._escaneo_en_curso = True
        self._cambiar_estado_botones("disabled")
        self.log("Revisando la carpeta de origen...", "info")
        self._en_segundo_plano(
            lambda: self._construir_lista_archivos_elegibles(origen, extension_filtrada, organizar_todos=organizar_todos),
            lambda archivos: self._confirmar_organizacion(origen, destino, archivos),
            self._fallo_escaneo,
        )

    def _confirmar_organizacion(self, origen, destino, archivos_planificados):
        """Con la lista ya armada: muestra el resumen (con el tiempo
        estimado y qué significa mover), y si el usuario acepta, registra la
        corrida en `ProcessRecoveryManager` y arranca el hilo de trabajo."""
        self._escaneo_en_curso = False
        self._cambiar_estado_botones("normal")
        archivos_elegibles = len(archivos_planificados)
        if archivos_elegibles <= 0:
            DialogosTema.showinfo("Sin archivos", "No se encontraron archivos compatibles con la selección actual.")
            return
        plan_code = self._plan_code_activo()
        features = self._plan_features(plan_code)
        usage_info = self.license_manager.get_monthly_usage_info(plan_code, features)
        self._current_run_limit = None
        mover = self.mover_en_vez_de_copiar.get()

        resumen = [
            f"Origen: {origen}",
            f"Destino: {destino}",
            f"Archivos a organizar: {archivos_elegibles}",
            f"Tipo: {'Todos' if self.organizar_todos.get() else self.tipo_archivo_seleccionado.get()}",
            f"Estructura final: {self._describir_estructura()}",
            f"Detección de recibos: {'Sí' if self.detectar_recibos.get() else 'No'}",
            f"Eliminar duplicados: {'Sí' if self.eliminar_duplicados.get() else 'No'}",
            (
                "Modo: MOVER. Los archivos salen del origen; si algo no te gusta, usa «Deshacer»."
                if mover
                else "Modo: COPIAR. El origen queda intacto."
            ),
            (
                "Eliminar carpetas vacías del origen: "
                + ("Sí" if self.eliminar_carpetas_vacias.get() and mover else "No")
            ),
            f"Tiempo estimado: {self._estimar_duracion(archivos_planificados, self.detectar_recibos.get())}",
        ]
        if archivos_elegibles > UMBRAL_CORRIDA_GRANDE:
            resumen.append("")
            resumen.append(
                f"⚠ Son más de {UMBRAL_CORRIDA_GRANDE:,} archivos".replace(",", ".")
                + ". Revisa que el origen sea la carpeta que querías organizar"
                + (" y recuerda que se MOVERÁN de su ubicación actual." if mover else ".")
            )
        es_demo = self.license_manager.is_demo_active()
        if es_demo:
            quedan = self.license_manager.demo_info()["files_left"]
            if archivos_elegibles > quedan:
                resumen.append("")
                resumen.append(
                    f"⚠ DEMO: hay {archivos_elegibles} archivos, pero a tu demo le quedan {quedan}. "
                    f"Se organizarán los primeros {quedan} y el resto quedará donde está, sin tocarse."
                )
            else:
                resumen.append(f"Demo: te quedan {quedan} archivo(s) por organizar.")
            resumen.append("Los duplicados y los archivos con error no gastan la demo.")
            resumen.append("Podrás deshacer esta organización aunque la demo termine.")
        elif usage_info["limit"] is None:
            resumen.append("Usos mensuales: ilimitados")
        else:
            resumen.append(f"Usos mensuales restantes: {usage_info['remaining']} de {usage_info['limit']}")
            resumen.append("Esta organización consumirá 1 uso.")
        if not DialogosTema.askyesno("Confirmar organización", "\n".join(resumen)):
            self._current_run_limit = None
            return
        self._lanzar_organizacion(origen, destino, archivos_planificados, es_demo)

    def _lanzar_organizacion(self, origen, destino, archivos_planificados, es_demo):
        """Registra la corrida (para reanudar y deshacer) y arranca el hilo de
        trabajo con las opciones actuales de la ventana."""
        mover = self.mover_en_vez_de_copiar.get()
        self.organizador.reset()
        self.organizador.estadisticas["total_archivos"] = len(archivos_planificados)
        self._preparar_estado_visual_ejecucion(len(archivos_planificados))
        self.log(
            f"Se prepararon {len(archivos_planificados)} archivo(s) para organizar. La app procesará el listado sin volver a escanear la carpeta.",
            "info",
        )
        run_state = self.process_recovery.create_run(
            {
                "origen": origen,
                "destino": destino,
                "organizar_por_categoria": self.organizar_por_categoria.get(),
                "organizar_por_fecha": self.organizar_por_fecha.get(),
                "detectar_recibos": self.detectar_recibos.get(),
                "eliminar_duplicados": self.eliminar_duplicados.get(),
                "mover_en_vez_de_copiar": mover,
                "eliminar_carpetas_vacias": self.eliminar_carpetas_vacias.get(),
                "organizar_todos": self.organizar_todos.get(),
                "tipo_archivo": self.tipo_archivo_seleccionado.get(),
                "limite_ejecucion": self._current_run_limit,
                "demo": es_demo,
            },
            archivos_planificados,
        )
        self._iniciar_hilo_organizacion(archivos_planificados, run_state, start_index=0)

    def _iniciar_hilo_organizacion(self, archivos_planificados, run_state, start_index=0):
        """Prepara el estado de "corrida en curso" (activa el botón
        Cancelar, deshabilita el resto de botones) y lanza
        `_ejecutar_organizacion` en un hilo aparte, para que la interfaz
        siga respondiendo (se pueda cancelar, se vea el progreso) mientras
        se procesan los archivos."""
        self._run_in_progress = True
        self._cancel_requested = False
        # La corrida descuenta de la demo solo si se hizo con la demo Y sigue sin haber
        # licencia (si compró mientras tanto, al reanudar ya no se limita).
        self._corrida_demo = bool(run_state.get("demo")) and not self.license_manager.is_feature_unlocked()
        self._demo_corte_info = None
        self._cancel_button.state(["!disabled"])
        self._last_recovery_update = 0.0
        self.process_recovery.update_state(status="running", next_index=start_index)
        self._cambiar_estado_botones("disabled")
        hilo = threading.Thread(
            target=self._ejecutar_organizacion,
            args=(archivos_planificados, run_state, start_index),
            daemon=True,
        )
        hilo.start()

    def _post_ui(self, callback, *args):
        """Pide que `callback(*args)` se ejecute en el hilo de la ventana.

        Los hilos de trabajo nunca tocan Tkinter directamente: dejan el pedido
        en `self._cola_ui`, que la ventana revisa cada 100 ms
        (`_procesar_cola_ui`). Así, cerrar la ventana a mitad de una corrida no
        provoca errores de Tcl. Si la cola todavía no existe (pruebas que crean
        la ventana a medias), se usa `after` como antes.
        """
        cola = self.__dict__.get("_cola_ui")  # no getattr: Tk delega atributos desconocidos
        if cola is None:
            self.after(0, callback, *args)
            return
        cola.put((callback, args))

    def _procesar_cola_ui(self):
        """Ejecuta en el hilo de la ventana los pedidos que dejaron los hilos de
        trabajo y se vuelve a programar. Un pedido que falla se registra y no
        detiene a los siguientes."""
        cola = self.__dict__.get("_cola_ui")  # no getattr: Tk delega atributos desconocidos
        if cola is None:
            return
        procesados = 0
        while procesados < 500:
            try:
                callback, args = cola.get_nowait()
            except queue.Empty:
                break
            procesados += 1
            try:
                callback(*args)
            except Exception:
                LOGGER.exception("Error al actualizar la interfaz desde un hilo de trabajo")
        try:
            self.after(100, self._procesar_cola_ui)
        except tk.TclError:
            pass

    def _en_segundo_plano(self, trabajo, al_terminar, al_fallar=None):
        """Corre `trabajo()` en un hilo y entrega su resultado a `al_terminar`
        (o la excepción a `al_fallar`) en el hilo de la ventana."""

        def ejecutar():
            try:
                resultado = trabajo()
            except Exception as exc:  # se informa en la ventana, no se pierde
                LOGGER.exception("Error en una tarea en segundo plano")
                if al_fallar is not None:
                    self._post_ui(al_fallar, exc)
                return
            self._post_ui(al_terminar, resultado)

        threading.Thread(target=ejecutar, daemon=True).start()

    @staticmethod
    def _tamanos_repetidos(archivos):
        """Tamaños (en bytes) que aparecen en dos o más archivos de la lista.

        Dos archivos solo pueden ser duplicados si pesan exactamente lo mismo,
        así que únicamente esos se leen enteros para calcular su hash. En una
        carpeta típica esto evita leer la gran mayoría de los archivos.
        """
        vistos = set()
        repetidos = set()
        for ruta in archivos:
            try:
                tamano = os.stat(ruta).st_size
            except OSError:
                continue
            if tamano in vistos:
                repetidos.add(tamano)
            else:
                vistos.add(tamano)
        return repetidos

    def _ejecutar_organizacion(self, archivos_planificados, run_state, start_index=0):
        """El corazón de la app: procesa uno por uno los archivos de
        `archivos_planificados`, empezando en `start_index` (0 si es una
        corrida nueva, o más adelante si se está reanudando una
        interrumpida). Corre en un hilo aparte (ver
        `_iniciar_hilo_organizacion`), así que cualquier actualización de
        la interfaz pasa por `self._post_ui(...)`.

        Por cada archivo, en resumen:
        1. Si se pidió cancelar, se guarda el progreso como "interrumpido"
           y se corta ahí (se puede reanudar después).
        2. Si el archivo ya no existe, se cuenta como error y se salta.
        3. Si el archivo pesa 0 bytes se anota como "vacío" (se avisa al
           final) y nunca se trata como duplicado.
        4. Si está activa la eliminación de duplicados y otro archivo de la
           lista pesa lo mismo, se calcula su hash; si ya se vio ese mismo
           hash antes, al mover va a la cuarentena y al copiar no se copia.
        5. Si no es duplicado, se calcula su carpeta de destino. Si el archivo
           YA está en esa carpeta (reorganizar una carpeta ya ordenada), se
           deja tal cual: no se mueve ni se renombra.
        6. Antes de mover o copiar se escribe en el diario la intención
           ("pending"); después, el resultado. Si la luz se va justo en medio,
           al reanudar o deshacer se sabe qué pasó con ese archivo.
        7. Con la demo, cada archivo organizado con éxito descuenta uno; al
           llegar al tope se corta limpio y el resto queda sin tocar.

        Un error con UN archivo (permisos, ruta muy larga, OCR que falla) se
        registra y la corrida sigue con el siguiente. El diario se escribe a
        disco con `fsync` cada `_recovery_batch_size` archivos y siempre al
        salir, pase lo que pase.
        """
        destino_base = Path(run_state["destino"])
        organizar_por_categoria = bool(run_state.get("organizar_por_categoria", True))
        organizar_por_fecha = bool(run_state.get("organizar_por_fecha", True))
        detectar_recibos = bool(run_state.get("detectar_recibos", False))
        eliminar_duplicados = bool(run_state.get("eliminar_duplicados", True))
        mover_archivos = bool(run_state.get("mover_en_vez_de_copiar", True))
        eliminar_carpetas_vacias = bool(run_state.get("eliminar_carpetas_vacias", False)) and mover_archivos
        total_archivos = len(archivos_planificados)
        directorios_creados = set()
        es_demo = self._corrida_demo
        demo_tope_alcanzado = False
        corte_en = None
        stats = self.organizador.estadisticas
        stats.setdefault("ya_organizados", 0)
        tamanos_candidatos = self._tamanos_repetidos(archivos_planificados) if eliminar_duplicados else set()
        # Al reanudar, los hashes ya vistos vienen del diario: cualquier archivo
        # con ese hash también debe compararse, aunque su tamaño fuera único.
        comparar_todo = bool(self.organizador.hashes_archivos)

        journal_path = Path(run_state["journal_path"])
        journal_handle = None
        journal_buffer = []
        try:
            journal_handle = journal_path.open("a", encoding="utf-8")
            for index in range(start_index, total_archivos):
                if self._cancel_requested:
                    self._vaciar_buffer_recuperacion(journal_handle, journal_buffer, sincronizar=True)
                    self.process_recovery.mark_interrupted()
                    self._post_ui(self.log, "Proceso cancelado por el usuario. Puedes reanudarlo más tarde.", "advertencia")
                    self._post_ui(self._terminar_corrida_sin_exito)
                    return
                ruta_completa = Path(archivos_planificados[index])
                try:
                    resultado = self._procesar_un_archivo(
                        index,
                        ruta_completa,
                        journal_handle,
                        journal_buffer,
                        destino_base=destino_base,
                        organizar_por_categoria=organizar_por_categoria,
                        organizar_por_fecha=organizar_por_fecha,
                        detectar_recibos=detectar_recibos,
                        eliminar_duplicados=eliminar_duplicados,
                        mover_archivos=mover_archivos,
                        directorios_creados=directorios_creados,
                        tamanos_candidatos=None if comparar_todo else tamanos_candidatos,
                    )
                except Exception as exc:  # B3: un archivo malo no detiene la corrida
                    LOGGER.exception("Error inesperado con %s", ruta_completa)
                    stats["errores"] += 1
                    resultado = "error"
                    self._registrar_evento_recuperacion(journal_buffer, index, "error", ruta_completa)
                    self._post_ui(self.log, f"Error con {ruta_completa.name}: {exc}", "error")
                if es_demo and resultado in {"moved", "copied"}:
                    if self.license_manager.consume_demo("files", 1) <= 0:
                        demo_tope_alcanzado = True

                revisados = index + 1
                if revisados % self._recovery_batch_size == 0 or revisados == total_archivos:
                    self._vaciar_buffer_recuperacion(journal_handle, journal_buffer, sincronizar=True)
                self._persistir_resumen_parcial(revisados)
                if revisados % self._progress_batch_size == 0 or revisados == total_archivos:
                    self._post_ui(self._actualizar_progreso, revisados, stats["procesados"])
                if revisados % self._log_batch_size == 0 or revisados == total_archivos:
                    self._post_ui(
                        self.log,
                        (
                            f"Progreso: {revisados}/{total_archivos} revisados | "
                            f"{stats['procesados']} organizados | "
                            f"{stats['duplicados']} duplicados | "
                            f"{stats['errores']} errores."
                        ),
                        "info",
                    )
                if demo_tope_alcanzado and revisados < total_archivos:
                    corte_en = revisados
                    self._post_ui(self._actualizar_progreso, total_archivos, stats["procesados"])
                    break
            self._vaciar_buffer_recuperacion(journal_handle, journal_buffer, sincronizar=True)

            if corte_en is not None:
                self._demo_corte_info = {"revisados": corte_en, "sin_tocar": total_archivos - corte_en}

            if eliminar_carpetas_vacias and corte_en is None:
                eliminadas = self._eliminar_carpetas_vacias(run_state["origen"])
                stats["carpetas_vacias_eliminadas"] = eliminadas

            self.process_recovery.update_state(
                next_index=total_archivos,
                procesados=stats["procesados"],
                duplicados=stats["duplicados"],
                errores=stats["errores"],
                categorias_usadas=sorted(stats["categorias_usadas"]),
            )
            self._post_ui(self._finalizar_proceso)
        except Exception as exc:
            LOGGER.exception("Error crítico en la organización")
            self.process_recovery.mark_interrupted()
            self._post_ui(self.log, f"Error crítico en el proceso: {exc}", "error")
            self._post_ui(self._terminar_corrida_sin_exito)
        finally:
            if journal_handle is not None:
                try:
                    self._vaciar_buffer_recuperacion(journal_handle, journal_buffer, sincronizar=True)
                except OSError:
                    LOGGER.exception("No se pudo escribir el diario de recuperación")
                journal_handle.close()

    def _terminar_corrida_sin_exito(self):
        """Deja la ventana lista de nuevo después de cancelar o de un error
        crítico (se ejecuta en el hilo de la ventana)."""
        self._cambiar_estado_botones("normal")
        try:
            self._cancel_button.state(["disabled"])
        except (AttributeError, tk.TclError):
            pass
        self._run_in_progress = False
        self.actualizar_estado_licencia()

    def _procesar_un_archivo(
        self,
        index,
        ruta_completa,
        journal_handle,
        journal_buffer,
        *,
        destino_base,
        organizar_por_categoria,
        organizar_por_fecha,
        detectar_recibos,
        eliminar_duplicados,
        mover_archivos,
        directorios_creados,
        tamanos_candidatos,
    ):
        """Organiza UN archivo y devuelve su resultado: "moved", "copied",
        "duplicate", "already", "missing" o "error". Las excepciones
        inesperadas las captura quien llama (`_ejecutar_organizacion`)."""
        stats = self.organizador.estadisticas
        nombre_archivo = ruta_completa.name
        try:
            info = ruta_completa.stat()
        except FileNotFoundError:
            stats["errores"] += 1
            self._registrar_evento_recuperacion(journal_buffer, index, "missing", ruta_completa)
            self._post_ui(self.log, f"El archivo ya no existe y se omitió: {ruta_completa}", "advertencia")
            return "missing"

        es_vacio = info.st_size == 0
        if es_vacio:
            stats["archivos_vacios"].append(str(ruta_completa))
            if len(stats["archivos_vacios"]) <= 20:
                self._post_ui(self.log, f"Archivo vacío (0 bytes, no tiene contenido): {ruta_completa}", "advertencia")

        hash_archivo = ""
        debe_comparar = eliminar_duplicados and not es_vacio and (
            tamanos_candidatos is None or info.st_size in tamanos_candidatos
        )
        if debe_comparar:
            hash_archivo = self.organizador.calcular_hash_archivo(ruta_completa)
            if hash_archivo is None:
                stats["errores"] += 1
                self._registrar_evento_recuperacion(journal_buffer, index, "error", ruta_completa)
                self._post_ui(self.log, f"No se pudo leer {nombre_archivo}.", "error")
                return "error"
            if hash_archivo in self.organizador.hashes_archivos:
                stats["duplicados"] += 1
                ruta_final = ""
                if mover_archivos:
                    duplicate_root = get_app_storage_dir() / "duplicate_quarantine" / dt.datetime.now().strftime("%Y-%m-%d")
                    self._registrar_evento_recuperacion(
                        journal_buffer, index, "pending", ruta_completa, destino="", file_hash=hash_archivo
                    )
                    self._vaciar_buffer_recuperacion(journal_handle, journal_buffer)
                    try:
                        ruta_final = quarantine_file(ruta_completa, duplicate_root)
                    except OSError as exc:
                        stats["errores"] += 1
                        self._registrar_evento_recuperacion(journal_buffer, index, "error", ruta_completa)
                        self._post_ui(self.log, f"No se pudo apartar el duplicado {nombre_archivo}: {exc}", "error")
                        return "error"
                self._registrar_evento_recuperacion(
                    journal_buffer, index, "duplicate", ruta_completa, destino=ruta_final, file_hash=hash_archivo
                )
                return "duplicate"

        categoria, ruta_destino = self.organizador.construir_ruta_destino(
            destino_base,
            ruta_completa,
            organizar_por_categoria=organizar_por_categoria,
            organizar_por_fecha=organizar_por_fecha,
            detectar_recibos=detectar_recibos,
        )
        if canonical(ruta_destino) == canonical(ruta_completa.parent):
            # B2: el archivo ya está donde le corresponde (por ejemplo, al volver
            # a organizar una carpeta ya ordenada). Moverlo "a sí mismo" lo
            # renombraría con una marca de tiempo; se deja intacto.
            stats["ya_organizados"] = stats.get("ya_organizados", 0) + 1
            if hash_archivo:
                self.organizador.hashes_archivos.setdefault(hash_archivo, str(ruta_completa))
            self._registrar_evento_recuperacion(
                journal_buffer, index, "already", ruta_completa, destino=ruta_completa, categoria=categoria, file_hash=hash_archivo
            )
            return "already"

        destino_cache = str(ruta_destino)
        if destino_cache not in directorios_creados:
            ruta_destino.mkdir(parents=True, exist_ok=True)
            directorios_creados.add(destino_cache)
        ruta_final = self.organizador.generar_nombre_unico(ruta_destino, nombre_archivo)

        # B9: primero se anota la intención y se escribe a disco; si la app o
        # el equipo se apagan durante el movimiento, el diario lo sabe.
        self._registrar_evento_recuperacion(
            journal_buffer, index, "pending", ruta_completa, destino=ruta_final, categoria=categoria, file_hash=hash_archivo
        )
        self._vaciar_buffer_recuperacion(journal_handle, journal_buffer)
        try:
            if mover_archivos:
                shutil.move(str(ruta_completa), str(ruta_final))
                estado = "moved"
                extra = {}
            else:
                shutil.copy2(str(ruta_completa), str(ruta_final))
                estado = "copied"
                copia = Path(ruta_final).stat()
                # B15: con el tamaño y la fecha de la copia, "Deshacer" sabe si el
                # usuario la modificó después y en ese caso no la borra.
                extra = {"size": copia.st_size, "mtime_ns": copia.st_mtime_ns}
        except OSError as exc:
            stats["errores"] += 1
            self._registrar_evento_recuperacion(journal_buffer, index, "error", ruta_completa)
            self._post_ui(self.log, f"Error con {nombre_archivo}: {exc}", "error")
            return "error"

        if hash_archivo:
            self.organizador.hashes_archivos[hash_archivo] = str(ruta_final)
        stats["procesados"] += 1
        stats["categorias_usadas"].add(categoria)
        self._registrar_evento_recuperacion(
            journal_buffer,
            index,
            estado,
            ruta_completa,
            destino=ruta_final,
            categoria=categoria,
            file_hash=hash_archivo,
            **extra,
        )
        return estado

    def _eliminar_carpetas_vacias(self, origen):
        """Borra las carpetas que quedaron completamente vacías dentro de
        `origen` (por ejemplo, después de mover todos sus archivos) y
        devuelve cuántas eliminó.

        Reglas de seguridad:
        - Recorre de abajo hacia arriba (`topdown=False`), así una carpeta
          que solo contenía subcarpetas vacías también queda vacía y se borra.
        - Usa `os.rmdir`, que SOLO borra carpetas vacías: si por cualquier
          motivo hay un archivo dentro (incluso oculto, como `desktop.ini`),
          falla y la carpeta se deja intacta. Nunca borra archivos, con una
          única excepción en macOS: si lo ÚNICO que hay dentro es `.DS_Store`
          (metadatos que Finder crea solo en casi cualquier carpeta que se
          abre), se quita ese archivo para que la carpeta cuente como vacía.
        - Jamás borra la carpeta de origen en sí, ni enlaces simbólicos /
          uniones (junctions), ni nada dentro del almacenamiento de la app.
          En macOS tampoco entra a los paquetes (`.app`, `.photoslibrary`...).
        """
        raiz = Path(origen)
        if not raiz.is_dir():
            return 0
        almacenamiento_app = get_app_storage_dir()
        es_junction = getattr(os.path, "isjunction", lambda _ruta: False)
        eliminadas = 0
        for carpeta_actual, _subcarpetas, _archivos in os.walk(raiz, topdown=False):
            ruta = Path(carpeta_actual)
            if ruta == raiz:
                continue
            if os.path.islink(ruta) or es_junction(ruta):
                continue
            if is_within(ruta, almacenamiento_app):
                continue
            if IS_MAC:
                if is_inside_macos_package(ruta, raiz):
                    continue
                if contains_only_ds_store(ruta):
                    try:
                        (ruta / ".DS_Store").unlink()
                    except OSError:
                        continue
            try:
                os.rmdir(ruta)  # Falla (OSError) si la carpeta no está vacía.
                eliminadas += 1
            except OSError:
                continue
        return eliminadas

    # ------------------------------------------------------------------
    # Cuarentena de duplicados: vaciado manual y borrado automático
    # ------------------------------------------------------------------
    @staticmethod
    def _carpeta_cuarentena():
        """Carpeta donde se guardan los duplicados apartados al mover
        archivos (subcarpetas por fecha, ver `_ejecutar_organizacion`)."""
        return get_app_storage_dir() / "duplicate_quarantine"

    @staticmethod
    def _formatear_bytes(cantidad):
        """Convierte bytes a un texto legible (KB, MB, GB)."""
        valor = float(cantidad)
        for unidad in ("B", "KB", "MB", "GB"):
            if valor < 1024 or unidad == "GB":
                return f"{int(valor)} {unidad}" if unidad == "B" else f"{valor:.1f} {unidad}"
            valor /= 1024
        return f"{valor:.1f} GB"

    def _guardar_preferencia_purga_cuarentena(self):
        """Guarda en disco si el usuario quiere el borrado automático."""
        self._preferencias["purga_automatica_cuarentena"] = bool(self.purga_automatica_cuarentena.get())
        guardar_preferencias(self._preferencias)

    def vaciar_cuarentena(self):
        """Botón "Vaciar cuarentena ahora": muestra cuántos archivos y
        cuánto espacio hay, pide confirmación y, si el usuario acepta, los
        borra DEFINITIVAMENTE (no van a la Papelera de Windows ni de macOS). El borrado
        corre en un hilo aparte para no congelar la ventana si hay muchos."""
        if self._run_in_progress:
            DialogosTema.showinfo("Proceso en curso", "Espera a que termine la organización antes de vaciar la cuarentena.")
            return
        raiz = self._carpeta_cuarentena()
        cantidad, tamano = quarantine_summary(raiz)
        if cantidad == 0:
            DialogosTema.showinfo("Cuarentena vacía", "No hay duplicados en la cuarentena.")
            return
        confirmar = DialogosTema.askyesno(
            "Vaciar cuarentena",
            f"La cuarentena tiene {cantidad} archivo(s) ({self._formatear_bytes(tamano)}).\n\n"
            "Se van a borrar DEFINITIVAMENTE: no van a la papelera y después no se podrán "
            "restaurar con \"Deshacer última organización\".\n\n"
            "¿Quieres continuar?",
            icon="warning",
        )
        if not confirmar:
            return
        self._cambiar_estado_botones("disabled")
        self.log("Vaciando la cuarentena de duplicados...", "info")
        threading.Thread(target=self._trabajo_vaciar_cuarentena, args=(raiz,), daemon=True).start()

    def _trabajo_vaciar_cuarentena(self, raiz):
        """Hilo del vaciado manual: borra todo y avisa el resultado a la
        interfaz con `after` (los widgets solo se tocan desde el hilo
        principal)."""
        try:
            borrados, liberados = purge_quarantine(raiz)
        except Exception as exc:  # noqa: BLE001 - cualquier fallo se le muestra al usuario
            LOGGER.exception("No se pudo vaciar la cuarentena")
            self._post_ui(self._finalizar_vaciado_cuarentena, 0, 0, str(exc))
            return
        self._post_ui(self._finalizar_vaciado_cuarentena, borrados, liberados, "")

    def _finalizar_vaciado_cuarentena(self, borrados, liberados, error):
        """Vuelve a habilitar los botones y muestra el resultado del vaciado."""
        self._cambiar_estado_botones("normal")
        self.actualizar_estado_licencia()
        if error:
            self.log(f"No se pudo vaciar la cuarentena: {error}", "error")
            DialogosTema.showerror("Vaciar cuarentena", f"No se pudo vaciar la cuarentena:\n{error}")
            return
        self.log(
            f"Cuarentena vaciada: {borrados} archivo(s) borrados, {self._formatear_bytes(liberados)} liberados.",
            "exito",
        )
        DialogosTema.showinfo(
            "Cuarentena vaciada",
            f"Se borraron {borrados} archivo(s) y se liberaron {self._formatear_bytes(liberados)}.",
        )

    def _purgar_cuarentena_automatica(self):
        """Al abrir la app, si la casilla está activa, borra (en segundo
        plano) los duplicados de la cuarentena que llevan más de
        `CUARENTENA_DIAS_MAX` días. Si no hay nada que borrar, no muestra
        nada."""
        if not self.purga_automatica_cuarentena.get():
            return
        threading.Thread(target=self._trabajo_purga_automatica, daemon=True).start()

    def _trabajo_purga_automatica(self):
        """Hilo del borrado automático (ver `_purgar_cuarentena_automatica`).
        Un fallo aquí nunca debe molestar al usuario: solo queda en el log."""
        try:
            borrados, liberados = purge_quarantine(self._carpeta_cuarentena(), older_than_days=CUARENTENA_DIAS_MAX)
        except Exception:  # noqa: BLE001
            LOGGER.exception("No se pudo limpiar la cuarentena automáticamente")
            return
        if borrados:
            self.after(
                0,
                self.log,
                (
                    f"Cuarentena limpiada automáticamente: {borrados} duplicado(s) con más de "
                    f"{CUARENTENA_DIAS_MAX} días, {self._formatear_bytes(liberados)} liberados."
                ),
                "info",
            )

    def _actualizar_progreso(self, valor, procesados=None):
        """Mueve la barra de progreso y actualiza el contador visible de
        "procesados" (llamado desde el hilo de organización vía `after`)."""
        self.progreso["value"] = valor
        self.estadisticas["procesados"].set(str(valor if procesados is None else procesados))

    def _finalizar_proceso(self):
        """Se ejecuta cuando `_ejecutar_organizacion` termina con éxito
        (llamado vía `after` desde el hilo en segundo plano): actualiza
        las estadísticas finales en pantalla, registra el uso mensual (no
        con la demo), escribe el resumen completo en el registro de
        actividad, avisa si hubo archivos vacíos y, con la demo, cuántos
        archivos le quedan o si se llegó al tope."""
        stats = self.organizador.estadisticas
        plan_code = self._plan_code_activo()
        features = self._plan_features(plan_code)
        corrida_demo = self._corrida_demo
        corte_demo = self._demo_corte_info
        if stats["total_archivos"] > 0 and not corrida_demo:
            self._registrar_uso_mensual("organización de archivos")
        self.estadisticas["procesados"].set(str(stats["procesados"]))
        self.estadisticas["duplicados"].set(str(stats["duplicados"]))
        self.estadisticas["categorias"].set(str(len(stats["categorias_usadas"])))

        self.log("=" * 50, "subtitulo")
        self.log("Organización completada", "subtitulo")
        self.log(f"Archivos encontrados: {stats['total_archivos']}")
        self.log(f"Archivos procesados: {stats['procesados']}")
        self.log(f"Duplicados detectados: {stats['duplicados']}")
        self.log(f"Errores: {stats['errores']}")
        if stats.get("ya_organizados"):
            self.log(f"Ya estaban en su carpeta (no se tocaron): {stats['ya_organizados']}")
        archivos_vacios = stats.get("archivos_vacios") or []
        if archivos_vacios:
            self.log(
                f"Archivos vacíos (0 bytes, sin contenido): {len(archivos_vacios)}. "
                "No se compararon como duplicados.",
                "advertencia",
            )
        if stats.get("carpetas_vacias_eliminadas"):
            self.log(f"Carpetas vacías eliminadas: {stats['carpetas_vacias_eliminadas']}")
        self.log(f"Categorías usadas: {len(stats['categorias_usadas'])}")
        usage_info = self.license_manager.get_monthly_usage_info(plan_code, features)
        demo_info = self.license_manager.demo_info()
        if corrida_demo:
            if corte_demo:
                self.log(
                    f"Demo: se alcanzó el límite de {DEMO_ARCHIVOS} archivos. "
                    f"{corte_demo['sin_tocar']} archivo(s) quedaron en el origen sin tocarse.",
                    "advertencia",
                )
            self.log(f"Demo: te quedan {demo_info['files_left']} de {DEMO_ARCHIVOS} archivos por organizar.", "info")
        elif usage_info["limit"] is None:
            self.log("Usos mensuales: ilimitados", "info")
        else:
            self.log(
                f"Usos mensuales restantes de la licencia {self._nombre_plan(plan_code)}: {usage_info['remaining']} de {usage_info['limit']}.",
                "info",
            )
        self.process_recovery.mark_completed(
            {
                "total_archivos": stats["total_archivos"],
                "procesados": stats["procesados"],
                "duplicados": stats["duplicados"],
                "errores": stats["errores"],
                "categorias_usadas": len(stats["categorias_usadas"]),
            }
        )
        self.progreso["value"] = 0
        self._cambiar_estado_botones("normal")
        self._current_run_limit = None
        self._run_in_progress = False
        self._corrida_demo = False
        self._demo_corte_info = None
        # Refresca la barra (archivos que le quedan a la demo) y deja habilitado
        # "Deshacer" para la corrida de la demo aunque la demo ya se haya acabado.
        self.actualizar_estado_licencia()

        if corrida_demo and demo_info["files_left"] <= 0:
            detalle = (
                f"Se organizaron los primeros archivos hasta completar los {DEMO_ARCHIVOS} de la demo; "
                f"{corte_demo['sin_tocar']} archivo(s) quedaron en el origen sin tocarse.\n\n"
                if corte_demo
                else f"Organizaste los {DEMO_ARCHIVOS} archivos de la demo.\n\n"
            )
            if self._dialogo_opciones(
                "Demo",
                "Llegaste al límite de archivos de la demo",
                detalle
                + "Si quieres, puedes deshacer esta organización con \"Deshacer última organización\" "
                "(sigue disponible aunque la demo termine).\n\n"
                "Con una licencia organizas carpetas completas sin límite de archivos.",
                [("comprar", "Ver licencias", True), ("cerrar", "Cerrar", False)],
            ) == "comprar":
                self.comprar_licencia()

        # Aviso final (después de dejar la app lista de nuevo): hay archivos sin ningún contenido.
        if archivos_vacios:
            ejemplos = "\n".join(f"- {ruta}" for ruta in archivos_vacios[:5])
            resto = len(archivos_vacios) - 5
            if resto > 0:
                ejemplos += f"\n... y {resto} más (revisa el registro de actividad)."
            DialogosTema.showwarning(
                "Archivos vacíos encontrados",
                f"Se encontraron {len(archivos_vacios)} archivo(s) vacíos: miden 0 bytes y no tienen "
                "ningún contenido.\n\n"
                "No se compararon como duplicados y se organizaron normalmente. Si no los necesitas, "
                "puedes revisarlos y borrarlos manualmente.\n\n"
                f"Ejemplos:\n{ejemplos}",
            )

    def deshacer_ultima_organizacion(self):
        """Revierte la última organización completada.
        Disponible con las licencias Pro y Premium, y siempre para una organización
        hecha con la demo (aunque la demo ya haya terminado). No consume un uso mensual.

        El trabajo real lo hace `_deshacer_corrida` (también usado por el
        historial de organizaciones)."""
        plan_code = self._plan_code_activo()
        features = self._plan_features(plan_code)
        if not features.get("undo_organization", False) and not self._ultima_corrida_es_demo():
            DialogosTema.showinfo(
                "Función no disponible",
                "Deshacer una organización solo está disponible con las licencias Pro y Premium.",
            )
            return

        resumen = self.process_recovery.get_last_run_summary()
        if not resumen:
            DialogosTema.showinfo("Nada que deshacer", "No hay ninguna organización reciente para deshacer.")
            return
        if resumen.get("deshecho"):
            DialogosTema.showinfo("Ya deshecho", "La última organización ya fue deshecha anteriormente.")
            return
        entries = self.process_recovery.get_last_run_journal_entries()
        self._deshacer_corrida(resumen, entries)

    def _deshacer_corrida(self, resumen, entries):
        """Pide confirmación y revierte una organización en un hilo aparte
        (con miles de archivos, la ventana no se congela).

        - Movidos: vuelven a su carpeta de origen.
        - Copias: se borran, salvo las que el usuario modificó después.
        - Duplicados en cuarentena: vuelven a su origen.
        La organización se marca como deshecha solo si no hubo errores; si los
        hubo, se puede volver a intentar sin riesgo (lo ya devuelto se
        reconoce y no se cuenta como error)."""
        if not entries:
            DialogosTema.showinfo("Nada que deshacer", "No se encontró información de esa organización.")
            return
        confirmar = DialogosTema.askyesno(
            "Deshacer organización",
            "Esto va a devolver los archivos movidos a su carpeta de origen, restaurar los "
            "duplicados que están en la cuarentena de la app y eliminar las copias creadas por "
            "esa organización (las copias que hayas modificado después se conservan).\n\n"
            "Los duplicados solo se pueden restaurar si siguen en la cuarentena.\n\n"
            "Las carpetas vacías que se hayan eliminado no se vuelven a crear (solo se recrean "
            "las necesarias para devolver archivos).\n\n"
            "¿Quieres continuar?",
        )
        if not confirmar:
            return
        destino_raiz = str(resumen.get("destino", "")).strip() or None
        mover = bool(resumen.get("mover_en_vez_de_copiar", True))
        run_id = str(resumen.get("run_id", ""))
        self._cambiar_estado_botones("disabled")
        self.log("Deshaciendo la organización… esto puede tardar con muchas carpetas.", "info")

        def trabajo():
            return undo_entries(
                entries,
                destination_root=destino_raiz,
                quarantine_root=get_app_storage_dir() / "duplicate_quarantine",
                move_mode=mover,
                unique_name=self.organizador.generar_nombre_unico,
                log=lambda mensaje, tipo: self._post_ui(self.log, mensaje, tipo),
            )

        self._en_segundo_plano(
            trabajo,
            lambda resultado: self._finalizar_deshacer(run_id, resultado),
            self._fallo_deshacer,
        )

    def _fallo_deshacer(self, exc):
        """Error inesperado al deshacer (se ejecuta en el hilo de la ventana)."""
        self._cambiar_estado_botones("normal")
        self.log(f"No se pudo deshacer la organización: {exc}", "error")
        DialogosTema.showerror("Deshacer", f"No se pudo deshacer la organización:\n{exc}\n\nPuedes intentarlo de nuevo.")
        self.actualizar_estado_licencia()

    def _finalizar_deshacer(self, run_id, resultado):
        """Muestra el resultado de deshacer y, si no hubo errores, marca la
        organización como deshecha (se ejecuta en el hilo de la ventana)."""
        self._cambiar_estado_botones("normal")
        errores = resultado["errores"]
        if errores == 0 and run_id:
            self.process_recovery.mark_history_undone(run_id)
        elif errores == 0:
            self.process_recovery.mark_last_run_undone()
        self.log("=" * 50, "subtitulo")
        self.log("Deshacer organización completado", "subtitulo")
        self.log(f"Archivos restaurados a su origen: {resultado['restaurados']}")
        self.log(f"Copias eliminadas: {resultado['copias_eliminadas']}")
        if resultado["copias_editadas"]:
            self.log(f"Copias modificadas que se conservaron: {resultado['copias_editadas']}", "advertencia")
        if resultado["duplicados_perdidos"]:
            self.log(f"Duplicados que no se pudieron recuperar: {resultado['duplicados_perdidos']}", "advertencia")
        if errores:
            self.log(f"Errores durante el proceso: {errores}", "advertencia")

        mensaje = (
            f"Archivos restaurados: {resultado['restaurados']}\n"
            f"Copias eliminadas: {resultado['copias_eliminadas']}\n"
        )
        if resultado["copias_editadas"]:
            mensaje += f"\nSe conservaron {resultado['copias_editadas']} copia(s) que modificaste después de organizar."
        if resultado["duplicados_perdidos"]:
            mensaje += (
                f"\nNo se pudieron recuperar {resultado['duplicados_perdidos']} duplicado(s) "
                "porque ya no estaban en la cuarentena."
            )
        if errores:
            mensaje += (
                f"\n{errores} archivo(s) tuvieron un error. La organización sigue disponible para "
                "deshacer: corrige el problema (por ejemplo, cierra el archivo abierto) e inténtalo de nuevo."
            )
        DialogosTema.showinfo("Deshacer completado", mensaje)
        self.actualizar_estado_licencia()

    # --- Vista previa ------------------------------------------------------------
    VISTA_PREVIA_MAX = 300

    def vista_previa(self):
        """Muestra a dónde iría cada archivo SIN mover ni copiar nada.

        Usa las mismas reglas que la organización real (incluidas las reglas
        propias) sobre los primeros `VISTA_PREVIA_MAX` archivos. No hace OCR de
        recibos, para que sea inmediata."""
        origen = self.directorio_origen.get()
        destino = self.directorio_destino.get() or origen
        if not origen or not os.path.isdir(origen):
            DialogosTema.showwarning("Vista previa", "Primero elige la carpeta de origen.")
            return
        try:
            origen_path, destino_path = validate_source_destination(origen, destino, app_storage=get_app_storage_dir())
        except PathSafetyError as exc:
            DialogosTema.showerror("Rutas no seguras", str(exc))
            return
        if self.__dict__.get("_escaneo_en_curso"):
            return
        opciones = {
            "organizar_todos": self.organizar_todos.get(),
            "extension": self.tipo_archivo_seleccionado.get().lower(),
            "por_categoria": self.organizar_por_categoria.get(),
            "por_fecha": self.organizar_por_fecha.get(),
        }
        reglas = list(self._reglas)
        self._escaneo_en_curso = True
        self.log("Preparando la vista previa...", "info")

        def trabajo():
            archivos = self._construir_lista_archivos_elegibles(
                str(origen_path), opciones["extension"], organizar_todos=opciones["organizar_todos"]
            )
            motor = ModernOrganizadorArchivos()
            motor.configurar_reglas(reglas)
            filas = []
            for ruta in archivos[: self.VISTA_PREVIA_MAX]:
                ruta = Path(ruta)
                _, carpeta = motor.construir_ruta_destino(
                    destino_path, ruta, organizar_por_categoria=opciones["por_categoria"],
                    organizar_por_fecha=opciones["por_fecha"], detectar_recibos=False,
                )
                relativa = carpeta.relative_to(destino_path) if is_within(carpeta, destino_path) else carpeta
                filas.append((str(ruta.relative_to(origen_path)), str(relativa) if str(relativa) != "." else "(carpeta de destino)"))
            return len(archivos), filas

        def listo(resultado):
            self._escaneo_en_curso = False
            self._mostrar_vista_previa(destino_path, *resultado)

        def fallo(exc):
            self._escaneo_en_curso = False
            self._fallo_escaneo(exc)

        self._en_segundo_plano(trabajo, listo, fallo)

    def _mostrar_vista_previa(self, destino, total, filas):
        paleta = self._paleta()
        ventana = tk.Toplevel(self)
        ventana.title("Vista previa de la organización")
        ventana.transient(self)
        ventana.configure(bg=paleta["bg_app"])
        aplicar_barra_titulo(ventana, paleta is TEMA_OSCURO)
        ventana.geometry(f"820x520+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 60}")
        marco = ttk.Frame(ventana, padding=14)
        marco.pack(fill=tk.BOTH, expand=True)
        carpetas = len({destino_rel for _, destino_rel in filas})
        detalle = f" (se muestran los primeros {len(filas)})" if total > len(filas) else ""
        ttk.Label(
            marco,
            text=f"{total} archivo(s) irían a {carpetas} carpeta(s) dentro de {destino}{detalle}. Nada se ha movido.",
            wraplength=780,
            font=(FONT_UI, _fs(10), "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            marco,
            text="La vista previa no usa la detección de recibos por OCR; con esa opción activa, algunas imágenes podrían ir a «Recibos».",
            style="Muted.TLabel",
            wraplength=780,
        ).pack(anchor=tk.W, pady=(2, 8))
        tabla_frame = ttk.Frame(marco)
        tabla_frame.pack(fill=tk.BOTH, expand=True)
        tabla = ttk.Treeview(tabla_frame, columns=("archivo", "destino"), show="headings")
        tabla.heading("archivo", text="Archivo")
        tabla.heading("destino", text="Irá a")
        tabla.column("archivo", width=420)
        tabla.column("destino", width=340)
        for archivo, destino_rel in filas:
            tabla.insert("", tk.END, values=(archivo, destino_rel))
        barra = ttk.Scrollbar(tabla_frame, orient="vertical", command=tabla.yview)
        tabla.configure(yscrollcommand=barra.set)
        tabla.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        barra.pack(side=tk.RIGHT, fill=tk.Y)
        TooltipCelda(tabla, self._paleta)
        ttk.Button(marco, text="Cerrar", command=ventana.destroy, style="Secondary.TButton").pack(anchor=tk.E, pady=(10, 0))
        self.log(f"Vista previa lista: {total} archivo(s), {carpetas} carpeta(s).", "info")
        self._ventana_vista_previa = ventana

    # --- Historial de organizaciones -------------------------------------------------
    def mostrar_historial(self):
        """Lista las últimas organizaciones y permite deshacer cualquiera que
        no se haya deshecho todavía (con las mismas reglas que «Deshacer»)."""
        features = self._plan_features(self._plan_code_activo())
        historial = self.process_recovery.list_history()
        if not historial:
            DialogosTema.showinfo("Historial", "Todavía no hay organizaciones guardadas en el historial.")
            return
        paleta = self._paleta()
        ventana = tk.Toplevel(self)
        ventana.title("Historial de organizaciones")
        ventana.transient(self)
        ventana.configure(bg=paleta["bg_app"])
        aplicar_barra_titulo(ventana, paleta is TEMA_OSCURO)
        ventana.geometry(f"860x360+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 80}")
        marco = ttk.Frame(ventana, padding=14)
        marco.pack(fill=tk.BOTH, expand=True)
        tabla = ttk.Treeview(marco, columns=("fecha", "modo", "origen", "destino", "estado"), show="headings", height=8)
        for columna, titulo, ancho in (
            ("fecha", "Fecha (UTC)", 140), ("modo", "Modo", 70), ("origen", "Origen", 250),
            ("destino", "Destino", 250), ("estado", "Estado", 90),
        ):
            tabla.heading(columna, text=titulo)
            tabla.column(columna, width=ancho)
        for indice, resumen in enumerate(historial):
            tabla.insert(
                "", tk.END, iid=str(indice),
                values=(
                    str(resumen.get("completed_at", ""))[:16].replace("T", " "),
                    "Mover" if resumen.get("mover_en_vez_de_copiar") else "Copiar",
                    resumen.get("origen", ""), resumen.get("destino", ""),
                    "Deshecha" if resumen.get("deshecho") else "Activa",
                ),
            )
        tabla.pack(fill=tk.BOTH, expand=True)
        TooltipCelda(tabla, self._paleta)

        def deshacer():
            seleccion = tabla.selection()
            if not seleccion:
                DialogosTema.showinfo("Historial", "Selecciona una organización de la lista.")
                return
            resumen = historial[int(seleccion[0])]
            if resumen.get("deshecho"):
                DialogosTema.showinfo("Historial", "Esa organización ya fue deshecha.")
                return
            if not features.get("undo_organization", False) and not resumen.get("demo"):
                DialogosTema.showinfo(
                    "Función no disponible",
                    "Deshacer una organización solo está disponible con las licencias Pro y Premium.",
                )
                return
            ventana.destroy()
            self._deshacer_corrida(resumen, self.process_recovery.get_history_entries(resumen["run_id"]))

        botones = ttk.Frame(marco)
        botones.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(botones, text="Cerrar", command=ventana.destroy, style="Secondary.TButton").pack(side=tk.RIGHT)
        ttk.Button(botones, text="Deshacer la seleccionada", command=deshacer, style="Accent.TButton").pack(
            side=tk.RIGHT, padx=(0, 8)
        )

    # --- Reglas propias ------------------------------------------------------------------
    def _archivo_reglas(self):
        return get_app_storage_dir() / "reglas.json"

    def _cargar_reglas(self):
        """Lee las reglas guardadas y las aplica al motor de organización."""
        try:
            datos = json.loads(self._archivo_reglas().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            datos = []
        self._reglas = [r for r in datos if isinstance(r, dict)] if isinstance(datos, list) else []
        self.organizador.configurar_reglas(self._reglas)

    def _guardar_reglas(self, reglas):
        self._reglas = reglas
        atomic_write_bytes(self._archivo_reglas(), json.dumps(reglas, ensure_ascii=False, indent=2).encode("utf-8"))
        self.organizador.configurar_reglas(reglas)

    def editar_reglas(self):
        """Ventana para crear reglas propias: «si el nombre contiene X, va a la
        carpeta Y». Tienen prioridad sobre la categoría automática."""
        paleta = self._paleta()
        ventana = tk.Toplevel(self)
        ventana.title("Reglas propias")
        ventana.transient(self)
        ventana.configure(bg=paleta["bg_app"])
        aplicar_barra_titulo(ventana, paleta is TEMA_OSCURO)
        ventana.geometry(f"620x420+{self.winfo_rootx() + 120}+{self.winfo_rooty() + 80}")
        marco = ttk.Frame(ventana, padding=14)
        marco.pack(fill=tk.BOTH, expand=True)
        ttk.Label(
            marco,
            text="Si el nombre de un archivo contiene el texto, irá a la carpeta indicada en vez de a su categoría. "
            "Se revisan en orden; no importan las mayúsculas ni las tildes.",
            wraplength=580,
        ).pack(anchor=tk.W, pady=(0, 8))
        tabla = ttk.Treeview(marco, columns=("contiene", "carpeta"), show="headings", height=8)
        tabla.heading("contiene", text="Si el nombre contiene")
        tabla.heading("carpeta", text="Va a la carpeta")
        tabla.pack(fill=tk.BOTH, expand=True)
        reglas = [dict(r) for r in self._reglas]

        def refrescar():
            tabla.delete(*tabla.get_children())
            for indice, regla in enumerate(reglas):
                tabla.insert("", tk.END, iid=str(indice), values=(regla.get("contiene", ""), regla.get("carpeta", "")))

        formulario = ttk.Frame(marco)
        formulario.pack(fill=tk.X, pady=(8, 0))
        texto_var, carpeta_var = tk.StringVar(), tk.StringVar()
        ttk.Label(formulario, text="Texto").grid(row=0, column=0, sticky=tk.W)
        ttk.Entry(formulario, textvariable=texto_var, width=24).grid(row=0, column=1, padx=(4, 12))
        ttk.Label(formulario, text="Carpeta").grid(row=0, column=2, sticky=tk.W)
        ttk.Entry(formulario, textvariable=carpeta_var, width=24).grid(row=0, column=3, padx=(4, 0))

        def agregar():
            texto = texto_var.get().strip()
            carpeta = ModernOrganizadorArchivos.nombre_carpeta_seguro(carpeta_var.get())
            if len(texto) < 2 or not carpeta:
                DialogosTema.showwarning(
                    "Regla no válida",
                    "Escribe un texto de al menos 2 letras y un nombre de carpeta sin / \\ : * ? \" < > |.",
                    parent=ventana,
                )
                return
            if len(reglas) >= ModernOrganizadorArchivos.MAX_REGLAS:
                DialogosTema.showwarning("Reglas propias", "Llegaste al máximo de reglas.", parent=ventana)
                return
            reglas.append({"contiene": texto, "carpeta": carpeta})
            texto_var.set("")
            carpeta_var.set("")
            refrescar()

        def quitar():
            for iid in sorted((int(i) for i in tabla.selection()), reverse=True):
                del reglas[iid]
            refrescar()

        def guardar():
            try:
                self._guardar_reglas(reglas)
            except OSError as exc:
                DialogosTema.showerror("Reglas propias", f"No se pudieron guardar las reglas:\n{exc}", parent=ventana)
                return
            self.log(f"Reglas propias guardadas: {len(reglas)}.", "exito")
            ventana.destroy()

        botones = ttk.Frame(marco)
        botones.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(botones, text="Agregar", command=agregar, style="Secondary.TButton").pack(side=tk.LEFT)
        ttk.Button(botones, text="Quitar seleccionadas", command=quitar, style="Secondary.TButton").pack(side=tk.LEFT, padx=8)
        ttk.Button(botones, text="Cancelar", command=ventana.destroy, style="Secondary.TButton").pack(side=tk.RIGHT)
        ttk.Button(botones, text="Guardar", command=guardar, style="Accent.TButton").pack(side=tk.RIGHT, padx=(0, 8))
        refrescar()
        self._ventana_reglas = ventana

    # --- Vigilar una carpeta (Premium) -------------------------------------------------------
    INTERVALO_VIGILANCIA_MS = 60_000
    # Un archivo recién descargado puede estar incompleto: se espera a que lleve
    # este tiempo sin cambiar, y se ignoran las descargas en curso.
    SEGUNDOS_ESTABLE = 120
    EXTENSIONES_EN_DESCARGA = (".crdownload", ".part", ".partial", ".download", ".tmp", ".opdownload")

    def alternar_vigilancia(self):
        """Enciende o apaga la organización automática de la carpeta de origen
        (por ejemplo Descargas) cada minuto. Solo con usos ilimitados (Premium)."""
        if self.__dict__.get("_vigilancia_activa"):
            self._vigilancia_activa = False
            self._boton_vigilancia.configure(text="Vigilar carpeta: no")
            self.log("Vigilancia de carpeta desactivada.", "info")
            return
        features = self._plan_features(self._plan_code_activo())
        if not features.get("watch_folder") or not self.license_manager.is_feature_unlocked():
            DialogosTema.showinfo(
                "Función Premium",
                "Organizar una carpeta automáticamente está disponible con la licencia Premium, "
                "que no tiene límite de usos.",
            )
            return
        origen, destino = self.directorio_origen.get(), self.directorio_destino.get()
        try:
            validate_source_destination(origen, destino, app_storage=get_app_storage_dir())
        except PathSafetyError as exc:
            DialogosTema.showerror("Rutas no seguras", str(exc))
            return
        modo = "MOVERÁ" if self.mover_en_vez_de_copiar.get() else "COPIARÁ"
        if not DialogosTema.askyesno(
            "Vigilar carpeta",
            f"Cada minuto, la app {modo} a «{destino}» los archivos nuevos de «{origen}» con las opciones actuales, "
            "sin pedir confirmación. Espera 2 minutos a que cada archivo termine de descargarse.\n\n"
            "Cada organización queda en el historial y se puede deshacer. ¿Activar?",
        ):
            return
        self._vigilancia_activa = True
        self._boton_vigilancia.configure(text="Vigilar carpeta: sí")
        self.log(f"Vigilando {origen}. Los archivos nuevos se organizarán solos.", "exito")
        self.after(1000, self._vigilancia_tick)

    def _archivos_listos_para_vigilancia(self, origen, extension, organizar_todos):
        """Archivos del origen que ya terminaron de llegar (corre en un hilo)."""
        limite = time.time() - self.SEGUNDOS_ESTABLE
        listos = []
        for ruta in self._iterar_archivos_elegibles(origen, extension, organizar_todos):
            if ruta.lower().endswith(self.EXTENSIONES_EN_DESCARGA):
                continue
            try:
                if os.stat(ruta).st_mtime <= limite:
                    listos.append(ruta)
            except OSError:
                continue
        return listos

    def _vigilancia_tick(self):
        """Revisa la carpeta vigilada y, si hay archivos listos y la app está
        libre, los organiza sin preguntar. Se reprograma cada minuto."""
        if not self.__dict__.get("_vigilancia_activa"):
            return
        self.after(self.INTERVALO_VIGILANCIA_MS, self._vigilancia_tick)
        if self.__dict__.get("_run_in_progress") or self.__dict__.get("_escaneo_en_curso"):
            return
        features = self._plan_features(self._plan_code_activo())
        if not features.get("watch_folder") or not self.license_manager.is_feature_unlocked():
            self._vigilancia_activa = False
            self._boton_vigilancia.configure(text="Vigilar carpeta: no")
            self.log("La vigilancia de carpeta se detuvo: requiere una licencia Premium activa.", "advertencia")
            return
        origen, destino = self.directorio_origen.get(), self.directorio_destino.get()
        try:
            origen_path, destino_path = validate_source_destination(origen, destino, app_storage=get_app_storage_dir())
        except PathSafetyError as exc:
            self._vigilancia_activa = False
            self._boton_vigilancia.configure(text="Vigilar carpeta: no")
            self.log(f"La vigilancia se detuvo: {exc}", "error")
            return
        extension = self.tipo_archivo_seleccionado.get().lower()
        organizar_todos = self.organizar_todos.get()
        self._escaneo_en_curso = True

        def listo(archivos):
            self._escaneo_en_curso = False
            if archivos and self.__dict__.get("_vigilancia_activa") and not self.__dict__.get("_run_in_progress"):
                self.log(f"Vigilancia: {len(archivos)} archivo(s) nuevo(s); organizando.", "info")
                self._lanzar_organizacion(str(origen_path), str(destino_path), archivos, es_demo=False)

        def fallo(exc):
            self._escaneo_en_curso = False
            self.log(f"Vigilancia: no se pudo revisar la carpeta ({exc}).", "advertencia")

        self._en_segundo_plano(
            lambda: self._archivos_listos_para_vigilancia(str(origen_path), extension, organizar_todos), listo, fallo
        )

    # --- Aviso de versión nueva ---------------------------------------------------------------
    @staticmethod
    def _version_tupla(texto):
        numeros = re.findall(r"\d+", str(texto or ""))[:3]
        return tuple(int(n) for n in numeros) + (0,) * (3 - len(numeros))

    def _buscar_actualizacion(self, forzar=False):
        """Una vez al día, consulta en segundo plano la lista pública de
        versiones en GitHub y, si hay una más nueva, lo avisa en el registro.
        Gratis y sin cuenta; se puede apagar con FILESYNC_PRO_UPDATE_CHECK=0."""
        if os.getenv("FILESYNC_PRO_UPDATE_CHECK", "1").strip() == "0" or not self._preferencias.get("buscar_actualizaciones", True):
            return
        hoy = dt.date.today().isoformat()
        if not forzar and self._preferencias.get("ultima_busqueda_version") == hoy:
            return
        self._preferencias["ultima_busqueda_version"] = hoy
        guardar_preferencias(self._preferencias)

        def trabajo():
            req = request.Request(
                GITHUB_RELEASES_API,
                headers={"User-Agent": f"FileSync-Pro/{APP_VERSION}", "Accept": "application/vnd.github+json"},
            )
            with request.urlopen(req, timeout=8) as respuesta:  # nosec B310 - URL https fija (GITHUB_RELEASES_API)
                versiones = json.loads(respuesta.read().decode("utf-8"))
            publicadas = [v for v in versiones if isinstance(v, dict) and not v.get("draft") and v.get("tag_name")]
            return max((self._version_tupla(v["tag_name"]), v["tag_name"]) for v in publicadas) if publicadas else None

        def listo(resultado):
            if resultado and resultado[0] > self._version_tupla(APP_VERSION):
                self._version_nueva = resultado[1]
                self.log(
                    f"Hay una versión nueva de FileSync Pro ({resultado[1]}). Descárgala en {GITHUB_RELEASES_PAGE}",
                    "exito",
                )

        self._en_segundo_plano(trabajo, listo, lambda exc: LOGGER.info("No se pudo buscar actualizaciones: %s", exc))

    def _cambiar_estado_botones(self, estado):
        """Habilita/deshabilita todos los botones principales a la vez
        (mientras hay una organización en curso, por ejemplo)."""
        for boton in self._buttons:
            boton.state(["disabled"] if estado == "disabled" else ["!disabled"])

    def cancelar_organizacion(self):
        """Botón "Cancelar proceso": no detiene el hilo de golpe (eso
        podría dejar un archivo a medio copiar); en cambio, levanta una
        bandera que `_ejecutar_organizacion` revisa entre archivo y
        archivo, así que la cancelación real ocurre "al terminar el
        archivo actual", como dice el mensaje."""
        if not self._run_in_progress:
            return
        self._cancel_requested = True
        self._cancel_button.state(["disabled"])
        self.log("Cancelación solicitada; se detendrá al terminar el archivo actual.", "advertencia")

    def salir(self):
        """Maneja tanto el botón "Salir" como el botón de cerrar la
        ventana (X). Si hay una organización en curso, avisa que se puede
        continuar la próxima vez antes de cerrar (el progreso ya está
        guardado en disco por `ProcessRecoveryManager`)."""
        if self._run_in_progress:
            if DialogosTema.askyesno(
                "Salir",
                "Hay una organización en curso.\n\nSi cierras ahora, la app guardará el avance y te preguntará al volver a abrir si deseas continuar.\n\n¿Deseas salir?",
            ):
                self.process_recovery.mark_interrupted()
                self.destroy()
                return
            return
        if DialogosTema.askyesno("Salir", "¿Deseas cerrar la aplicación?"):
            self.destroy()


def main(argv=None):
    """Punto de entrada de la aplicación: crea la ventana principal y
    arranca el bucle de eventos de Tkinter (`mainloop`), que mantiene la
    app corriendo y respondiendo a clics, teclado, etc. hasta que se
    cierra la ventana. Con `--ocr-selftest [archivo]` solo comprueba el
    OCR y termina (ver `ocr_selftest`)."""
    argumentos = sys.argv[1:] if argv is None else list(argv)
    if argumentos and argumentos[0] == "--ocr-selftest":
        sys.exit(ocr_selftest(argumentos[1] if len(argumentos) > 1 else None))
    app = ModernOrganizadorGUI()
    app.mainloop()


if __name__ == "__main__":
    main()
