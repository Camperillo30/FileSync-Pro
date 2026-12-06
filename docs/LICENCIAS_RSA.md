# Licencias con firma RSA (opcional, costo $0)

Desde la versión 3.3, la app sabe verificar firmas RSA. Mientras no la actives, todo sigue funcionando con el esquema actual (firma con el secreto compartido de Make), sin ningún cambio para tus clientes.

## Por qué conviene

Hoy Make firma cada respuesta con un secreto que también viaja dentro del ejecutable. Quien lea ese secreto puede fabricar respuestas de licencia «válidas». Con RSA, el servidor firma con una clave privada que nunca sale de él y la app solo lleva la clave pública, que no sirve para firmar.

## Costo

- Google Apps Script: gratis con una cuenta de Gmail. Si se supera una cuota diaria, el script devuelve un error y se detiene; no hay forma de que genere un cobro.
- Make: cada canje gastará **1 crédito más** (el módulo HTTP que llama al script). Sigue dentro del plan gratuito de 1.000 créditos al mes, que se detiene al agotarse y nunca cobra solo.

## Pasos

1. **Claves.** En tu PC, dentro del proyecto:

   ```
   pip install cryptography
   python tools/generar_claves_licencia.py
   ```

   Se crea `claves_licencia/` (Git la ignora). Copia `privada_pkcs8.pem` a un lugar seguro fuera del proyecto.

2. **Apps Script.** En [script.google.com](https://script.google.com) crea un proyecto nuevo y pega el contenido de `server/firma_licencias.gs`.
   - Configuración del proyecto (engranaje) → **Propiedades de script** → **Añadir propiedad de script**: `PRIVATE_KEY` con el contenido completo de `privada_pkcs8.pem` y `SHARED_TOKEN` con el de `token_compartido.txt`. Guarda.
   - No importa que el cuadro convierta los saltos de línea de la clave en espacios: el script la repara antes de usarla.
   - Ejecuta `probarFirma` una vez (Google pedirá permiso) y revisa que el registro muestre una firma.
   - Implementar → Nueva implementación → Aplicación web. «Ejecutar como»: tú. «Quién tiene acceso»: cualquier usuario. Copia la URL que termina en `/exec`.
   - Si más adelante cambias el código, usa Implementar → Gestionar implementaciones → editar → «Nueva versión», para conservar la misma URL.

3. **Make.** En el escenario «CipherVault - Canje de codigo» ya están los tres módulos HTTP (configurados el 5 de diciembre de 2026):
   - **31 «Firma RSA FileSync»**, en la ruta «Existe», después de la firma de Cloudflare de CipherVault. Mensaje: `code_hash|machine|nonce|plan|reference|meses|created_at`. Lo usan las respuestas 8 y 9.
   - **32 «Firma RSA demo»**, en «Demo FileSync Pro: primera vez». Mensaje: `code_hash|machine|nonce|granted`. Lo usa la respuesta 13.
   - **33 «Firma RSA demo usada»**, primer módulo de «Demo FileSync Pro: ya usada» (el filtro de la ruta está en él). Mensaje: `code_hash|machine|nonce|used`. Lo usa la respuesta 14.
   - Cuerpo de cada uno: `{"token":"<SHARED_TOKEN>","message":"<mensaje>"}`, JSON, «Parse response» activado y **«Follow all redirect» activado** (Apps Script responde con una redirección).
   - Cada uno tiene un manejador de errores *Resume*: si Google falla, la respuesta sale igual pero sin `rsa_sig`, y las activaciones de CipherVault no se afectan.
   - Las respuestas agregan `"rsa_sig":"{{substring(replace(N.data.rsa_sig; "/[^A-Za-z0-9+\/=]/g"; emptystring); 0; 700)}}"` y conservan `sig`. El filtro es obligatorio: si Google devuelve una página de error en vez de JSON, Make metería el HTML completo y la respuesta dejaría de ser JSON para todos (pasó el 5 de diciembre), para que las versiones anteriores sigan funcionando. CipherVault ignora el campo nuevo.
   - Si cambias la URL del script o el token, actualízalos en los tres módulos.

4. **Probar sin publicar.** Ejecuta `.\.venv313\Scripts\python.exe tools\diagnostico_licencia.py`: si la clave del `.env` falta o está mal, te muestra la línea exacta que debes poner (solo el Base64 de la clave, en una sola línea y sin `\n`; es la forma más segura de copiarla). Vuelve a ejecutarlo: debe decir «Firma RSA (rsa_sig) con la clave de .env: VÁLIDA».
   - `--apps-script <URL /exec>` prueba solo el servidor de Google, con el token de `claves_licencia/token_compartido.txt`.
   - Luego abre la app (`.\.venv313\Scripts\python.exe Organizador.py`) y usa «Probar demo gratis» o «Verificar licencia».

5. **Publicar.** Ejecuta `tools\diagnostico_licencia.py --secreto-github` y pega el archivo que abre en el secret `FILESYNC_PRO_RUNTIME_CONFIG` de GitHub. Luego crea la etiqueta de la versión.

## Retirar el secreto compartido de Make

Con la clave pública, la app solo acepta `rsa_sig`; el secreto compartido (`FILESYNC_PRO_LICENSE_SIGNING_SECRET`) ya no la protege. **Cambiarlo no sirve**: las versiones viejas lo llevan dentro y lo seguirían aceptando con un servidor falso, y además dejarían de activar con el Make real. Lo correcto es dejar de usarlo:

1. **Desde la versión 3.3.1** (ya en el código): `build.ps1`, el build de Mac y `--secreto-github` no meten el secreto en la app cuando hay clave pública. La 3.3.0 todavía lo lleva, aunque no lo usa.
2. **Cuando ningún cliente use la 3.2 o anteriores** (la 3.2 no avisa de versiones nuevas: escríbeles), y **CipherVault use su firma Ed25519** (`CIPHERVAULT_LICENSE_PUBKEY` configurada en sus builds):
   - En Make, quita `"sig":"{{sha256(...)}}"` de las respuestas 8, 9, 13 y 14 (las demás no lo tienen). Deja `rsa_sig`.
   - Borra `FILESYNC_PRO_LICENSE_SIGNING_SECRET` del `.env` de FileSync y `CIPHERVAULT_ACTIVATION_SECRET` del de CipherVault, si lo tiene.
   - Ejecuta `tools\diagnostico_licencia.py`: debe decir «Firma RSA (rsa_sig) con la clave de .env: VÁLIDA».
3. Desde ese momento no queda ningún secreto compartido: la única llave que puede firmar es la privada, guardada en Apps Script.

## Qué pasa con las licencias activadas antes de la 3.3

Desde la 3.3 la app guarda junto a la licencia la respuesta firmada del servidor y la comprueba cada vez que se abre. Una licencia activada con una versión anterior no tiene esa prueba: la primera vez que se abra la 3.3 con internet, la app consulta a Make una sola vez, guarda la prueba y sigue funcionando. Sin internet en ese primer arranque, la app funciona como sin licencia hasta conectarse.
