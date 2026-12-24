"""Diagnóstico del servicio de licencias (herramienta de desarrollo).

Pide a Make el estado de la demo de ESTE equipo, igual que el botón
«Probar demo gratis», y muestra la respuesta tal como llega, sin ocultar
errores. Sirve para saber si falla la conexión, el JSON, la firma de siempre
(`sig`) o la firma RSA (`rsa_sig`).

Uso, en la carpeta del proyecto:
    .\\.venv313\\Scripts\\python.exe tools\\diagnostico_licencia.py
    .\\.venv313\\Scripts\\python.exe tools\\diagnostico_licencia.py --apps-script <URL /exec>

    .\\.venv313\\Scripts\\python.exe tools\\diagnostico_licencia.py --secreto-github

Con --apps-script prueba directamente el servidor de firmas de Google con el
token de claves_licencia/token_compartido.txt (no lo imprime).
Con --secreto-github corrige la clave pública dentro de
desktop_runtime_config.json y lo abre en el Bloc de notas para copiarlo
completo al secret FILESYNC_PRO_RUNTIME_CONFIG de GitHub.

No cambia nada en este equipo. En Make cuesta las operaciones de una consulta
normal. Si este equipo nunca pidió la demo, la registra (como el botón).
No imprime la URL del webhook ni el secreto.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from urllib import error, request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import Organizador as O  # noqa: E402
from filesync_core.rsa_verify import load_public_key_pem, verify_pkcs1_sha256  # noqa: E402


def revisar_clave_publica() -> None:
    """Explica por qué la clave del .env no es válida (la clave pública no es secreta)."""
    import re

    valor = O.LICENSE_PUBLIC_KEY
    if not valor:
        return
    cuerpo = re.sub(r"-----(BEGIN|END) PUBLIC KEY-----", "", valor.strip().strip("\"'"))
    raros = sorted({c for c in cuerpo if not (c.isalnum() or c in "+/=" or c.isspace())})
    print(f"  Largo del valor en el .env: {len(valor)} caracteres (con \\n, la correcta tiene unos 458).")
    if raros:
        print(f"  Caracteres que no deberían estar: {raros!r}")
    archivo = ROOT / "claves_licencia" / "publica.pem"
    if archivo.exists():
        correcta = load_public_key_pem(archivo.read_text(encoding="utf-8"))
        try:
            igual = load_public_key_pem(valor) == correcta
        except Exception:  # noqa: BLE001 - solo es un diagnóstico
            igual = False
        print(f"  ¿Coincide con claves_licencia/publica.pem?: {'sí' if igual else 'NO'}")
        if not igual:
            texto = archivo.read_text(encoding="utf-8")
            cuerpo_ok = "".join(linea.strip() for linea in texto.splitlines() if "-----" not in linea)
            if valor.count("\\") == 0 and valor.count("n") > cuerpo_ok.count("n"):
                print("  Parece que se perdieron las barras de los \\n al copiar la clave.")
            print("\n  Reemplaza en tu .env la línea de la clave por esta (una sola línea, sin \\n):")
            print(f"  FILESYNC_PRO_LICENSE_PUBLIC_KEY={cuerpo_ok}\n")


def probar_apps_script(url: str) -> int:
    """Llama al servidor de firmas como lo hace Make y comprueba la firma."""
    import re

    token_file = ROOT / "claves_licencia" / "token_compartido.txt"
    if not token_file.exists():
        print("No encuentro claves_licencia/token_compartido.txt")
        return 1
    token = token_file.read_text(encoding="utf-8").strip()
    mensaje = "diagnostico|filesync"
    body = json.dumps({"token": token, "message": mensaje}).encode()
    req = request.Request(url.strip(), data=body, method="POST", headers={"Content-Type": "application/json"})
    print("Llamando al Apps Script...")
    try:
        with request.urlopen(req, timeout=30) as resp:  # nosec B310 - URL que da el desarrollador
            final_url = resp.geturl()
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except error.HTTPError as exc:
        texto = exc.read().decode("utf-8", errors="replace")
        titulo = re.search(r"<title>(.*?)</title>", texto, re.S | re.I)
        print(f"ERROR HTTP {exc.code}. Título de la página: {titulo.group(1).strip() if titulo else '(sin título)'}")
        return 1
    except (error.URLError, OSError) as exc:
        print(f"ERROR DE CONEXIÓN: {exc!r}")
        return 1
    dominio = re.sub(r"^https?://([^/]+).*$", r"\1", final_url)
    print(f"Código HTTP: {status} | Content-Type: {ctype} | terminó en: {dominio} | {len(raw)} bytes")
    try:
        data = json.loads(raw)
    except ValueError:
        titulo = re.search(r"<title>(.*?)</title>", raw, re.S | re.I)
        print(f"Google devolvió una PÁGINA, no JSON. Título: {titulo.group(1).strip() if titulo else '(sin título)'}")
        texto = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", raw, flags=re.S | re.I)
        print("Texto visible de la página:", " ".join(texto.split())[:400])
        return 1
    print(f"Respuesta JSON: ok={data.get('ok')!r} error={data.get('error')!r}")
    firma = str(data.get("rsa_sig", ""))
    archivo = ROOT / "claves_licencia" / "publica.pem"
    if firma and archivo.exists():
        clave = load_public_key_pem(archivo.read_text(encoding="utf-8"))
        valida = verify_pkcs1_sha256(clave, mensaje.encode(), firma)
        print(f"Firma RSA con claves_licencia/publica.pem: {'VÁLIDA' if valida else 'NO coincide (¿PRIVATE_KEY de otro par?)'}")
    return 0 if data.get("ok") else 1


def links_faltantes(links) -> list[str]:
    """Licencias con precio en la app que no tienen su link de pago ("pro" y "pro_mensual" valen igual)."""
    if not isinstance(links, dict):
        links = {}
    faltan = []
    for plan, precios in O.PLAN_PRICING_COP.items():
        for frecuencia in precios:
            claves = [f"{plan}_{frecuencia}"] + ([plan] if frecuencia == "mensual" else [])
            if not any(str(links.get(c) or "").startswith("https://") for c in claves):
                faltan.append(claves[-1])
    return faltan


def secreto_github() -> int:
    """Deja desktop_runtime_config.json listo para el secret, con la clave de publica.pem."""
    archivo_clave = ROOT / "claves_licencia" / "publica.pem"
    archivo_config = ROOT / "desktop_runtime_config.json"
    for archivo in (archivo_clave, archivo_config):
        if not archivo.exists():
            print(f"No encuentro {archivo.name}. Si es desktop_runtime_config.json, ejecuta antes .\\build.ps1 una vez.")
            return 1
    texto = archivo_clave.read_text(encoding="utf-8")
    cuerpo = "".join(linea.strip() for linea in texto.splitlines() if "-----" not in linea)
    load_public_key_pem(cuerpo)  # falla aquí si publica.pem estuviera dañado
    config = json.loads(archivo_config.read_text(encoding="utf-8-sig"))
    faltan = [k for k in ("FILESYNC_PRO_LICENSE_REDEEM_URL", "WOMPI_SUBSCRIPTION_LINK_MAP") if not config.get(k)]
    if faltan:
        print("A desktop_runtime_config.json le faltan: " + ", ".join(faltan) + ". Ejecuta .\\build.ps1 para regenerarlo.")
        return 1
    # Los links de pago salen del .env (lo carga Organizador.py): el archivo generado puede ser
    # de una compilación anterior y no tener todavía los links nuevos.
    if O.SUBSCRIPTION_LINK_MAP:
        config["WOMPI_SUBSCRIPTION_LINK_MAP"] = dict(O.SUBSCRIPTION_LINK_MAP)
    print("Links de pago incluidos: " + ", ".join(sorted(config["WOMPI_SUBSCRIPTION_LINK_MAP"])))
    sin_link = links_faltantes(config["WOMPI_SUBSCRIPTION_LINK_MAP"])
    if sin_link:
        print("Faltan links de pago en WOMPI_SUBSCRIPTION_LINK_MAP del .env: " + ", ".join(sin_link))
        return 1
    config["FILESYNC_PRO_LICENSE_PUBLIC_KEY"] = cuerpo
    # El secreto compartido de Make ya no existe: se quita si quedó de una configuración vieja.
    config.pop("FILESYNC_PRO_LICENSE_SIGNING_SECRET", None)
    valor = json.dumps(config, indent=4, ensure_ascii=False)
    # Misma validación que hace GitHub Actions antes de compilar.
    load_public_key_pem(json.loads(valor)["FILESYNC_PRO_LICENSE_PUBLIC_KEY"])

    # Se corrige solo la clave pública dentro de desktop_runtime_config.json (el
    # archivo que build.ps1 genera y que git ignora) y se abre en el Bloc de notas:
    # así se ve exactamente lo que se copia a GitHub.
    original = json.loads(archivo_config.read_text(encoding="utf-8-sig"))
    if original != config:
        archivo_config.write_text(valor + "\n", encoding="utf-8")
        print("Actualicé desktop_runtime_config.json: links de pago y clave pública correctos, y sin el secreto compartido viejo.")
    print(f"desktop_runtime_config.json está listo: {len(config)} claves, empieza con {{ y termina con }}.")
    print("\n1. Se abrirá en el Bloc de notas: Ctrl+A y luego Ctrl+C (copia TODO, desde la { hasta la }).")
    print("2. GitHub > Settings > Secrets and variables > Actions > FILESYNC_PRO_RUNTIME_CONFIG > Update")
    print("3. Borra lo que haya en el cuadro, pega (Ctrl+V) y presiona «Update secret».")
    print("   El valor pegado debe empezar con {  — si empieza con MIIB es solo la clave y no sirve.")
    if O.LICENSE_PUBLIC_KEY.strip() != cuerpo:
        print("\nAviso: la clave de tu .env no es igual. Cambia su línea por:")
        print(f"FILESYNC_PRO_LICENSE_PUBLIC_KEY={cuerpo}")
    if sys.platform == "win32":
        import subprocess

        subprocess.Popen(["notepad.exe", str(archivo_config)])  # nosec B603 B607 - archivo propio del proyecto
    else:
        print(f"\nAbre {archivo_config} y copia todo su contenido.")
    return 0


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--secreto-github":
        return secreto_github()
    if len(sys.argv) >= 3 and sys.argv[1] == "--apps-script":
        return probar_apps_script(sys.argv[2])
    cliente = O.MakeCodeLicenseClient(O.LICENSE_REDEEM_URL, O.LICENSE_PUBLIC_KEY)
    print(f"URL de licencias configurada: {'sí' if cliente.redeem_url else 'NO'}")
    if cliente.public_key_error:
        print(f"Clave pública: NO VÁLIDA ({cliente.public_key_error})")
        revisar_clave_publica()
    else:
        print(f"Clave pública RSA: {'sí' if cliente.public_key else 'NO (sin ella la app no puede activar licencias)'}")
    if not cliente.redeem_url:
        return 1

    machine = O.LicenseManager.get_demo_device_id()
    key = f"{cliente.DEMO_KEY_PREFIX}{machine}"
    nonce = uuid.uuid4().hex
    body = json.dumps({"v": 1, "action": "demo", "code_hash": key, "machine": machine, "nonce": nonce}).encode()
    req = request.Request(
        cliente.redeem_url, data=body, method="POST",
        headers={"User-Agent": "FileSync-Pro/3", "Content-Type": "application/json"},
    )
    print("\nEnviando consulta de demo...")
    try:
        with request.urlopen(req, timeout=30) as resp:  # nosec B310 - URL https validada por el cliente
            status = resp.status
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read()
    except error.HTTPError as exc:
        print(f"ERROR HTTP {exc.code}: {exc.read()[:500]!r}")
        return 1
    except (error.URLError, OSError) as exc:
        print(f"ERROR DE CONEXIÓN: {exc!r}")
        return 1

    print(f"Código HTTP: {status} | Content-Type: {ctype} | {len(raw)} bytes")
    texto = raw.decode("utf-8", errors="replace")
    print(f"Respuesta (primeros 600 caracteres):\n{texto[:600]}\n")
    try:
        data = json.loads(texto)
    except ValueError as exc:
        print(f"La respuesta NO es JSON válido: {exc}")
        return 1
    estado = str(data.get("demo", ""))
    print(f"ok={data.get('ok')!r}  demo={estado!r}")
    partes = [key, machine, nonce, estado]
    rsa = str(data.get("rsa_sig", ""))
    print(f"rsa_sig: {'vacío' if not rsa else f'{len(rsa)} caracteres'}")
    if "sig" in data:
        print("Aviso: Make todavía envía «sig» (el esquema viejo con secreto compartido).")
    else:
        print("sig: ya no se envía (correcto: solo queda la firma RSA)")
    clave, origen = cliente.public_key, ".env"
    archivo = ROOT / "claves_licencia" / "publica.pem"
    if clave is None and archivo.exists():
        clave, origen = load_public_key_pem(archivo.read_text(encoding="utf-8")), "claves_licencia/publica.pem"
    if clave is not None:
        ok_rsa = verify_pkcs1_sha256(clave, "|".join(partes).encode(), rsa)
        print(f"Firma RSA (rsa_sig) con la clave de {origen}: {'VÁLIDA' if ok_rsa else 'NO coincide'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
