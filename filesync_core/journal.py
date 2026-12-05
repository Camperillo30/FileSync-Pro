"""Diario de organización: cómo leerlo y cómo deshacer lo que registra.

Cada organización escribe un diario (`process_journal_<id>.jsonl`) con una
línea JSON por evento. Para cada archivo puede haber:

- una línea `"pending"` justo ANTES de moverlo o copiarlo (la intención), y
- una línea final: `"moved"`, `"copied"`, `"duplicate"`, `"already"`,
  `"missing"` o `"error"`.

Si la app o el equipo se apagan entre las dos, solo queda la línea
`"pending"`. `resolve_entries` decide qué pasó mirando el disco, y
`undo_entries` usa ese resultado para devolver todo a su lugar. Este módulo
no importa Tkinter, así que se prueba sin abrir ninguna ventana.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path

from .safety import is_within

FINAL_STATUSES = frozenset({"moved", "copied", "duplicate", "already", "missing", "error"})


def resolve_entries(entries: Iterable[dict], move_mode: bool) -> list[dict]:
    """Devuelve un evento final por archivo, en el orden del diario.

    Una línea final reemplaza a la `"pending"` del mismo índice. Una
    `"pending"` sin línea final se resuelve con el disco:
    - si el destino existe y (al mover) el origen ya no está → se movió;
    - si el destino existe y se estaba copiando → se copió;
    - en otro caso el archivo no llegó a tocarse y se descarta.
    Las líneas sin índice (diarios viejos) se conservan tal cual.
    """
    finals: dict[int, dict] = {}
    pendings: dict[int, dict] = {}
    order: list[int] = []
    loose: list[dict] = []
    for entry in entries:
        try:
            index = int(entry.get("index", -1))
        except (TypeError, ValueError):
            index = -1
        status = entry.get("status", "")
        if index < 0:
            loose.append(entry)
            continue
        if index not in finals and index not in pendings:
            order.append(index)
        if status == "pending":
            pendings[index] = entry
        elif status in FINAL_STATUSES:
            finals[index] = entry
    resolved: list[dict] = []
    for index in order:
        if index in finals:
            resolved.append(finals[index])
            continue
        pending = pendings[index]
        source = str(pending.get("origen", ""))
        destination = str(pending.get("destino", ""))
        if not destination or not os.path.exists(destination):
            continue
        if move_mode and source and os.path.exists(source):
            continue
        guess = dict(pending)
        guess["status"] = "moved" if move_mode else "copied"
        guess["resolved_from_pending"] = True
        resolved.append(guess)
    return loose + resolved


def next_index(entries: Iterable[dict], move_mode: bool) -> int:
    """Índice del primer archivo que falta procesar al reanudar."""
    resolved = resolve_entries(entries, move_mode)
    indices = [int(e.get("index", -1)) for e in resolved if int(e.get("index", -1)) >= 0]
    return max(indices) + 1 if indices else 0


def _copy_unchanged(path: Path, entry: dict) -> bool:
    """True si la copia sigue igual que cuando la app la creó.

    Los diarios anteriores a esta versión no guardaban tamaño ni fecha; en ese
    caso se asume que no cambió (comportamiento anterior)."""
    if "size" not in entry or "mtime_ns" not in entry:
        return True
    try:
        info = path.stat()
    except OSError:
        return False
    return info.st_size == int(entry["size"]) and info.st_mtime_ns == int(entry["mtime_ns"])


def undo_entries(
    entries: Iterable[dict],
    *,
    destination_root: str | Path | None,
    quarantine_root: str | Path,
    move_mode: bool,
    unique_name: Callable[[Path, str], Path],
    log: Callable[[str, str], None] = lambda message, kind: None,
) -> dict:
    """Revierte una organización y devuelve los contadores del resultado.

    - Archivos movidos: vuelven a su carpeta de origen (con nombre único si
      allí ya hay otro archivo con su nombre).
    - Copias: se borran, salvo que el usuario las haya modificado después.
    - Duplicados en cuarentena: vuelven a su origen.
    Solo se tocan rutas dentro del destino de esa organización o de la
    cuarentena. Si un archivo ya había sido devuelto (por un intento anterior
    de deshacer), se cuenta como devuelto y no como error, así que repetir
    "Deshacer" después de un fallo es seguro.
    """
    result = {"restaurados": 0, "copias_eliminadas": 0, "copias_editadas": 0, "duplicados_perdidos": 0, "errores": 0}
    root = Path(destination_root) if destination_root else None
    for entry in resolve_entries(entries, move_mode):
        status = entry.get("status", "")
        if status not in {"moved", "copied", "duplicate"}:
            continue
        source = str(entry.get("origen", ""))
        destination = str(entry.get("destino", ""))
        try:
            if status == "duplicate" and not destination:
                continue  # Al copiar, los duplicados nunca se movieron.
            allowed = (root is not None and is_within(destination, root)) or (
                status == "duplicate" and is_within(destination, quarantine_root)
            )
            if not destination or not allowed:
                result["errores"] += 1
                log(f"Se rechazó una ruta de recuperación no segura: {destination}", "error")
                continue
            destination_path = Path(destination)
            source_path = Path(source)
            if status in {"moved", "duplicate"}:
                if not destination_path.exists():
                    if source and source_path.exists():
                        result["restaurados"] += 1  # Ya devuelto antes.
                    elif status == "duplicate":
                        result["duplicados_perdidos"] += 1
                    else:
                        result["errores"] += 1
                        log(f"No se pudo deshacer, ya no existe: {destination_path}", "advertencia")
                    continue
                if not source:
                    result["errores"] += 1
                    continue
                source_path.parent.mkdir(parents=True, exist_ok=True)
                final = unique_name(source_path.parent, source_path.name)
                shutil.move(str(destination_path), str(final))
                result["restaurados"] += 1
            else:
                if not destination_path.exists():
                    continue
                if not _copy_unchanged(destination_path, entry):
                    result["copias_editadas"] += 1
                    log(f"Se conservó una copia modificada después de organizar: {destination_path}", "advertencia")
                    continue
                os.remove(destination_path)
                result["copias_eliminadas"] += 1
        except OSError as exc:
            result["errores"] += 1
            log(f"Error al deshacer {source or destination}: {exc}", "error")
    return result
