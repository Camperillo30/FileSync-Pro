"""Verificación de firmas RSA (PKCS#1 v1.5 con SHA-256) sin dependencias.

Para que nadie pueda fabricar licencias con lo que viaja dentro del
ejecutable, el servidor firma cada respuesta con una CLAVE PRIVADA que nunca
sale de él, y la app solo lleva la CLAVE PÚBLICA, que sirve para comprobar
firmas pero no para crearlas.

Verificar no requiere bibliotecas: es una potencia modular y una comparación.
La clave pública se escribe en formato PEM estándar ("-----BEGIN PUBLIC
KEY-----"), el mismo que generan OpenSSL y `tools/generar_claves_licencia.py`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re

# Prefijo DigestInfo de SHA-256 (RFC 8017, sección 9.2, nota 1).
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
_RSA_OID = bytes.fromhex("2a864886f70d010101")


class InvalidPublicKey(ValueError):
    """La clave pública no tiene un formato RSA válido."""


def _read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    """Lee un elemento DER: devuelve (etiqueta, contenido, siguiente posición)."""
    if offset + 2 > len(data):
        raise InvalidPublicKey("Clave pública truncada.")
    tag = data[offset]
    length = data[offset + 1]
    offset += 2
    if length & 0x80:
        count = length & 0x7F
        if count == 0 or count > 4 or offset + count > len(data):
            raise InvalidPublicKey("Longitud DER no válida.")
        length = int.from_bytes(data[offset : offset + count], "big")
        offset += count
    end = offset + length
    if end > len(data):
        raise InvalidPublicKey("Clave pública truncada.")
    return tag, data[offset:end], end


def _limpiar_pem(pem: str) -> str:
    """Tolera las formas habituales de pegar la clave en un .env o un JSON:
    entre comillas, con "\\n" escritos como texto o con saltos de Windows."""
    texto = str(pem or "").strip()
    if len(texto) >= 2 and texto[0] == texto[-1] and texto[0] in "\"'":
        texto = texto[1:-1].strip()
    return texto.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\r\n", "\n")


def load_public_key_pem(pem: str) -> tuple[int, int]:
    """Convierte una clave pública PEM (SubjectPublicKeyInfo) en `(n, e)`."""
    texto = _limpiar_pem(pem)
    match = re.search(r"-----BEGIN PUBLIC KEY-----(.+?)-----END PUBLIC KEY-----", texto, re.S)
    if match:
        cuerpo = "".join(match.group(1).split())
    elif "-----" not in texto and re.fullmatch(r"[A-Za-z0-9+/=\s]{64,}", texto):
        # Solo el Base64, sin las líneas BEGIN/END.
        cuerpo = "".join(texto.split())
    else:
        raise InvalidPublicKey(
            "Falta el bloque BEGIN/END PUBLIC KEY. En el .env la clave debe ir en UNA sola línea "
            "(copia claves_licencia/publica_para_env.txt)."
        )
    try:
        der = base64.b64decode(cuerpo, validate=True)
    except ValueError as exc:
        raise InvalidPublicKey("La clave pública no es Base64 válido.") from exc
    tag, spki, _ = _read_tlv(der, 0)
    if tag != 0x30:
        raise InvalidPublicKey("Se esperaba una secuencia DER.")
    tag, algorithm, offset = _read_tlv(spki, 0)
    if tag != 0x30 or _RSA_OID not in algorithm:
        raise InvalidPublicKey("La clave no es RSA.")
    tag, bit_string, _ = _read_tlv(spki, offset)
    if tag != 0x03 or not bit_string or bit_string[0] != 0:
        raise InvalidPublicKey("BIT STRING no válido.")
    tag, rsa_key, _ = _read_tlv(bit_string[1:], 0)
    if tag != 0x30:
        raise InvalidPublicKey("RSAPublicKey no válido.")
    tag, modulus, offset = _read_tlv(rsa_key, 0)
    tag2, exponent, _ = _read_tlv(rsa_key, offset)
    if tag != 0x02 or tag2 != 0x02:
        raise InvalidPublicKey("Faltan el módulo o el exponente.")
    n, e = int.from_bytes(modulus, "big"), int.from_bytes(exponent, "big")
    if n.bit_length() < 2048 or e < 3:
        raise InvalidPublicKey("La clave RSA debe tener al menos 2048 bits.")
    return n, e


def verify_pkcs1_sha256(public_key: tuple[int, int], message: bytes, signature_b64: str) -> bool:
    """True si `signature_b64` es una firma RSA PKCS#1 v1.5 SHA-256 válida de
    `message` con la clave `(n, e)`. Acepta Base64 normal o "web safe"."""
    n, e = public_key
    size = (n.bit_length() + 7) // 8
    text = str(signature_b64 or "").strip()
    if not text:
        return False
    try:
        padded = text + "=" * (-len(text) % 4)
        signature = base64.urlsafe_b64decode(padded.replace("+", "-").replace("/", "_"))
    except ValueError:
        return False
    if len(signature) != size:
        return False
    value = int.from_bytes(signature, "big")
    if value >= n:
        return False
    decoded = pow(value, e, n).to_bytes(size, "big")
    digest = hashlib.sha256(message).digest()
    suffix = _SHA256_DIGEST_INFO + digest
    expected = b"\x00\x01" + b"\xff" * (size - len(suffix) - 3) + b"\x00" + suffix
    return hmac.compare_digest(decoded, expected)
