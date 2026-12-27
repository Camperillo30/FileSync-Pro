"""Actualización desde la app: solo se ejecuta un instalador auténtico y completo."""
import hashlib
import io
import json
import os

import pytest

from filesync_core import actualizador as act

REPO, ARCHIVO = "Dueno/App", "App-Setup.exe"
CONTENIDO = b"MZ" + b"x" * 700_000
SHA = hashlib.sha256(CONTENIDO).hexdigest()


def _release(**cambios):
    asset = {"name": ARCHIVO, "size": len(CONTENIDO), "digest": f"sha256:{SHA}",
             "browser_download_url": f"https://github.com/{REPO}/releases/download/v9.0.0/{ARCHIVO}"}
    asset.update(cambios)
    return {"tag_name": "v9.0.0", "draft": False, "prerelease": False, "assets": [asset]}


@pytest.fixture()
def red(monkeypatch, tmp_path):
    """Responde como GitHub sin usar internet."""
    monkeypatch.setattr(act.tempfile, "tempdir", str(tmp_path))
    estado = {"release": _release(), "archivo": CONTENIDO}

    def abrir(req, timeout):
        api = req.full_url.startswith("https://api.github.com/")
        return io.BytesIO(json.dumps(estado["release"]).encode() if api else estado["archivo"])

    monkeypatch.setattr(act.urllib.request, "urlopen", abrir)
    return estado


def test_descarga_correcta(red):
    avances = []
    inst = act.buscar_instalador(REPO, ARCHIVO, "3.4.1")
    ruta = act.descargar(inst, ARCHIVO, avances.append)
    assert inst.version == "9.0.0" and ruta.read_bytes() == CONTENIDO and avances[-1] == 100


@pytest.mark.parametrize("cambios", [
    {"digest": None}, {"digest": "md5:abc"}, {"size": 0},
    {"browser_download_url": "https://otro.example/App-Setup.exe"},
    {"browser_download_url": f"http://github.com/{REPO}/releases/download/v9.0.0/{ARCHIVO}"},
    {"browser_download_url": f"https://github.com/Otro/App/releases/download/v9.0.0/{ARCHIVO}"},
    {"name": "otro.exe"},
])
def test_rechaza_datos_que_no_se_pueden_comprobar(red, cambios):
    red["release"] = _release(**cambios)
    with pytest.raises(act.ErrorActualizacion):
        act.buscar_instalador(REPO, ARCHIVO, "3.4.1")


@pytest.mark.parametrize("archivo", [CONTENIDO[:-1], CONTENIDO + b"x", b"y" * len(CONTENIDO), b""])
def test_descarga_alterada_se_borra(red, archivo, tmp_path):
    red["archivo"] = archivo
    with pytest.raises(act.ErrorActualizacion):
        act.descargar(act.buscar_instalador(REPO, ARCHIVO, "3.4.1"), ARCHIVO)
    assert not list(tmp_path.glob(act.PREFIJO_TEMPORAL + "*"))


@pytest.mark.parametrize("etiqueta", ["v3.4.1", "v3.4.0", "v9.0.0-beta"])
def test_nunca_baja_de_version_ni_instala_pruebas(red, etiqueta):
    red["release"]["tag_name"] = etiqueta
    with pytest.raises(act.ErrorActualizacion):
        act.buscar_instalador(REPO, ARCHIVO, "3.4.1")


def test_lanzar_vuelve_a_comprobar_y_pasa_los_procesos(tmp_path, monkeypatch):
    ruta = tmp_path / ARCHIVO
    ruta.write_bytes(CONTENIDO)
    llamadas = []
    monkeypatch.setattr(act.subprocess, "Popen", lambda args, **k: llamadas.append((args, k)))
    monkeypatch.setattr(act.sys, "platform", "linux")
    act.lanzar_instalador(ruta, SHA)
    args, opciones = llamadas[0]
    assert args[0] == str(ruta) and "/REABRIR=1" in args and f"/ESPERAR={os.getpid()},{os.getppid()}" in args
    assert opciones["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    ruta.write_bytes(CONTENIDO + b"alterado")
    with pytest.raises(act.ErrorActualizacion):
        act.lanzar_instalador(ruta, SHA)
    assert len(llamadas) == 1


def test_entorno_sin_rastros_de_la_version_vieja():
    mei = os.path.join("tmp", "_MEI123")
    limpio = act.entorno_limpio({
        "_PYI_ARCHIVE_FILE": "x", "_MEIPASS2": mei, "TCL_LIBRARY": os.path.join(mei, "tcl"),
        "PATH": os.pathsep.join([mei, "bin"]), "APPDATA": "datos"}, mei)
    assert limpio == {"PATH": "bin", "APPDATA": "datos", "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def test_desde_el_codigo_no_se_ofrece():
    assert act.puede_actualizarse() is False


def test_limpia_solo_descargas_viejas(tmp_path, monkeypatch):
    monkeypatch.setattr(act.tempfile, "tempdir", str(tmp_path))
    vieja, nueva, ajena = (tmp_path / n for n in (act.PREFIJO_TEMPORAL + "a", act.PREFIJO_TEMPORAL + "b", "ajena"))
    for c in (vieja, nueva, ajena):
        c.mkdir()
    os.utime(vieja, (1, 1))
    os.utime(ajena, (1, 1))
    act.limpiar_restos()
    assert not vieja.exists() and nueva.exists() and ajena.exists()
