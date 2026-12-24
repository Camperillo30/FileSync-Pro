# Pruebas del cliente de licencias por código (`MakeCodeLicenseClient` en Organizador.py).
# Levantan un servidor HTTP local que imita el escenario "CipherVault - Canje de codigo" de Make
# (mismo contrato: hash del código, hasta 3 equipos por código, respuesta firmada con RSA).
import datetime as dt
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from firma_prueba import CLAVE_PUBLICA, OTRA_CLAVE_PUBLICA, firmar

EMAIL = "cliente@example.com"
CODE = "ABCD1234EFGH5678"
CODE_SHOWN = "abcd-1234-efgh-5678"  # Como lo copia el cliente del correo.
MACHINE_A = "a" * 64
MACHINE_B = "b" * 64
MACHINE_C = "c" * 64
MACHINE_D = "d" * 64
MAX_EQUIPOS = 3


def _hash(code, email):
    return hashlib.sha256(f"{code}|{email}".encode()).hexdigest()


class FakeMake:
    """Imita el escenario de canje de Make con un diccionario como data store."""

    def __init__(self):
        self.store = {}
        self.requests = 0
        self.recuperaciones = []
        self.tamper_signature = False
        self.server = None

    def add_license(self, code, email, plan="fs-basica", created_at="2026-10-02T18:00:00", meses=1):
        self.store[_hash(code, email)] = {
            "plan": plan, "reference": "i8Erwh-TEST", "meses": meses,
            "created_at": created_at, "machine": "", "used_at": "",
        }

    def handle(self, payload):
        self.requests += 1
        if payload.get("action") == "recuperar":
            self.recuperaciones.append(payload)
            return {"ok": True, "recuperar": "recibido"}
        key, machine, nonce = payload.get("code_hash"), payload.get("machine", ""), payload.get("nonce", "")
        record = self.store.get(key)
        if record is None or not machine:
            return {"ok": False, "error": "invalid"}
        equipos = [m for m in record["machine"].split(",") if m]
        if machine not in equipos:
            if len(equipos) >= MAX_EQUIPOS:
                return {"ok": False, "error": "used"}
            record["machine"] = ",".join(equipos + [machine])
        fields = [key, machine, nonce, record["plan"], record["reference"], str(record["meses"]), record["created_at"]]
        sig = firmar("|".join(fields))
        if self.tamper_signature:
            sig = firmar("|".join(fields) + "|alterado")
        return {
            "ok": True, "plan": record["plan"], "reference": record["reference"],
            "meses": str(record["meses"]), "created_at": record["created_at"], "rsa_sig": sig,
        }

    def start(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = json.dumps(outer.handle(json.loads(self.rfile.read(length)))).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.server.server_port}/"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def make():
    fake = FakeMake()
    fake.url = fake.start()
    fake.add_license(CODE, EMAIL)
    yield fake
    fake.stop()


@pytest.fixture()
def licenses():
    pytest.importorskip("tkinter")
    import Organizador

    return Organizador


def _client(licenses, make, state=None):
    provider = (lambda: state) if state is not None else None
    return licenses.MakeCodeLicenseClient(make.url, CLAVE_PUBLICA, state_provider=provider)


def test_activate_binds_code_and_returns_expiration(licenses, make):
    result = _client(licenses, make).activate_license(EMAIL, CODE_SHOWN, MACHINE_A)
    assert result["status"] == "active"
    assert result["plan_code"] == "basica"
    # Desde la 3.3 la app guarda una credencial derivada, nunca el código del correo.
    assert result["license_key"] == "h:" + _hash(CODE, EMAIL)
    assert CODE not in json.dumps(result)
    # created_at (hora de Bogotá, UTC-5) + 30 días.
    assert result["next_payment_date"] == "2026-11-01T18:00:00-05:00"
    assert make.store[_hash(CODE, EMAIL)]["machine"] == MACHINE_A


def test_email_is_case_and_space_insensitive(licenses, make):
    assert _client(licenses, make).activate_license("  Cliente@Example.COM ", CODE, MACHINE_A)["status"] == "active"


def test_code_works_on_three_machines_but_not_a_fourth(licenses, make):
    client = _client(licenses, make)
    assert client.activate_license(EMAIL, CODE, MACHINE_A)["status"] == "active"
    assert client.validate_license(EMAIL, CODE, MACHINE_A, force=True)["status"] == "active"
    assert client.activate_license(EMAIL, CODE, MACHINE_B)["status"] == "active"
    assert client.activate_license(EMAIL, CODE, MACHINE_C)["status"] == "active"
    # Un equipo ya registrado sigue validando aunque el código esté lleno.
    assert client.validate_license(EMAIL, CODE, MACHINE_B, force=True)["status"] == "active"
    fourth = client.activate_license(EMAIL, CODE, MACHINE_D)
    assert fourth["status"] == "inactive"
    assert "3 equipos" in fourth["message"]
    assert licenses.MakeCodeLicenseClient.MAX_EQUIPOS == MAX_EQUIPOS


