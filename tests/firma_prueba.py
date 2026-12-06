"""Llave RSA FIJA solo para las pruebas: firma respuestas como lo hace el Apps Script.

No sirve para nada real (la privada está aquí a la vista). Se firma en Python puro
(PKCS#1 v1.5 con SHA-256) para no depender de `cryptography`, que el build de Mac no
instala.
"""

import base64
import hashlib

_N = int(
    "cb316adae26a0b32828e4417e8fcdc6c5173550336ce863c99f680bb67b4ceb49170b0be257cba7a5aeac43bf3068c94"
    "9cb3e1ba0baa4fecfa40bfeda0f9f559dc24a359d8c3c95d5251d4449c453aa0dd0d1a676bdc256106881b580644c2d4"
    "29b85e5e60125dcb77049d917e31f2a27b629bafe6bc53d9c243f0c9528c8144f4d30101d21fd2790ced99890d9eeb00"
    "9c649b1859f27a2e2438c74945ba19069ddb41cceaa41c3abea36e346fd4921108b20560786e64c898ca7ac3bab9fd8f"
    "d7a1d95d4900e0e5a964256e7a33d0b858ddba86b3f46cc911076eebb3dfbf64d97a64d2ee72f8015ec8ad71894a5df9"
    "e52c144a48bc4313fe992c6676bc057b",
    16,
)
_D = int(
    "2916a6a1797c7124372356a0b12404dcc081be74a66e0fd60c5a3d00e88136f56b9daa97e0d3be8fc477c9d3c79a90ed"
    "f25c2baea7f23a34550ca7e30114daa8dfabe6fe61a781be25c9d74f427c7b55112e37a3273bfeb106959a55ebfa969d"
    "398c8744b54fb178d5e9f084fdcc52e0c96b90c8fab3258f98c98d54e0a4f9f49fc05615f9ab64e9e4e147180fa030cb"
    "1e89663437e710be78135498796a6bb9c10a78825d6ff64bcc5de14f765bb1c0062815ed86dd51b5fad305a15aae5fd2"
    "73f9a10dd9adc17b6c82e22dfe1f0caabc0bdf8bb89871cad374b5e547bdb9f7eee07ce561f8cf62eee5c6afa217669b"
    "107d3aefea83d7480b3d12f10292fc45",
    16,
)
_PREFIJO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")

CLAVE_PUBLICA = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAyzFq2uJqCzKCjkQX6Pzc
bFFzVQM2zoY8mfaAu2e0zrSRcLC+JXy6elrqxDvzBoyUnLPhuguqT+z6QL/toPn1
Wdwko1nYw8ldUlHURJxFOqDdDRpna9wlYQaIG1gGRMLUKbheXmASXct3BJ2RfjHy
ontim6/mvFPZwkPwyVKMgUT00wEB0h/SeQztmYkNnusAnGSbGFnyei4kOMdJRboZ
Bp3bQczqpBw6vqNuNG/UkhEIsgVgeG5kyJjKesO6uf2P16HZXUkA4OWpZCVuejPQ
uFjduoaz9GzJEQdu67Pfv2TZemTS7nL4AV7IrXGJSl355SwUSki8QxP+mSxmdrwF
ewIDAQAB
-----END PUBLIC KEY-----
"""

# Otra clave pública válida, de un par distinto: sirve para probar que la firma no coincide.
OTRA_CLAVE_PUBLICA = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAjZdkekZoauIAE6caHaH9
+aydonWVjn65YQgS1TEVrbk4JNMp1MQl/NgRl9CZxEaDI0eoPqPJQv/3h1h6U35X
27iQb5Vb4LbVAGlIDFTeYp2Fe3IBewca2Wxz9CCa5/GrRgZPlm8rn2uI2PivhzaT
ywO9+d3FCxbBKAbWPWOg2RRyzm2jnR48EHnGoUUAspqcqmgtgSSqj4RZS8/ZRnrA
eH8/sP1x35Mm49Yd5eBpvvNKbAZviQcyZjxOQsb+DU5EvUYRAsXfZxxdV81K7wIF
I/Zzk30dSbC5PznH5EwUkVI9aOVAK+Y81+X9u5q81zSwpyom6OsBcFvZ5dqNviZv
4wIDAQAB
-----END PUBLIC KEY-----
"""


def firmar(mensaje: str) -> str:
    """Firma RSA PKCS#1 v1.5 SHA-256 de `mensaje`, en Base64 (como `rsa_sig` de Make)."""
    k = (_N.bit_length() + 7) // 8
    t = _PREFIJO_SHA256 + hashlib.sha256(mensaje.encode("utf-8")).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    firma = pow(int.from_bytes(em, "big"), _D, _N)
    return base64.b64encode(firma.to_bytes(k, "big")).decode("ascii")
