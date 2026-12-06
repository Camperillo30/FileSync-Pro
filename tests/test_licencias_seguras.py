"""Pruebas del refuerzo de licencias (auditoría B4, B5 y B7).

- B4: con una clave pública configurada, solo vale una firma RSA del servidor;
  el secreto compartido que viaja en el ejecutable ya no permite fabricar
  respuestas.
- B5: la licencia guardada solo desbloquea la app si la respalda una
  respuesta firmada para este equipo; editar `license.json` o copiarlo a otro
  equipo la bloquea hasta consultar al servidor. Se detecta el reloj atrasado.
- B7: la revisión automática corre en segundo plano, solo al enfocar la
  ventana principal y como mucho una vez cada 12 horas.
"""

import base64
import datetime as dt
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from filesync_core.rsa_verify import InvalidPublicKey, load_public_key_pem, verify_pkcs1_sha256

crypto = pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402

SECRET = "secreto-de-prueba"
EMAIL = "cliente@example.com"
CODE = "ABCD1234EFGH5678"


@pytest.fixture(scope="module")
def llaves():
    privada = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = privada.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    return privada, pem


def _firmar(privada, mensaje):
    firma = privada.sign(mensaje.encode(), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(firma).decode()


# --- Verificador RSA ------------------------------------------------------------
def test_rsa_acepta_firma_valida_y_rechaza_alteraciones(llaves):
    privada, pem = llaves
    clave = load_public_key_pem(pem)
    firma = _firmar(privada, "hola|mundo")
    assert verify_pkcs1_sha256(clave, b"hola|mundo", firma)
    assert not verify_pkcs1_sha256(clave, b"hola|mundo!", firma)
    assert not verify_pkcs1_sha256(clave, b"hola|mundo", firma[:-4] + "AAAA")
    assert not verify_pkcs1_sha256(clave, b"hola|mundo", "")


def test_rsa_rechaza_claves_debiles_o_mal_formadas():
    debil = rsa.generate_private_key(public_exponent=65537, key_size=1024).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    with pytest.raises(InvalidPublicKey):
        load_public_key_pem(debil)
    with pytest.raises(InvalidPublicKey):
        load_public_key_pem("no es una clave")


def test_rsa_acepta_la_clave_pegada_de_varias_formas(llaves):
    privada, pem = llaves
    esperada = load_public_key_pem(pem)
    una_linea = pem.strip().replace("\n", "\\n")  # como en publica_para_env.txt
    cuerpo = "".join(line for line in pem.splitlines() if "-----" not in line)
    for variante in (
        una_linea,
        f'"{una_linea}"',
        f"'{una_linea}'",
        pem.replace("\n", "\r\n"),
        cuerpo,
        "  " + pem + "  ",
    ):
        assert load_public_key_pem(variante) == esperada, variante[:40]


def test_rsa_rechaza_solo_la_primera_linea_del_pem():
    # Error típico: pegar el PEM de varias líneas en el .env, que solo lee la primera.
    with pytest.raises(InvalidPublicKey, match="UNA sola línea"):
        load_public_key_pem("-----BEGIN PUBLIC KEY-----")


# --- Servidor falso de Make ---------------------------------------------------------
class ServidorFalso:
    """Imita el webhook de canje; puede firmar con el secreto, con RSA o con ambos."""

    def __init__(self, privada=None, con_rsa=True, con_secreto=True):
        self.privada, self.con_rsa, self.con_secreto = privada, con_rsa, con_secreto
        self.peticiones = 0
        creado = (dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))) - dt.timedelta(days=1))
        self.creado = creado.strftime("%Y-%m-%dT%H:%M:%S")

    def responder(self, payload):
        self.peticiones += 1
        if payload["code_hash"] != hashlib.sha256(f"{CODE}|{EMAIL}".encode()).hexdigest():
            return {"ok": False, "error": "invalid"}
        campos = [payload["code_hash"], payload["machine"], payload["nonce"], "fs-premium", "REF-1", "1", self.creado]
        respuesta = {"ok": True, "plan": "fs-premium", "reference": "REF-1", "meses": "1", "created_at": self.creado}
        if self.con_secreto:
            respuesta["sig"] = hashlib.sha256(("|".join(campos) + "|" + SECRET).encode()).hexdigest()
        if self.con_rsa:
            respuesta["rsa_sig"] = _firmar(self.privada, "|".join(campos))
        return respuesta

    def __enter__(self):
        externo = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                datos = json.dumps(externo.responder(cuerpo)).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                self.wfile.write(datos)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def O(tmp_path, monkeypatch):  # noqa: N802 - el módulo de la app
    pytest.importorskip("tkinter")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    import Organizador

    monkeypatch.setattr(Organizador.LicenseManager, "is_developer_access_enabled", lambda self: False)
    return Organizador