def test_wrong_email_or_wrong_code_is_invalid(licenses, make):
    client = _client(licenses, make)
    assert client.activate_license("otro@example.com", CODE, MACHINE_A)["status"] == "inactive"
    assert "no es válido" in client.activate_license(EMAIL, "ZZZZ1234EFGH5678", MACHINE_A)["message"]


def test_malformed_code_does_not_hit_make(licenses, make):
    client = _client(licenses, make)
    assert client.activate_license(EMAIL, "123", MACHINE_A)["status"] == "inactive"
    assert make.requests == 0


def test_tampered_signature_is_rejected(licenses, make):
    make.tamper_signature = True
    with pytest.raises(licenses.LicensingError):
        _client(licenses, make).activate_license(EMAIL, CODE, MACHINE_A)


def test_signature_from_another_key_is_rejected(licenses, make):
    client = licenses.MakeCodeLicenseClient(make.url, OTRA_CLAVE_PUBLICA)
    with pytest.raises(licenses.LicensingError):
        client.activate_license(EMAIL, CODE, MACHINE_A)


def test_cipher_vault_code_is_not_valid_for_filesync(licenses, make):
    cv_code = "1111222233334444"
    make.add_license(cv_code, EMAIL, plan="basic")
    result = _client(licenses, make).activate_license(EMAIL, cv_code, MACHINE_A)
    assert result["status"] == "inactive"
    assert "no corresponde a FileSync Pro" in result["message"]


def test_without_public_key_nothing_can_be_activated(licenses, make):
    with pytest.raises(licenses.LicensingError):
        licenses.MakeCodeLicenseClient(make.url, "").activate_license(EMAIL, CODE, MACHINE_A)


def test_not_configured_raises(licenses):
    with pytest.raises(licenses.LicensingError):
        licenses.MakeCodeLicenseClient("", CLAVE_PUBLICA).activate_license(EMAIL, CODE, MACHINE_A)


def test_resolve_subscription_always_asks_for_code(licenses, make):
    assert _client(licenses, make).resolve_subscription(EMAIL, "pro")["status"] == "activation_required"


def _state(days_left, checked_hours_ago=None):
    now = dt.datetime.now(dt.UTC)
    state = {
        "subscription_expires_at": (now + dt.timedelta(days=days_left)).isoformat(),
        "subscription_plan_code": "pro",
        "subscription_id": "code:abc",
    }
    if checked_hours_ago is not None:
        state["subscription_checked_at"] = (
            dt.datetime.now(dt.UTC) - dt.timedelta(hours=checked_hours_ago)
        ).replace(tzinfo=None).isoformat()
    return state


def test_far_from_expiry_does_not_call_make(licenses, make):
    client = _client(licenses, make, _state(days_left=20))
    result = client.validate_license(EMAIL, CODE, MACHINE_A)
    assert result["status"] == "active" and result["plan_code"] == "pro"
    assert make.requests == 0


def test_force_always_calls_make(licenses, make):
    client = _client(licenses, make, _state(days_left=20))
    client.validate_license(EMAIL, CODE, MACHINE_A, force=True)
    assert make.requests == 1


def test_near_expiry_checks_make_but_not_more_than_twice_a_day(licenses, make):
    state = _state(days_left=1)
    client = _client(licenses, make, state)
    assert client.validate_license(EMAIL, CODE, MACHINE_A)["status"] == "active"
    assert make.requests == 1
    # Se anotó la consulta: la siguiente (al volver a la ventana) ya no sale a Make.
    assert client.validate_license(EMAIL, CODE, MACHINE_A)["status"] == "active"
    assert make.requests == 1
    # Pasadas 12 horas vuelve a consultar.
    state["subscription_checked_at"] = (dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(hours=13)).isoformat()
    client.validate_license(EMAIL, CODE, MACHINE_A)
    assert make.requests == 2


def test_expired_license_checks_make_and_picks_up_renewal(licenses, make):
    state = _state(days_left=-3, checked_hours_ago=24)
    client = _client(licenses, make, state)
    first = client.validate_license(EMAIL, CODE, MACHINE_A)
    assert first["status"] == "active"
    assert first["next_payment_date"] == "2026-11-01T18:00:00-05:00"
    # Make recibe un pago nuevo: actualiza created_at del mismo código.
    make.store[_hash(CODE, EMAIL)]["created_at"] = "2026-12-01T09:30:00"
    state["subscription_checked_at"] = (dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(hours=13)).isoformat()
    renewed = client.validate_license(EMAIL, CODE, MACHINE_A)
    assert renewed["next_payment_date"] == "2026-12-31T09:30:00-05:00"


