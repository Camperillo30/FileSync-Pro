"""Actualización desde la propia app («Actualizar ahora»), solo en Windows.

Descarga el instalador de la última versión publicada en GitHub, comprueba que sea exactamente el
archivo publicado y lo ejecuta mostrando solo la barra de progreso. El instalador espera a que la
app se cierre, reemplaza la versión anterior (mismo AppId) y la vuelve a abrir. Los datos del
usuario están en otra carpeta y no se tocan.

Seguridad: la descarga solo se acepta del repositorio de la app, por HTTPS, y su SHA-256 tiene que
coincidir con el que calcula GitHub al publicar (campo «digest»). Si falta o no coincide, el
archivo se borra y no se ejecuta. No necesita servidores propios ni tiene costo.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

PREFIJO_TEMPORAL = "sca-actualizacion-"
TAMANO_MAXIMO = 500 * 1024 * 1024
_BLOQUE = 256 * 1024


class ErrorActualizacion(Exception):
    """No se pudo actualizar. El texto se le puede mostrar al usuario."""


@dataclass(frozen=True)
class Instalador:
    version: str
    url: str
    sha256: str
    tamano: int


def version_tupla(texto: str) -> tuple[int, int, int]:
    """«v3.10.0» -> (3, 10, 0), para comparar versiones."""
    n = [int(x) for x in re.findall(r"\d+", str(texto or "").split("-")[0])[:3]]
    n += [0] * (3 - len(n))
    return n[0], n[1], n[2]


def puede_actualizarse() -> bool:
    """True solo en la app instalada con el instalador de Windows (tiene su desinstalador al lado).
    Desde el código, en Mac o con un .exe suelto se sigue usando la página de descargas."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    return any(Path(sys.executable).parent.glob("unins*.exe"))


def _abrir(url: str, agente: str, timeout: float):
    if not url.startswith("https://"):
        raise ErrorActualizacion("La dirección de descarga no es segura.")
    req = urllib.request.Request(url, headers={"User-Agent": agente})  # noqa: S310 - https comprobado arriba
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310  # nosec B310


def buscar_instalador(repo: str, archivo: str, version_actual: str) -> Instalador:
    """Datos del instalador de la última versión definitiva publicada en `repo`."""
    with _abrir(f"https://api.github.com/repos/{repo}/releases/latest", archivo, 10) as resp:
        datos = json.loads(resp.read(2_000_000).decode("utf-8"))
    etiqueta = str(datos.get("tag_name") or "")
    if datos.get("draft") or datos.get("prerelease") or "-" in etiqueta \
            or version_tupla(etiqueta) <= version_tupla(version_actual):
        raise ErrorActualizacion("Ya tienes la última versión.")
    for asset in datos.get("assets") or []:
        if asset.get("name") != archivo:
            continue
        url = str(asset.get("browser_download_url") or "")
        sha = re.fullmatch(r"sha256:([0-9a-f]{64})", str(asset.get("digest") or "").lower())
        tamano = int(asset.get("size") or 0)
        if not url.lower().startswith(f"https://github.com/{repo}/releases/download/".lower()) \
                or sha is None or not 0 < tamano <= TAMANO_MAXIMO:
            raise ErrorActualizacion("No se pudo comprobar que el instalador publicado sea auténtico.")
        return Instalador(etiqueta.lstrip("vV"), url, sha.group(1), tamano)
    raise ErrorActualizacion("La versión nueva todavía se está publicando. Inténtalo en unos minutos.")


def descargar(inst: Instalador, archivo: str, al_avanzar: Callable[[int], None] | None = None) -> Path:
    """Descarga el instalador a una carpeta temporal nueva y lo comprueba. Devuelve su ruta;
    si algo falla, no deja nada en el disco."""
    carpeta = Path(tempfile.mkdtemp(prefix=PREFIJO_TEMPORAL))
    ruta = carpeta / archivo
    try:
        suma, recibido, ultimo = hashlib.sha256(), 0, -1
        with _abrir(inst.url, archivo, 30) as resp, open(ruta, "wb") as salida:
            while bloque := resp.read(_BLOQUE):
                recibido += len(bloque)
                if recibido > inst.tamano:
                    break
                suma.update(bloque)
                salida.write(bloque)
                porcentaje = recibido * 100 // inst.tamano
                if al_avanzar is not None and porcentaje != ultimo:
                    ultimo = porcentaje
                    al_avanzar(porcentaje)
        if recibido != inst.tamano or suma.hexdigest() != inst.sha256:
            raise ErrorActualizacion("La descarga llegó incompleta o alterada, así que no se instaló.")
        return ruta
    except BaseException:
        shutil.rmtree(carpeta, ignore_errors=True)
        raise


def entorno_limpio(entorno: dict[str, str], meipass: str) -> dict[str, str]:
    """Entorno para el instalador sin rastros de PyInstaller. La app nueva lo hereda: sin esto
    intentaría usar la carpeta temporal de la versión vieja, que ya no existe."""
    limpio = {}
    for clave, valor in entorno.items():
        if clave.upper().startswith(("_PYI_", "_MEIPASS")):
            continue
        if meipass and meipass.lower() in valor.lower():
            if clave.upper() != "PATH":
                continue
            valor = os.pathsep.join(p for p in valor.split(os.pathsep) if meipass.lower() not in p.lower())
        limpio[clave] = valor
    limpio["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return limpio


def lanzar_instalador(ruta: Path, sha256: str) -> None:
    """Ejecuta el instalador. Quien llama debe cerrar la app enseguida: el instalador la espera."""
    with open(ruta, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != sha256:
            raise ErrorActualizacion("El instalador cambió después de descargarse, así que no se ejecutó.")
    # En un .exe de un solo archivo, el proceso padre es el arrancador de PyInstaller, que mantiene
    # ocupado el .exe hasta que termina de limpiar: el instalador espera a los dos.
    pids = f"{os.getpid()},{os.getppid()}"
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    subprocess.Popen(  # noqa: S603  # nosec B603
        [str(ruta), "/SILENT", "/SP-", "/NORESTART", "/REABRIR=1", f"/ESPERAR={pids}"],
        cwd=str(ruta.parent), close_fds=True,
        env=entorno_limpio(dict(os.environ), str(getattr(sys, "_MEIPASS", ""))),
    )


def limpiar_restos() -> None:
    """Borra instaladores de actualizaciones anteriores (más de una hora, por si hay otra en curso)."""
    for carpeta in Path(tempfile.gettempdir()).glob(PREFIJO_TEMPORAL + "*"):
        try:
            if time.time() - carpeta.stat().st_mtime > 3600:
                shutil.rmtree(carpeta, ignore_errors=True)
        except OSError:
            continue
