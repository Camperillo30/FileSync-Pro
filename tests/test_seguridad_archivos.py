"""Pruebas de las correcciones de seguridad de archivos (auditoría B1, B2, B3,
B9, B12, B13, B14 y B15). Cada prueba reproduce el problema original."""

import json
import os
from pathlib import Path

import pytest

from filesync_core import journal
from filesync_core.platform_compat import walk_files
from filesync_core.safety import PathSafetyError, protected_folder_reason, validate_source_destination


# --- B1: carpetas protegidas -------------------------------------------------
@pytest.fixture(autouse=True)
def temporal_aparte(tmp_path, monkeypatch):
    """Las carpetas de prueba viven dentro de la carpeta temporal del sistema,
    que la app permite a propósito; aquí se mueve la "temporal" a otro lado
    para que las reglas de carpetas protegidas se apliquen de verdad."""
    otra = tmp_path / "_temporal_del_sistema"
    otra.mkdir()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(otra))


def test_rechaza_la_carpeta_de_usuario_completa(tmp_path):
    home = tmp_path / "Usuario"
    (home / "Descargas").mkdir(parents=True)
    assert protected_folder_reason(home, home=home)
    assert protected_folder_reason(tmp_path, home=home)  # carpeta que contiene al usuario
    assert protected_folder_reason(home / "Descargas", home=home) is None


def test_el_destino_puede_ser_la_carpeta_de_usuario(tmp_path):
    home = tmp_path / "Usuario"
    home.mkdir()
    assert protected_folder_reason(home, home=home, as_source=False) is None


def test_rechaza_la_raiz_del_disco(tmp_path):
    raiz = Path(tmp_path.anchor)
    assert protected_folder_reason(raiz, home=tmp_path, platform="linux")


def test_rechaza_appdata_en_windows_pero_permite_temp(tmp_path, monkeypatch):
    home = tmp_path / "Usuario"
    appdata = home / "AppData" / "Roaming" / "OtroPrograma"
    appdata.mkdir(parents=True)
    temporal = home / "AppData" / "Local" / "Temp"
    temporal.mkdir(parents=True)
    assert protected_folder_reason(appdata, home=home, platform="win")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(temporal))
    assert protected_folder_reason(temporal / "x", home=home, platform="win") is None


def test_rechaza_program_files_en_windows(tmp_path, monkeypatch):
    programas = tmp_path / "Program Files"
    (programas / "App").mkdir(parents=True)
    monkeypatch.setenv("ProgramFiles", str(programas))
    assert protected_folder_reason(programas / "App", home=tmp_path / "u", platform="win")


def test_rechaza_library_en_macos(tmp_path):
    home = tmp_path / "ana"
    (home / "Library" / "Preferences").mkdir(parents=True)
    assert protected_folder_reason(home / "Library" / "Preferences", home=home, platform="mac")


def test_rechaza_los_datos_de_la_app(tmp_path):
    datos_app = tmp_path / "FileSyncPro"
    datos_app.mkdir()
    assert protected_folder_reason(datos_app, home=tmp_path / "u", app_storage=datos_app)
    assert protected_folder_reason(tmp_path, home=tmp_path / "u", app_storage=datos_app)


def test_validacion_rechaza_origen_protegido(tmp_path):
    home = tmp_path / "Usuario"
    home.mkdir()
    with pytest.raises(PathSafetyError, match="Origen no permitido"):
        validate_source_destination(home, tmp_path / "destino", home=home)


# --- B14: archivos de sistema de Windows --------------------------------------
def test_walk_files_omite_archivos_de_sistema_de_windows(tmp_path):
    (tmp_path / "desktop.ini").write_text("x")
    (tmp_path / "Thumbs.db").write_text("x")
    (tmp_path / "foto.jpg").write_text("x")
    (tmp_path / "$RECYCLE.BIN").mkdir()
    (tmp_path / "$RECYCLE.BIN" / "borrado.txt").write_text("x")
    vistos = [Path(r) / f for r, _, files in walk_files(tmp_path, windows=True, mac=False) for f in files]
    assert [p.name for p in vistos] == ["foto.jpg"]


