"""Prueba de punta a punta del flujo de licencias por código (Wompi -> Make -> correo -> canje).

Qué hace, en orden:
1. Simula un pago APROBADO de Wompi (firmado con tu secreto de eventos) hacia el webhook de pagos de Make.
   Make crea la licencia y te manda un correo con el código.
2. Te pide ese código y lo canjea en un "equipo A" (debe salir bien y la firma debe verificar).
3. Lo canjea en los "equipos B y C" (deben salir bien) y en un "equipo D" (debe rechazarse: máximo 3 equipos).
4. Simula un SEGUNDO pago del mismo correo (renovación) y vuelve a consultar: la fecha debe avanzar y NO
   debe llegar un código nuevo.
5. Imprime las llaves de prueba que quedan en el data store de Make para que las borres.

Uso (PowerShell, desde la carpeta del proyecto):

    $env:WOMPI_EVENTS_SECRET = "prod_events_..."            # Secreto de eventos de Wompi
    $env:FILESYNC_PRO_LICENSE_PUBLIC_KEY = "MIIB..."         # La misma clave pública del .env (o deja claves_licencia/publica.pem)
    $env:FILESYNC_PRO_PAYMENT_HOOK_URL = "https://hook.us2.make.com/..."    # Webhook de pagos (Wompi)
    $env:FILESYNC_PRO_LICENSE_REDEEM_URL = "https://hook.us2.make.com/..."  # Webhook "Canje de codigo"
    python tools\\probar_licencias_make.py --email tu_correo@gmail.com --plan pro

Usa un correo tuyo: Make le enviará el correo del código (y el de renovación).
"""

import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from urllib import error, request

# Las URL de los webhooks de Make NO se escriben aquí: el de pagos permite simular un pago,
# así que debe quedarse fuera del repositorio. Defínelas en el .env o en la terminal.
PAYMENT_HOOK = os.getenv("FILESYNC_PRO_PAYMENT_HOOK_URL", "")
REDEEM_HOOK = os.getenv("FILESYNC_PRO_LICENSE_REDEEM_URL", "")
# Identificadores de los enlaces de pago de Wompi (los mismos que usa el escenario de Make para elegir plan).
PLAN_LINK_IDS = {"basica": "i8Erwh", "pro": "SYVQ0M", "premium": "HQB1kI"}


def post_json(url, payload, timeout=40):
    """Hace un POST con JSON y devuelve `(código HTTP, cuerpo de la respuesta)`."""
    req = request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "FileSync-Pro-test/1"},
    )
    try:
        with request.urlopen(req, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            return response.status, body
    except error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def send_payment(email, plan, events_secret):
    """Simula el webhook de Wompi de una transacción aprobada, firmado como lo exige Make."""
    tx_id = f"TEST-FS-{uuid.uuid4().hex[:10]}"
    reference = f"{PLAN_LINK_IDS[plan]}-TEST-{uuid.uuid4().hex[:6]}"
    status, amount, timestamp = "APPROVED", 1890000, int(time.time())
    checksum = hashlib.sha256(f"{tx_id}{status}{amount}{timestamp}{events_secret}".encode()).hexdigest()
    payload = {
        "event": "transaction.updated",
        "data": {"transaction": {
            "id": tx_id, "status": status, "amount_in_cents": amount, "reference": reference,
            "customer_email": email, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
        }},
        "timestamp": timestamp,
        "signature": {"properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"],
                      "checksum": checksum},
    }
    code, body = post_json(PAYMENT_HOOK, payload)
    print(f"  -> webhook de pagos respondió {code} {body.strip()[:60]!r} (referencia {reference})")
    return reference


def code_hash(email, code):
    """Misma fórmula que Make y la app: sha256(código sin guiones en mayúsculas|correo)."""
    clean = "".join(ch for ch in code if ch.isalnum()).upper()
    return hashlib.sha256(f"{clean}|{email.strip().lower()}".encode()).hexdigest()


def cargar_clave_publica():
    """Clave pública RSA: la de FILESYNC_PRO_LICENSE_PUBLIC_KEY o la de claves_licencia/publica.pem."""
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from filesync_core.rsa_verify import load_public_key_pem

    valor = os.getenv("FILESYNC_PRO_LICENSE_PUBLIC_KEY", "").replace("\\n", "\n").strip()
    archivo = Path(__file__).resolve().parents[1] / "claves_licencia" / "publica.pem"
    if not valor and archivo.exists():
        valor = archivo.read_text(encoding="utf-8")
    return load_public_key_pem(valor) if valor else None


