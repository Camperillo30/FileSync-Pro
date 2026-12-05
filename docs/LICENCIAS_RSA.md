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
   - Configuración del proyecto → Propiedades del script → agrega `PRIVATE_KEY` con el contenido completo de `privada_pkcs8.pem` y `SHARED_TOKEN` con el de `token_compartido.txt`.
   - Ejecuta `probarFirma` una vez (Google pedirá permiso) y revisa que el registro muestre una firma.
   - Implementar → Nueva implementación → Aplicación web. «Ejecutar como»: tú. «Quién tiene acceso»: cualquier usuario. Copia la URL.

3. **Make.** En el escenario de canje («Canje de codigo»), justo antes del módulo que responde al webhook, agrega un módulo **HTTP → Make a request**:
   - URL: la de la aplicación web. Método: POST. Tipo de cuerpo: JSON.
   - Cuerpo: `{"token": "<SHARED_TOKEN>", "message": "<los mismos campos que hoy firmas, unidos con |, SIN el secreto al final>"}`.
     - Canje: `code_hash|machine|nonce|plan|reference|meses|created_at`.
     - Demo: `fsdemo-<equipo>|machine|nonce|granted o used`.
   - Activa «Parse response» y agrega al JSON de respuesta del webhook el campo `"rsa_sig": "<rsa_sig del módulo HTTP>"`. Deja también el campo `sig` actual: así las versiones anteriores de la app siguen funcionando.
   - Haz lo mismo en la rama de la demo.
   - Si CipherVault usa el mismo escenario, su app ignora el campo nuevo, así que no se rompe.

4. **Probar sin publicar.** Agrega a tu `.env` la línea de `claves_licencia/publica_para_env.txt`:

   ```
   FILESYNC_PRO_LICENSE_PUBLIC_KEY=-----BEGIN PUBLIC KEY-----\nMIIB...\n-----END PUBLIC KEY-----
   ```

   Corre la app desde el código (`python Organizador.py`) y usa «Verificar licencia» con un código de prueba. Si Make no devuelve `rsa_sig`, la app dirá que la respuesta no pudo verificarse: revisa el paso 3.

5. **Publicar.** Compila con `build.ps1` (y agrega la misma clave a `FILESYNC_PRO_RUNTIME_CONFIG` en los secretos de GitHub para el build de Mac). Cuando todos tus clientes tengan esta versión, cambia `FILESYNC_PRO_LICENSE_SIGNING_SECRET` en Make y en el `.env`: el secreto viejo, que ya circuló dentro de ejecutables anteriores, deja de servir.

## Qué pasa con las licencias activadas antes de la 3.3

Desde la 3.3 la app guarda junto a la licencia la respuesta firmada del servidor y la comprueba cada vez que se abre. Una licencia activada con una versión anterior no tiene esa prueba: la primera vez que se abra la 3.3 con internet, la app consulta a Make una sola vez, guarda la prueba y sigue funcionando. Sin internet en ese primer arranque, la app funciona como sin licencia hasta conectarse.