def test_expiration_handles_bad_input(licenses):
    cls = licenses.MakeCodeLicenseClient
    assert cls.expiration_from("", 1) == ""
    assert cls.expiration_from("no es fecha", 1) == ""
    assert cls.expiration_from("2026-10-02T18:00:00", "x") == "2026-11-01T18:00:00-05:00"
    assert cls.expiration_from("2026-10-02T18:00:00", 2) == "2026-12-01T18:00:00-05:00"


# --- Licencia anual, renovaciones y recuperación del código ---


@pytest.mark.parametrize(
    ("meses", "dias"),
    [(1, 30), (2, 60), (11, 330), (12, 365), (13, 395), (24, 730), ("12", 365), ("", 30)],
)
def test_duracion_segun_meses_pagados(licenses, meses, dias):
    vence = licenses.MakeCodeLicenseClient.expiration_from("2026-12-24T10:00:00", meses)
    inicio = dt.datetime.fromisoformat("2026-12-24T10:00:00-05:00")
    assert dt.datetime.fromisoformat(vence) - inicio == dt.timedelta(days=dias)


def test_licencia_anual_se_activa_por_365_dias(licenses, make):
    make.add_license(CODE, EMAIL, plan="fs-pro", created_at="2026-12-24T10:00:00", meses=12)
    result = _client(licenses, make).activate_license(EMAIL, CODE, MACHINE_A)
    assert result["plan_code"] == "pro"
    assert result["next_payment_date"] == "2027-12-24T10:00:00-05:00"
    estado = {
        "email": EMAIL, "license_key": result["license_key"],
        "subscription_plan_code": "pro", "subscription_expires_at": result["next_payment_date"],
    }
    assert _client(licenses, make).verify_proof(result["proof"], estado, MACHINE_A)


def _manager(licenses, tmp_path, monkeypatch):
    from filesync_core import licencias

    monkeypatch.setattr(licencias, "get_app_storage_dir", lambda: tmp_path)
    monkeypatch.setattr(licenses.LicenseManager, "_ruta_respaldo_demo_mac", lambda self: tmp_path / "demo")
    return licenses.LicenseManager()


def test_iniciar_una_renovacion_no_bloquea_la_licencia_vigente(licenses, tmp_path, monkeypatch):
    manager = _manager(licenses, tmp_path, monkeypatch)
    vence = (dt.datetime.now(dt.UTC) + dt.timedelta(days=200)).isoformat()
    manager.activate_local(EMAIL, "h:x", subscription_plan_code="basica", subscription_expires_at=vence)
    manager.remember_pending_subscription(EMAIL, "premium")
    assert manager.state["subscription_plan_code"] == "basica"
    assert manager.state["subscription_expires_at"] == vence


def test_compra_con_licencia_vencida_queda_pendiente(licenses, tmp_path, monkeypatch):
    manager = _manager(licenses, tmp_path, monkeypatch)
    vencio = (dt.datetime.now(dt.UTC) - dt.timedelta(days=1)).isoformat()
    manager.activate_local(EMAIL, "h:x", subscription_plan_code="basica", subscription_expires_at=vencio)
    manager.remember_pending_subscription(EMAIL, "pro")
    assert manager.state["subscription_status"] == "pending"
    assert manager.state["subscription_plan_code"] == "pro"


def test_cupo_mensual_se_reinicia_cada_mes_con_licencia_anual(licenses, tmp_path, monkeypatch):
    manager = _manager(licenses, tmp_path, monkeypatch)
    vence = (dt.datetime.now(dt.UTC) + dt.timedelta(days=365)).isoformat()
    manager.activate_local(EMAIL, "h:x", subscription_plan_code="basica", subscription_expires_at=vence)
    basica = licenses.PLAN_FEATURES["basica"]
    for periodo in ("2027-01", "2027-02", "2028-01"):
        monkeypatch.setattr(manager, "_current_usage_period", lambda p=periodo: p)
        assert manager.get_monthly_usage_info("basica", basica)["remaining"] == 3
        for _ in range(3):
            manager.register_monthly_use("basica", basica)
        assert manager.get_monthly_usage_info("basica", basica)["remaining"] == 0


def test_recuperar_codigo_solo_manda_el_correo_y_su_llave(licenses, make):
    assert _client(licenses, make).request_code_recovery("  Cliente@Example.COM ") is None
    assert make.recuperaciones == [{
        "v": 1, "action": "recuperar", "email": EMAIL,
        "code_hash": "fsmail-" + hashlib.sha256(EMAIL.encode()).hexdigest(),
    }]


def test_recuperar_codigo_falla_si_el_servicio_no_lo_acepta(licenses, make, monkeypatch):
    monkeypatch.setattr(make, "handle", lambda payload: {"ok": False, "error": "invalid"})
    with pytest.raises(licenses.LicensingError):
        _client(licenses, make).request_code_recovery(EMAIL)


def test_precios_anuales(licenses):
    anuales = {plan: precios["anual"] for plan, precios in licenses.PLAN_PRICING_COP.items()}
    assert anuales == {"basica": 189000, "pro": 339000, "premium": 599000}