def redeem(email, code, machine, public_key):
    """Canjea el código en el webhook de Make como lo haría el equipo `machine` y verifica la firma RSA."""
    from filesync_core.rsa_verify import verify_pkcs1_sha256

    chash = code_hash(email, code)
    nonce = uuid.uuid4().hex
    _, body = post_json(REDEEM_HOOK, {"v": 1, "code_hash": chash, "machine": machine, "nonce": nonce})
    data = json.loads(body)
    if not data.get("ok"):
        return {"ok": False, "error": data.get("error")}, chash
    mensaje = "|".join([chash, machine, nonce, str(data["plan"]), str(data["reference"]),
                        str(data["meses"]), str(data["created_at"])])
    data["firma_ok"] = verify_pkcs1_sha256(public_key, mensaje.encode(), str(data.get("rsa_sig", "")))
    return data, chash


def main():
    """Corre los pasos 1-5 descritos arriba, pidiendo el código por teclado."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", required=True, help="Correo tuyo donde Make enviará el código")
    parser.add_argument("--plan", choices=sorted(PLAN_LINK_IDS), default="basica")
    args = parser.parse_args()

    events_secret = os.getenv("WOMPI_EVENTS_SECRET", "").strip()
    public_key = cargar_clave_publica()
    if not events_secret or public_key is None:
        sys.exit("Faltan WOMPI_EVENTS_SECRET y/o la clave pública (FILESYNC_PRO_LICENSE_PUBLIC_KEY o claves_licencia/publica.pem).")
    if not PAYMENT_HOOK or not REDEEM_HOOK:
        sys.exit("Faltan FILESYNC_PRO_PAYMENT_HOOK_URL y/o FILESYNC_PRO_LICENSE_REDEEM_URL en el entorno (ver el inicio del archivo).")

    email = args.email.strip().lower()
    machine_a, machine_b, machine_c, machine_d = (letra * 8 + uuid.uuid4().hex for letra in "ABCD")

    print("1) Pago simulado (cliente nuevo)")
    ref1 = send_payment(email, args.plan, events_secret)
    print("   Espera ~1 minuto y revisa tu correo (también spam): debe llegar 'Tu codigo de activacion de FileSync Pro'.")
    code = input("   Pega el código recibido: ").strip()

    print("2) Canje en el equipo A")
    data, chash = redeem(email, code, machine_a, public_key)
    print("  ", {k: v for k, v in data.items() if k not in ("sig", "rsa_sig", "token", "tsig")})
    assert data.get("ok") and data.get("firma_ok") and str(data["plan"]).startswith("fs-"), "El canje debía salir bien"
    first_created = data["created_at"]

    print("3) Mismo código en los equipos B y C (deben salir bien) y en el D (debe rechazarse)")
    for nombre, maquina in (("B", machine_b), ("C", machine_c)):
        data_x, _ = redeem(email, code, maquina, public_key)
        print(f"   {nombre}:", {k: v for k, v in data_x.items() if k not in ("sig", "rsa_sig", "token", "tsig")})
        assert data_x.get("ok") and data_x.get("firma_ok"), f"El equipo {nombre} debía ser aceptado"
    data_d, _ = redeem(email, code, machine_d, public_key)
    print("   D:", data_d)
    assert not data_d.get("ok") and data_d.get("error") == "used", "El equipo D debía ser rechazado"

    print("4) Segundo pago del mismo correo (renovación)")
    time.sleep(2)
    ref2 = send_payment(email, args.plan, events_secret)
    print("   Esperando 20 s a que Make procese...")
    time.sleep(20)
    data2, _ = redeem(email, code, machine_a, public_key)
    print("  ", {k: v for k, v in data2.items() if k not in ("sig", "rsa_sig", "token", "tsig")})
    assert data2.get("ok") and data2.get("firma_ok")
    assert data2["created_at"] != first_created, "created_at debía avanzar tras el segundo pago"
    print("   Debe haber llegado el correo 'Renovamos tu licencia de FileSync Pro' (y NINGÚN código nuevo).")

    email_key = hashlib.sha256(email.encode()).hexdigest()
    print("\nTODO OK. Llaves de prueba que quedaron en el data store 'CipherVault_codigos' (bórralas):")
    for key in (chash, f"fsmail-{email_key}", f"pay-{ref1}", f"pay-{ref2}"):
        print("  ", key)


if __name__ == "__main__":
    main()
