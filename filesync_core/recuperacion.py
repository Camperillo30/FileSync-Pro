"""Recuperación de organizaciones: manifiesto, diario, reanudar, deshacer e
historial. Separado de la ventana (`Organizador.py`, que lo reexporta)."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import uuid
from pathlib import Path

from .almacenamiento import LOGGER, get_app_storage_dir
from .journal import resolve_entries
from .safety import PathSafetyError, atomic_write_json, is_within, safe_unlink

# Nombres de archivos usados por ProcessRecoveryManager para poder reanudar
# una organización interrumpida.
PROCESS_STATE_FILE = "process_state.json"
PROCESS_MANIFEST_PREFIX = "process_manifest_"
PROCESS_JOURNAL_PREFIX = "process_journal_"


class ProcessRecoveryManager:
    """Persiste el estado de una organización para poder retomarla.

    Cuando la app organiza muchos archivos, el proceso puede tardar y
    podría interrumpirse (se cierra la app, se va la luz, etc.). Para no
    perder el progreso, esta clase guarda en disco, dentro de la carpeta de
    datos de la app:

    - Un "manifiesto" (`process_manifest_<id>.json`): la lista completa de
      archivos que se planeaba procesar en esa corrida.
    - Un "diario" (`process_journal_<id>.jsonl`): una línea JSON por cada
      archivo ya procesado (copiado/movido/duplicado/error), en el orden en
      que se fueron procesando.
    - Un archivo de estado (`process_state.json`) con la configuración de
      la corrida (origen, destino, opciones) y su estado general.

    Al reabrir la app, `rebuild_runtime_state` puede leer el diario y saber
    exactamente por dónde iba, para continuar sin repetir trabajo. Además,
    al terminar una corrida con éxito, se guarda una copia aparte
    ("last_run_...") que alimenta la función de "Deshacer última
    organización".
    """

    def __init__(self):
        self.base_dir = get_app_storage_dir()
        self.state_file = self.base_dir / PROCESS_STATE_FILE

    @staticmethod
    def _utc_now():
        """Fecha y hora actual en UTC, en texto ISO (para las marcas de tiempo del estado)."""
        return dt.datetime.now(dt.UTC).replace(tzinfo=None).isoformat()

    def _load_json_file(self, path):
        """Lee un archivo JSON y devuelve `{}` si no existe o está
        corrupto, en vez de lanzar una excepción."""
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_json_file(self, path, payload):
        """Guarda `payload` como JSON de forma atómica (nunca deja el archivo a medio escribir)."""
        atomic_write_json(path, payload)

    def load_state(self):
        """Estado guardado de la corrida actual (vacío si no hay ninguna
        en curso o guardada)."""
        state = self._load_json_file(self.state_file)
        return state if isinstance(state, dict) else {}

    def _manifest_path_for(self, run_id):
        """Ruta del manifiesto (lista de archivos planificados) de la corrida `run_id`."""
        return self.base_dir / f"{PROCESS_MANIFEST_PREFIX}{run_id}.json"

    def _journal_path_for(self, run_id):
        """Ruta del diario (una línea por archivo procesado) de la corrida `run_id`."""
        return self.base_dir / f"{PROCESS_JOURNAL_PREFIX}{run_id}.jsonl"

    def clear_run_files(self, state=None):
        """Borra el manifiesto y el diario de una corrida (pero no el
        propio `process_state.json`; para eso está `clear()`)."""
        current_state = state if isinstance(state, dict) and state else self.load_state()
        for key in ("manifest_path", "journal_path"):
            raw_path = str(current_state.get(key, "")).strip()
            if not raw_path:
                continue
            try:
                safe_unlink(raw_path, self.base_dir)
            except (OSError, PathSafetyError):
                pass

    def clear(self):
        """Borra por completo el rastro de la corrida actual (manifiesto,
        diario y el archivo de estado). Se usa cuando ya no hace falta
        poder reanudarla (terminó bien, o el usuario decidió no reanudar)."""
        state = self.load_state()
        self.clear_run_files(state)
        try:
            safe_unlink(self.state_file, self.base_dir)
        except (OSError, PathSafetyError):
            pass

    def create_run(self, config, files):
        """Empieza a rastrear una nueva corrida: borra cualquier rastro de
        una corrida anterior, genera un `run_id` único, escribe el
        manifiesto con la lista completa de archivos a procesar, crea un
        diario vacío, y guarda el estado inicial (configuración elegida +
        `status: "running"`). Devuelve ese estado."""
        self.clear()
        run_id = uuid.uuid4().hex
        manifest_path = self._manifest_path_for(run_id)
        journal_path = self._journal_path_for(run_id)
        created_at = self._utc_now()

        manifest = {
            "run_id": run_id,
            "created_at": created_at,
            "files": [str(Path(file_path)) for file_path in files],
        }
        self._save_json_file(manifest_path, manifest)
        journal_path.write_text("", encoding="utf-8")

        state = {
            "run_id": run_id,
            "status": "running",
            "created_at": created_at,
            "updated_at": created_at,
            "manifest_path": str(manifest_path),
            "journal_path": str(journal_path),
            "origen": config["origen"],
            "destino": config["destino"],
            "organizar_por_categoria": bool(config["organizar_por_categoria"]),
            "organizar_por_fecha": bool(config.get("organizar_por_fecha", True)),
            "detectar_recibos": bool(config.get("detectar_recibos", True)),
            "eliminar_duplicados": bool(config["eliminar_duplicados"]),
            "mover_en_vez_de_copiar": bool(config["mover_en_vez_de_copiar"]),
            "eliminar_carpetas_vacias": bool(config.get("eliminar_carpetas_vacias", False)),
            "organizar_todos": bool(config["organizar_todos"]),
            "tipo_archivo": config["tipo_archivo"],
            "limite_ejecucion": config["limite_ejecucion"],
            "total_archivos": len(files),
            # Corrida hecha con la demo: descuenta archivos de la demo y, aunque la demo
            # termine, se puede deshacer (ver `deshacer_ultima_organizacion`).
            "demo": bool(config.get("demo", False)),
        }
        self._save_json_file(self.state_file, state)
        return state

    def update_state(self, **fields):
        """Actualiza campos sueltos del estado de la corrida actual (por
        ejemplo el progreso: cuántos archivos van procesados) y lo guarda."""
        state = self.load_state()
        if not state:
            return {}
        state.update(fields)
        state["updated_at"] = self._utc_now()
        self._save_json_file(self.state_file, state)
        return state

    def mark_interrupted(self):
        """Marca la corrida como "interrumpida" (no llegó a completarse),
        a menos que ya estuviera marcada como completada. Se llama, por
        ejemplo, si el usuario cancela o cierra la app a mitad de proceso,
        para que la próxima vez se le ofrezca reanudarla."""
        state = self.load_state()
        if not state:
            return {}
        if state.get("status") == "completed":
            return state
        state["status"] = "interrupted"
        state["updated_at"] = self._utc_now()
        self._save_json_file(self.state_file, state)
        return state

    def mark_completed(self, summary=None):
        """Marca la corrida como terminada con éxito, guarda un resumen
        opcional, preserva una copia para poder deshacerla después
        (`_preservar_ultima_ejecucion`) y finalmente limpia los archivos
        temporales de recuperación (ya no hace falta poder "reanudarla")."""
        state = self.load_state()
        if not state:
            return
        if summary:
            state["summary"] = summary
        state["status"] = "completed"
        state["updated_at"] = self._utc_now()
        self._save_json_file(self.state_file, state)
        self._preservar_ultima_ejecucion(state)
        self.clear()

    def _last_run_manifest_path(self):
        """Copia del manifiesto de la última corrida completada (la usa "Deshacer")."""
        return self.base_dir / "last_run_manifest.json"

    def _last_run_journal_path(self):
        """Copia del diario de la última corrida completada (la usa "Deshacer")."""
        return self.base_dir / "last_run_journal.jsonl"

    def _last_run_summary_path(self):
        """Resumen de la última corrida completada (origen, destino, si se deshizo...)."""
        return self.base_dir / "last_run_summary.json"

    def _preservar_ultima_ejecucion(self, state):
        """Copia el manifest y journal de la ejecución que acaba de terminar,
        para que 'Deshacer última organización' pueda usarlos incluso después
        de que clear() borre los archivos temporales de recuperación."""
        try:
            journal_path = Path(str(state.get("journal_path", "")).strip())
            manifest_path = Path(str(state.get("manifest_path", "")).strip())
            if journal_path.exists():
                shutil.copyfile(journal_path, self._last_run_journal_path())
            if manifest_path.exists():
                shutil.copyfile(manifest_path, self._last_run_manifest_path())
            resumen = {
                "run_id": state.get("run_id", ""),
                "completed_at": self._utc_now(),
                "destino": state.get("destino", ""),
                "origen": state.get("origen", ""),
                "mover_en_vez_de_copiar": bool(state.get("mover_en_vez_de_copiar", False)),
                "deshecho": False,
                "demo": bool(state.get("demo", False)),
                "procesados": int((state.get("summary") or {}).get("procesados", 0) or 0),
            }
            self._save_json_file(self._last_run_summary_path(), resumen)
            self._guardar_en_historial(state, resumen)
        except (OSError, PathSafetyError):
            LOGGER.warning("No se pudo guardar la copia para deshacer la organización.", exc_info=True)

    def get_last_run_summary(self):
        """Resumen de la última organización completada (origen, destino,
        si se movieron o copiaron archivos, si ya se deshizo)."""
        summary = self._load_json_file(self._last_run_summary_path())
        return summary if isinstance(summary, dict) else {}

    def get_last_run_journal_entries(self):
        """Lee línea por línea el diario de la última corrida completada y
        devuelve la lista de eventos (uno por archivo procesado), usados
        por "Deshacer última organización" para saber qué mover de
        vuelta."""
        journal_path = self._last_run_journal_path()
        if not journal_path.exists():
            return []
        entries = []
        try:
            with journal_path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            pass
        return entries

    def mark_last_run_undone(self):
        """Marca en el resumen guardado que la última organización ya fue
        deshecha (para no permitir deshacerla dos veces)."""
        resumen = self.get_last_run_summary()
        if not resumen:
            return
        resumen["deshecho"] = True
        self._save_json_file(self._last_run_summary_path(), resumen)

    def get_manifest_files(self, state):
        """Lista completa de archivos que se planeaba procesar en la
        corrida guardada en `state` (leída de su manifiesto)."""
        manifest_path = Path(str(state.get("manifest_path", "")).strip())
        manifest = self._load_json_file(manifest_path)
        files = manifest.get("files", []) if isinstance(manifest, dict) else []
        return [str(Path(file_path)) for file_path in files if str(file_path).strip()]

    def rebuild_runtime_state(self, state):
        """Reconstruye, a partir del diario de una corrida interrumpida,
        por dónde se debe continuar: el índice del siguiente archivo a
        procesar, los contadores (procesados/duplicados/errores), las
        categorías ya usadas y el mapa de hashes ya vistos (para seguir
        detectando duplicados correctamente al reanudar).

        Las líneas "pending" (intención escrita justo antes de mover un
        archivo) se resuelven mirando el disco con `resolve_entries`: si el
        corte ocurrió durante el movimiento, se sabe si el archivo llegó."""
        snapshot = {
            "next_index": 0,
            "procesados": 0,
            "duplicados": 0,
            "errores": 0,
            "ya_organizados": 0,
            "categorias_usadas": set(),
            "hashes": {},
        }
        journal_path = Path(str(state.get("journal_path", "")).strip())
        entries = self._read_journal(journal_path)
        if not entries:
            return snapshot
        move_mode = bool(state.get("mover_en_vez_de_copiar", True))
        for entry in resolve_entries(entries, move_mode):
            try:
                index = int(entry.get("index", -1))
            except (TypeError, ValueError):
                index = -1
            if index >= 0:
                snapshot["next_index"] = max(snapshot["next_index"], index + 1)
            status = entry.get("status")
            categoria = str(entry.get("categoria", "")).strip()
            if categoria:
                snapshot["categorias_usadas"].add(categoria)
            file_hash = str(entry.get("hash", "")).strip()
            dest = str(entry.get("destino", "")).strip()
            if status in {"copied", "moved"}:
                snapshot["procesados"] += 1
                if file_hash and dest:
                    snapshot["hashes"][file_hash] = dest
            elif status == "already":
                snapshot["ya_organizados"] += 1
                if file_hash and dest:
                    snapshot["hashes"].setdefault(file_hash, dest)
            elif status == "duplicate":
                snapshot["duplicados"] += 1
            elif status in {"error", "missing"}:
                snapshot["errores"] += 1
        return snapshot

    @staticmethod
    def _read_journal(journal_path):
        """Lee un diario `.jsonl` y devuelve sus eventos (ignora líneas dañadas)."""
        entries = []
        if not journal_path or not Path(journal_path).is_file():
            return entries
        try:
            with Path(journal_path).open("r", encoding="utf-8") as handle:
                for raw_line in handle:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(entry, dict):
                        entries.append(entry)
        except OSError:
            return entries
        return entries

    # --- Historial de organizaciones (para deshacer cualquiera reciente) ---
    HISTORY_DIR = "historial_organizaciones"
    HISTORY_LIMIT = 5

    def _history_root(self):
        return self.base_dir / self.HISTORY_DIR

    def _guardar_en_historial(self, state, resumen):
        """Copia el diario y el resumen de una corrida terminada al historial
        y conserva solo las `HISTORY_LIMIT` más recientes."""
        run_id = str(state.get("run_id", "")).strip()
        journal_path = Path(str(state.get("journal_path", "")).strip())
        if not run_id or not journal_path.is_file():
            return
        carpeta = self._history_root() / run_id
        carpeta.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(journal_path, carpeta / "journal.jsonl")
        self._save_json_file(carpeta / "summary.json", resumen)
        corridas = sorted(
            (c for c in self._history_root().iterdir() if c.is_dir()),
            key=lambda c: c.stat().st_mtime,
            reverse=True,
        )
        for vieja in corridas[self.HISTORY_LIMIT:]:
            for archivo in vieja.iterdir():
                safe_unlink(archivo, self.base_dir)
            vieja.rmdir()

    def list_history(self):
        """Resúmenes de las organizaciones recientes, de la más nueva a la más vieja."""
        root = self._history_root()
        if not root.is_dir():
            return []
        resumenes = []
        for carpeta in root.iterdir():
            resumen = self._load_json_file(carpeta / "summary.json") if carpeta.is_dir() else {}
            if isinstance(resumen, dict) and resumen.get("run_id"):
                resumenes.append(resumen)
        return sorted(resumenes, key=lambda r: str(r.get("completed_at", "")), reverse=True)

    def get_history_entries(self, run_id):
        """Eventos del diario de una organización del historial."""
        carpeta = self._history_root() / str(run_id)
        if not is_within(carpeta, self._history_root()):
            return []
        return self._read_journal(carpeta / "journal.jsonl")

    def mark_history_undone(self, run_id):
        """Marca como deshecha una organización del historial (y la última, si es la misma)."""
        carpeta = self._history_root() / str(run_id)
        resumen = self._load_json_file(carpeta / "summary.json")
        if isinstance(resumen, dict) and resumen:
            resumen["deshecho"] = True
            self._save_json_file(carpeta / "summary.json", resumen)
        ultima = self.get_last_run_summary()
        if ultima.get("run_id") == run_id:
            self.mark_last_run_undone()