def _activar(O, cliente):
    manager = O.LicenseManager()
    manager.proof_verifier = cliente.verify_proof
    respuesta = cliente.activate_license(EMAIL, CODE, manager.get_device_id())
    assert respuesta["status"] == "active"
    manager.activate_local(
        EMAIL, respuesta["license_key"], subscription_plan_code=respuesta["plan_code"],
        subscription_expires_at=respuesta["next_payment_date"], proof=respuesta["proof"],
    )
    return manager


# --- B4: firma RSA obligatoria cuando hay clave pública -------------------------------
def test_con_clave_publica_la_firma_rsa_activa_la_licencia(O, llaves):
    privada, pem = llaves
    with ServidorFalso(privada) as make:
        manager = _activar(O, O.MakeCodeLicenseClient(make.url, SECRET, public_key_pem=pem))
        assert manager.is_feature_unlocked()


def test_con_clave_publica_no_hace_falta_el_secreto(O, llaves):
    # Los builds con firma RSA ya no llevan el secreto compartido de Make.
    privada, pem = llaves
    with ServidorFalso(privada) as make:
        manager = _activar(O, O.MakeCodeLicenseClient(make.url, "", public_key_pem=pem))
        assert manager.is_feature_unlocked()


def test_con_clave_publica_no_basta_el_secreto(O, llaves):
    privada, pem = llaves
    with ServidorFalso(privada, con_rsa=False) as make:
        cliente = O.MakeCodeLicenseClient(make.url, SECRET, public_key_pem=pem)
        with pytest.raises(O.LicensingError):
            cliente.activate_license(EMAIL, CODE, "a" * 64)


def test_sin_clave_publica_sigue_funcionando_el_esquema_actual(O):
    with ServidorFalso(con_rsa=False) as make:
        assert _activar(O, O.MakeCodeLicenseClient(make.url, SECRET)).is_feature_unlocked()


# --- B5: licencia local con respaldo firmado ------------------------------------------
def test_editar_el_plan_bloquea_la_licencia(O, llaves):
    privada, pem = llaves
    with ServidorFalso(privada) as make:
        cliente = O.MakeCodeLicenseClient(make.url, SECRET, public_key_pem=pem)
        manager = _activar(O, cliente)
    manager.state["subscription_expires_at"] = "2099-01-01T00:00:00-05:00"
    assert not manager.is_feature_unlocked()
    assert manager.needs_online_check()


def test_licencia_editada_a_mano_sin_prueba_no_desbloquea(O):
    manager = O.LicenseManager()
    manager.proof_verifier = O.MakeCodeLicenseClient("http://127.0.0.1:9/", SECRET).verify_proof
    manager.state.update({
        "status": "active", "email": EMAIL, "license_key": CODE, "subscription_plan_code": "premium",
        "subscription_expires_at": "2099-01-01T00:00:00+00:00",
    })
    assert not manager.is_feature_unlocked()


def test_licencia_copiada_a_otro_equipo_no_desbloquea(O, llaves, monkeypatch):
    privada, pem = llaves
    with ServidorFalso(privada) as make:
        manager = _activar(O, O.MakeCodeLicenseClient(make.url, SECRET, public_key_pem=pem))
    monkeypatch.setattr(O.LicenseManager, "get_device_id", staticmethod(lambda: "otro-equipo"))
    manager._proof_cache = None
    assert not manager.is_feature_unlocked()