# --- Interfaz mínima para correr la organización sin ventana --------------------
@pytest.fixture()
def org(tmp_path, monkeypatch):
    pytest.importorskip("tkinter")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    import Organizador

    monkeypatch.setattr(Organizador.LicenseManager, "is_developer_access_enabled", lambda self: False)
    return Organizador


class _Var:
    def __init__(self, value=True):
        self.value = value

    def get(self):
        return self.value


def _gui(org):
    gui = org.ModernOrganizadorGUI.__new__(org.ModernOrganizadorGUI)
    gui.license_manager = org.LicenseManager()
    gui.process_recovery = org.ProcessRecoveryManager()
    gui.organizador = org.ModernOrganizadorArchivos()
    gui._cancel_requested = False
    gui._recovery_batch_size = 50
    gui._progress_batch_size = 100
    gui._log_batch_size = 250
    gui._last_recovery_update = 0.0
    gui._demo_corte_info = None
    gui._corrida_demo = False
    gui.organizar_todos = _Var(True)
    gui.logs = []
    gui.after = lambda _ms, *args: gui.logs.append(args)
    return gui


def _organizar(gui, origen, destino, mover=True, duplicados=False, archivos=None):
    files = archivos if archivos is not None else gui._construir_lista_archivos_elegibles(str(origen), "")
    run_state = gui.process_recovery.create_run(
        {
            "origen": str(origen), "destino": str(destino), "organizar_por_categoria": True,
            "organizar_por_fecha": False, "detectar_recibos": False,
            "eliminar_duplicados": duplicados, "mover_en_vez_de_copiar": mover,
            "organizar_todos": True, "tipo_archivo": "", "limite_ejecucion": None, "demo": False,
        },
        files,
    )
    gui.organizador.reset()
    gui._ejecutar_organizacion(files, run_state, 0)
    return run_state


def test_la_lista_no_incluye_los_datos_de_la_app(org, tmp_path):
    gui = _gui(org)
    gui.license_manager._save_state()
    (tmp_path / "foto.jpg").write_text("x")
    lista = gui._construir_lista_archivos_elegibles(str(tmp_path), "")
    assert [Path(p).name for p in lista] == ["foto.jpg"]


# --- B2: reorganizar la misma carpeta ------------------------------------------
def test_reorganizar_la_misma_carpeta_no_renombra(org, tmp_path):
    carpeta = tmp_path / "Descargas"
    carpeta.mkdir()
    (carpeta / "informe.pdf").write_text("pdf")
    (carpeta / "cancion.mp3").write_text("mp3")
    _organizar(_gui(org), carpeta, carpeta)
    gui2 = _gui(org)
    _organizar(gui2, carpeta, carpeta)
    assert sorted(p.name for p in (carpeta / "Documentos").iterdir()) == ["informe.pdf"]
    assert sorted(p.name for p in (carpeta / "Audio").iterdir()) == ["cancion.mp3"]
    assert gui2.organizador.estadisticas["ya_organizados"] == 2
    assert gui2.organizador.estadisticas["procesados"] == 0


