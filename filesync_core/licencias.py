"""Licencias de FileSync Pro: estado local (`LicenseManager`) y canje de códigos
con Make (`MakeCodeLicenseClient`).

Se separó de `Organizador.py`, que las reexporta para que el código y las pruebas
que las importan desde allí sigan funcionando.

Importante: este módulo lee variables de entorno al importarse (modo
desarrollador, simulación de cliente). `Organizador.py` lo importa DESPUÉS de
cargar el `.env` y la configuración embebida.
"""

from __future__ import annotations

import base64
import ctypes
import datetime as dt
import hashlib
import json
import os
import platform
import re
import sys
import threading
import uuid
from pathlib import Path
from urllib import error, request

from .almacenamiento import APP_NAME, LOGGER, get_app_storage_dir
from .platform_compat import IS_MAC, mac_hardware_uuid
from .rsa_verify import InvalidPublicKey, load_public_key_pem, verify_pkcs1_sha256
from .safety import atomic_write_bytes

IS_FROZEN = bool(getattr(sys, "frozen", False))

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


class LicensingError(Exception):
    """Error genérico para problemas relacionados con la licencia (activación,
    validación, límites de uso, etc.)."""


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
        poder retomar la verificación aunque cierre y reabra la app.

        Con una licencia vigente no cambia nada: es una renovación o un cambio de
        licencia, y borrar la fecha o el plan bloquearía la que ya está pagada
        (la respuesta firmada dejaría de coincidir). El pago nuevo se ve al
        volver a consultar a Make."""
        if (
            self.state.get("status") == "active"
            and self.state.get("license_key")
            and not self.is_subscription_expired()
        ):
            return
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
       con los datos de la licencia más `rsa_sig`: una firma RSA de
       `código_hash|equipo|nonce|plan|referencia|meses|creado` hecha con la clave
       privada del servidor de firmas (Apps Script). La app la verifica con la
       clave pública antes de creer la respuesta.

    Duración: `meses` vale 1 en una licencia mensual (30 días) y 12 en una anual
    (365 días), contados desde `created_at` (ver `expiration_from`).

    Renovación: con cada pago nuevo del mismo correo, Make suma los meses pagados
    a los que ya tenía, así que renovar antes de vencer no pierde días. Si cambia
    de licencia, Make convierte el tiempo restante a su valor en la nueva. La app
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
    YEAR_EXTRA_DAYS = 5  # Días extra por cada 12 meses: así un año son 365 días y no 360.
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

    def __init__(self, redeem_url, public_key_pem, state_provider=None):
        self.redeem_url = self._url_segura(redeem_url)
        # Clave pública RSA del servidor de firmas (ver `docs/LICENCIAS_RSA.md`).
        # Toda respuesta de Make debe traer `rsa_sig`, firmada con la clave
        # privada que solo tiene el servidor: la app no lleva nada con qué firmar.
        self.public_key = None
        self.public_key_error = ""
        if (public_key_pem or "").strip():
            try:
                self.public_key = load_public_key_pem(public_key_pem)
            except InvalidPublicKey as exc:
                # Una clave mal pegada no debe impedir que la app abra: se avisa en
                # el registro y las activaciones fallan con un mensaje claro.
                # build.ps1 y la publicación en GitHub no compilan con una clave así.
                self.public_key_error = str(exc)
                LOGGER.error("FILESYNC_PRO_LICENSE_PUBLIC_KEY no es válida: %s", exc)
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
        """Comprueba `rsa_sig` de una respuesta de Make: RSA PKCS#1 v1.5 SHA-256
        sobre los campos unidos con "|". Sin clave pública no hay nada que
        verificar y la respuesta se rechaza."""
        if self.public_key is None:
            return False
        message = "|".join(parts)
        return verify_pkcs1_sha256(self.public_key, message.encode("utf-8"), data.get("rsa_sig", ""))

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
        (hora de Bogotá, texto "AAAA-MM-DDTHH:MM:SS") y de los meses pagados:
        30 días por mes, y 365 por cada 12 meses. El escenario de pagos de Make
        usa la misma fórmula (`meses * 30 + floor(meses / 12) * 5`).
        Devuelve "" si la fecha no se puede interpretar."""
        try:
            created = dt.datetime.strptime(str(created_at).strip()[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return ""
        try:
            months = max(int(float(str(meses).strip() or 1)), 1)
        except ValueError:
            months = 1
        days = cls.SUBSCRIPTION_DAYS * months + cls.YEAR_EXTRA_DAYS * (months // 12)
        expires = created.replace(tzinfo=cls.SERVER_TZ) + dt.timedelta(days=days)
        return expires.isoformat()

    # --- comunicación con Make ---

    def _redeem(self, email, code, device_id, timeout=15):
        """Canjea (o re-consulta) un código en Make. Devuelve un dict:
        `{"ok": True, "plan_code", "expires_at", "reference", "code_hash", "code"}`
        o `{"ok": False, "error": "invalid" | "used" | "other_app"}`.
        Lanza `LicensingError` si no hay conexión, la respuesta no es JSON o la
        firma no coincide."""
        if not self.redeem_url or self.public_key is None:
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
        La respuesta va firmada con RSA sobre `llave|equipo|nonce|estado` (`rsa_sig`).

        Devuelve "granted" o "used". Lanza `LicensingError` si no hay conexión, la
        respuesta no es válida o la firma no coincide (la demo NO arranca sin Make)."""
        if not self.redeem_url or self.public_key is None:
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

    # --- recuperar un código perdido ---

    RECOVERY_KEY_PREFIX = "fsmail-"

    def request_code_recovery(self, email, timeout=15):
        """Pide a Make que reenvíe el código de activación al correo de la compra.

        Make solo guarda el hash del código, pero puede volver a calcularlo con la
        referencia del pago y su clave secreta: el cliente recibe el MISMO código y
        los equipos ya activados siguen igual. El código viaja únicamente a ese
        correo, nunca en esta respuesta, y la respuesta es la misma exista o no una
        compra (así nadie averigua qué correos son clientes).

        Lanza `LicensingError` si no hay conexión o el servicio no lo aceptó."""
        if not self.redeem_url:
            raise LicensingError(self._NO_URL_MSG)
        normalized = str(email or "").strip().lower()
        key = self.RECOVERY_KEY_PREFIX + hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        body = json.dumps({"v": 1, "action": "recuperar", "code_hash": key, "email": normalized}).encode("utf-8")
        req = request.Request(
            self.redeem_url, data=body, method="POST",
            headers={"User-Agent": "FileSync-Pro/3", "Content-Type": "application/json"},
        )
        try:
            with request.urlopen(req, timeout=timeout) as response:  # nosec B310 - solo https (ver _url_segura)
                data = json.loads(response.read().decode("utf-8"))
        except (error.URLError, error.HTTPError, OSError, ValueError) as exc:
            raise LicensingError(self._CONNECTION_MSG) from exc
        if not isinstance(data, dict) or not data.get("ok") or data.get("recuperar") != "recibido":
            raise LicensingError(self._CONNECTION_MSG)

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