def test_reloj_atrasado_bloquea_hasta_consultar(O, llaves):
    privada, pem = llaves
    with ServidorFalso(privada) as make:
        manager = _activar(O, O.MakeCodeLicenseClient(make.url, SECRET, public_key_pem=pem))
    futuro = dt.datetime.now(dt.UTC) + dt.timedelta(days=3)
    manager.state["license_seen_at"] = futuro.isoformat()
    assert not manager.is_feature_unlocked()
    assert manager.needs_online_check()


def test_el_codigo_original_no_se_guarda_y_la_credencial_sirve(O, llaves):
    privada, pem = llaves
    with ServidorFalso(privada) as make:
        cliente = O.MakeCodeLicenseClient(make.url, SECRET, public_key_pem=pem)
        manager = _activar(O, cliente)
        guardado = manager.license_file.read_bytes()
        assert CODE.encode() not in guardado
        credencial = manager.state["license_key"]
        assert credencial.startswith("h:")
        respuesta = cliente.validate_license(EMAIL, credencial, manager.get_device_id(), force=True)
        assert respuesta["status"] == "active" and make.peticiones == 2


# --- B7: revisión automática ---------------------------------------------------------
class _ClienteContador:
    def __init__(self):
        self.llamadas = []

    def validate_license(self, email, key, device, force=False):
        self.llamadas.append(force)
        return {"status": "active", "license_key": key, "plan_code": "premium", "next_payment_date": ""}


def _ventana(O):
    gui = O.ModernOrganizadorGUI.__new__(O.ModernOrganizadorGUI)
    gui.license_manager = O.LicenseManager()
    gui.license_manager.state.update({"email": EMAIL, "license_key": "h:" + "0" * 64})
    gui.api_client = _ClienteContador()
    gui.actualizar_estado_licencia = lambda: None
    hilos = []
    gui._en_segundo_plano = lambda trabajo, ok, error=None: hilos.append((trabajo, ok))
    return gui, hilos


def test_la_revision_automatica_no_se_repite_antes_de_12_horas(O):
    gui, hilos = _ventana(O)
    gui._sincronizar_licencia_silenciosa(forzar_intento=True)
    trabajo, ok = hilos.pop()
    ok(trabajo())
    gui._sincronizar_licencia_silenciosa()
    gui._sincronizar_licencia_silenciosa()
    assert len(gui.api_client.llamadas) == 1 and not hilos


def test_la_revision_corre_fuera_del_hilo_de_la_ventana(O):
    gui, hilos = _ventana(O)
    gui._sincronizar_licencia_silenciosa(forzar_intento=True)
    assert gui.api_client.llamadas == []  # solo se programó; no bloqueó
    assert len(hilos) == 1


def test_el_foco_de_un_campo_no_dispara_la_revision(O):
    gui, hilos = _ventana(O)

    class Evento:
        widget = object()

    gui._al_enfocar_ventana(Evento())
    assert not hilos


def test_una_clave_publica_mal_pegada_no_impide_abrir_la_app(O, caplog):
    cliente = O.MakeCodeLicenseClient("https://example.com/hook", SECRET, public_key_pem="-----BEGIN PUBLIC KEY-----")
    assert cliente.public_key is None
    assert "UNA sola línea" in cliente.public_key_error


def test_solo_se_aceptan_urls_https(O):
    assert O.MakeCodeLicenseClient("https://hook.us2.make.com/x", SECRET).redeem_url
    assert O.MakeCodeLicenseClient("http://127.0.0.1:8000/", SECRET).redeem_url
    assert O.MakeCodeLicenseClient("http://hook.us2.make.com/x", SECRET).redeem_url == ""
    assert O.MakeCodeLicenseClient("file:///etc/passwd", SECRET).redeem_url == ""