# --- B3: un error no detiene la corrida -----------------------------------------
def test_un_error_al_crear_carpeta_no_detiene_la_corrida(org, tmp_path, monkeypatch):
    origen, destino = tmp_path / "o", tmp_path / "d"
    origen.mkdir()
    for i in range(30):
        (origen / f"a{i:02d}.txt").write_text(str(i))
    (origen / "z.mp3").write_text("x")
    real_mkdir = Path.mkdir

    def mkdir_falla(self, *a, **k):
        if self.name == "Audio":
            raise PermissionError("acceso denegado")
        return real_mkdir(self, *a, **k)

    monkeypatch.setattr(Path, "mkdir", mkdir_falla)
    gui = _gui(org)
    files = sorted(str(p) for p in origen.iterdir())
    files = [f for f in files if f.endswith(".mp3")] + [f for f in files if not f.endswith(".mp3")]
    run_state = _organizar(gui, origen, destino, archivos=files)
    assert len(list((destino / "Documentos").iterdir())) == 30
    assert gui.organizador.estadisticas["errores"] == 1
    assert not any("Error crítico" in str(args) for args in gui.logs)
    eventos = [json.loads(l) for l in Path(run_state["journal_path"]).read_text().splitlines()]
    assert sum(1 for e in eventos if e["status"] == "moved") == 30


# --- B9: diario con intención previa --------------------------------------------
def test_el_diario_registra_la_intencion_antes_de_mover(org, tmp_path):
    origen, destino = tmp_path / "o", tmp_path / "d"
    origen.mkdir()
    (origen / "a.txt").write_text("a")
    run_state = _organizar(_gui(org), origen, destino)
    estados = [json.loads(l)["status"] for l in Path(run_state["journal_path"]).read_text().splitlines()]
    assert estados == ["pending", "moved"]


def test_un_corte_durante_el_movimiento_se_resuelve_con_el_disco(tmp_path):
    movido = tmp_path / "dest" / "a.txt"
    movido.parent.mkdir()
    movido.write_text("a")
    sin_mover = tmp_path / "b.txt"
    sin_mover.write_text("b")
    eventos = [
        {"index": 0, "status": "pending", "origen": str(tmp_path / "a.txt"), "destino": str(movido)},
        {"index": 1, "status": "pending", "origen": str(sin_mover), "destino": str(tmp_path / "dest" / "b.txt")},
    ]
    resueltos = journal.resolve_entries(eventos, move_mode=True)
    assert [(e["index"], e["status"]) for e in resueltos] == [(0, "moved")]
    assert journal.next_index(eventos, move_mode=True) == 1


def test_reanudar_tras_un_corte_cuenta_el_archivo_movido(org, tmp_path):
    manager = org.ProcessRecoveryManager()
    destino = tmp_path / "d" / "a.txt"
    destino.parent.mkdir()
    destino.write_text("a")
    diario = tmp_path / "diario.jsonl"
    diario.write_text(
        json.dumps({"index": 0, "status": "pending", "origen": str(tmp_path / "a.txt"), "destino": str(destino), "hash": "h"}) + "\n"
    )
    snapshot = manager.rebuild_runtime_state({"journal_path": str(diario), "mover_en_vez_de_copiar": True})
    assert snapshot["procesados"] == 1 and snapshot["next_index"] == 1 and snapshot["hashes"] == {"h": str(destino)}


# --- B15: deshacer seguro ---------------------------------------------------------
def test_deshacer_conserva_copias_modificadas(org, tmp_path):
    origen, destino = tmp_path / "o", tmp_path / "d"
    origen.mkdir()
    (origen / "a.txt").write_text("a")
    (origen / "b.txt").write_text("b")
    gui = _gui(org)
    run_state = _organizar(gui, origen, destino, mover=False)
    copia_b = destino / "Documentos" / "b.txt"
    copia_b.write_text("b editado por el usuario")
    os.utime(copia_b, ns=(1, 1))
    eventos = journal.resolve_entries(
        [json.loads(l) for l in Path(run_state["journal_path"]).read_text().splitlines()], move_mode=False
    )
    resultado = journal.undo_entries(
        eventos, destination_root=destino, quarantine_root=tmp_path / "q", move_mode=False,
        unique_name=gui.organizador.generar_nombre_unico,
    )
    assert resultado["copias_eliminadas"] == 1 and resultado["copias_editadas"] == 1
    assert copia_b.exists() and not (destino / "Documentos" / "a.txt").exists()


