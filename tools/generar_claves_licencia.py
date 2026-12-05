"""Genera el par de claves RSA para firmar licencias (herramienta de desarrollo).

Uso (en tu PC, una sola vez):
    pip install cryptography          # solo para esta herramienta; la app no la necesita
    python tools/generar_claves_licencia.py

Crea la carpeta `claves_licencia/` (ignorada por Git) con:
- `privada_pkcs8.pem`: va SOLO a las propiedades del Apps Script (PRIVATE_KEY).
  Guárdala también en un lugar seguro fuera del proyecto. Nunca la subas a GitHub.
- `publica.pem`: va a la app (FILESYNC_PRO_LICENSE_PUBLIC_KEY en el .env).
- `publica_para_env.txt`: la clave pública en una sola línea, lista para pegar.
- `token_compartido.txt`: cadena aleatoria para SHARED_TOKEN (Apps Script y Make).

La firma de prueba final comprueba que la app aceptará firmas de esta clave.
"""

from __future__ import annotations

import base64
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from filesync_core.rsa_verify import load_public_key_pem, verify_pkcs1_sha256  # noqa: E402


def main(destino: Path = ROOT / "claves_licencia") -> int:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
    except ImportError:
        print("Instala primero la herramienta: pip install cryptography")
        return 1
    if destino.exists() and any(destino.iterdir()):
        print(f"{destino} ya tiene claves. Bórralas tú mismo si de verdad quieres generar otras.")
        return 1
    destino.mkdir(parents=True, exist_ok=True)
    privada = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem_privada = privada.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    pem_publica = privada.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    (destino / "privada_pkcs8.pem").write_text(pem_privada, encoding="utf-8")
    (destino / "publica.pem").write_text(pem_publica, encoding="utf-8")
    (destino / "publica_para_env.txt").write_text(pem_publica.strip().replace("\n", "\\n"), encoding="utf-8")
    (destino / "token_compartido.txt").write_text(secrets.token_urlsafe(48), encoding="utf-8")

    mensaje = b"prueba|filesync"
    firma = base64.b64encode(privada.sign(mensaje, padding.PKCS1v15(), hashes.SHA256())).decode()
    if not verify_pkcs1_sha256(load_public_key_pem(pem_publica), mensaje, firma):
        print("ERROR: la app no pudo verificar la firma de prueba.")
        return 1
    print(f"Claves creadas en {destino}. La firma de prueba se verificó correctamente.")
    print("Siguiente paso: docs/LICENCIAS_RSA.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