def test_deshacer_se_puede_reintentar_sin_errores(org, tmp_path):
    origen, destino = tmp_path / "o", tmp_path / "d"
    origen.mkdir()
    (origen / "a.txt").write_text("a")
    gui = _gui(org)
    run_state = _organizar(gui, origen, destino)
    eventos = [json.loads(l) for l in Path(run_state["journal_path"]).read_text().splitlines()]
    kwargs = dict(destination_root=destino, quarantine_root=tmp_path / "q", move_mode=True,
                  unique_name=gui.organizador.generar_nombre_unico)
    assert journal.undo_entries(eventos, **kwargs)["restaurados"] == 1
    segundo = journal.undo_entries(eventos, **kwargs)
    assert segundo["errores"] == 0 and (origen / "a.txt").exists()


def test_deshacer_al_copiar_no_cuenta_duplicados_como_error(tmp_path):
    eventos = [{"index": 0, "status": "duplicate", "origen": str(tmp_path / "a"), "destino": ""}]
    resultado = journal.undo_entries(
        eventos, destination_root=tmp_path, quarantine_root=tmp_path / "q", move_mode=False,
        unique_name=lambda carpeta, nombre: carpeta / nombre,
    )
    assert resultado["errores"] == 0


def test_historial_conserva_las_ultimas_cinco(org, tmp_path):
    gui = _gui(org)
    for i in range(7):
        origen = tmp_path / f"o{i}"
        origen.mkdir()
        (origen / f"f{i}.txt").write_text(str(i))
        _organizar(gui, origen, tmp_path / f"d{i}")
        gui.process_recovery.mark_completed({"procesados": 1})
    historial = gui.process_recovery.list_history()
    assert len(historial) == 5
    assert gui.process_recovery.get_history_entries(historial[0]["run_id"])


# --- B12: hash solo de tamaños repetidos ------------------------------------------
def test_solo_se_calcula_el_hash_de_tamanos_repetidos(org, tmp_path, monkeypatch):
    origen, destino = tmp_path / "o", tmp_path / "d"
    origen.mkdir()
    (origen / "uno.txt").write_text("1")
    (origen / "dos.txt").write_text("22")
    (origen / "tres.txt").write_text("22")
    gui = _gui(org)
    leidos = []
    original = gui.organizador.calcular_hash_archivo
    monkeypatch.setattr(gui.organizador, "calcular_hash_archivo", lambda ruta: leidos.append(Path(ruta).name) or original(ruta))
    _organizar(gui, origen, destino, duplicados=True)
    assert sorted(leidos) == ["dos.txt", "tres.txt"]
    assert gui.organizador.estadisticas["duplicados"] == 1


# --- B13: .csv en una sola categoría ----------------------------------------------
def test_csv_en_una_sola_categoria(org):
    organizador = org.ModernOrganizadorArchivos()
    con_csv = [nombre for nombre, extensiones in organizador.categorias.items() if ".csv" in extensiones]
    assert con_csv == ["Documentos"]


# --- Reglas propias: nunca salen de la carpeta de destino ---------------------------
def test_las_reglas_no_permiten_rutas_peligrosas(org):
    motor = org.ModernOrganizadorArchivos()
    motor.configurar_reglas([
        {"contiene": "a1", "carpeta": "../fuera"},
        {"contiene": "a2", "carpeta": "C:\\Windows"},
        {"contiene": "a3", "carpeta": "CON"},
        {"contiene": "factura", "carpeta": "Contabilidad"},
    ])
    assert motor.reglas_usuario == [("a1", "fuera"), ("a2", "CWindows"), ("factura", "Contabilidad")]
    assert motor.categoria_por_regla("FACTURA-001.pdf") == "Contabilidad"
    assert motor.categoria_por_regla("Fáctura.pdf") == "Contabilidad"  # sin importar tildes
    assert motor.categoria_por_regla("foto.jpg") is None
