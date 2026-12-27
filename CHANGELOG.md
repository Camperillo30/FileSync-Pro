# Cambios

## 3.5.0

- Windows: botón «Actualizar ahora». Descarga el instalador publicado, comprueba su SHA-256, reemplaza la versión anterior y vuelve a abrir la app (`filesync_core/actualizador.py`). No interrumpe una organización en curso. En Mac sigue el enlace a la página.
- El instalador acepta `/ESPERAR=pid,pid` y `/REABRIR=1`; sin ellos se comporta igual que antes.
- CI: `probar-actualizacion.yml` prueba una actualización completa en Windows.

## 3.4.1

- Los instaladores incluyen los links de pago anual: los de la 3.4.0 salieron solo con los mensuales.
- La publicación se detiene si al secret `FILESYNC_PRO_RUNTIME_CONFIG` le falta algún link mensual o anual.
- `tools/diagnostico_licencia.py --secreto-github` toma los links de pago del `.env` y muestra cuáles van.

## 3.4.0

- Licencias anuales: Básica $189.000, Pro $339.000 y Premium $599.000, por 365 días. «Comprar licencia» muestra el selector Mensual / Anual cuando hay links anuales configurados (`basica_anual`, `pro_anual`, `premium_anual`).
- «Perdí mi código» en «Verificar licencia»: reenvía el mismo código al correo de la compra. Los equipos activados no cambian.
- Corrige: abrir el pago de una renovación bloqueaba la licencia vigente hasta volver a verificarla.
- Los avisos de vencimiento ya no dicen «30 días».
- CI: pip-audit ignora CVE-2026-137940 de Pillow (ImageMath, que la app no usa) hasta que haya una versión corregida en PyPI.

## 3.3.3

- Seguridad: la URL del webhook de canje de Make lleva una clave (`app_key`) y el escenario rechaza las peticiones sin ella. La URL sigue llegando por `FILESYNC_PRO_RUNTIME_CONFIG`; no cambia el código.

## 3.3.2

- El aviso de versión nueva trae un enlace que se puede pulsar y lleva a la página web de FileSync Pro (sección de descargas).
- Las versiones de prueba (etiquetas con guion) ya no se anuncian a los clientes.

## 3.3.1

- Corrige el nombre de la empresa en el pie de la app: «S.C.A Solutions».
- Licencias: se retiró el esquema viejo de firma con secreto compartido. Make solo envía `rsa_sig`, la app solo acepta RSA y los builds exigen la clave pública. Las pruebas firman con una llave RSA de prueba, sin depender de `cryptography`.
- Código: las licencias (`LicenseManager`, `MakeCodeLicenseClient`, demo y modo desarrollador) pasan a `filesync_core/licencias.py`. `Organizador.py` baja de 6.126 a unas 5.000 líneas y las reexporta, así que nada cambia para el usuario. 161 pruebas.

## 3.3.0 (5 de diciembre de 2026)

Implementación de la auditoría técnica del 4 de diciembre de 2026. Detalle y pruebas de cada punto en `PROGRESO_MEJORAS.md`.

### Seguridad y datos
- No se pueden organizar carpetas del sistema, de programas, la carpeta de usuario completa, la raíz del disco del sistema ni los datos de la app (B1).
- Reorganizar una carpeta ya ordenada no renombra los archivos que ya están en su sitio (B2).
- Un error con un archivo ya no detiene la organización (B3).
- El diario anota cada movimiento antes de hacerlo y se sincroniza a disco por lotes (B9).
- Deshacer conserva las copias modificadas, se puede reintentar y ya no cuenta como error los duplicados al copiar (B15).
- En Windows se omiten archivos ocultos y de sistema (`desktop.ini`, `Thumbs.db`, `$RECYCLE.BIN`) (B14).
- Licencias: la licencia local necesita la respuesta firmada del servidor para este equipo; se detecta el reloj atrasado; el código del correo ya no se guarda (B5). Verificación RSA opcional (B4). La URL de licencias exige HTTPS.
- CSV y Excel neutralizan fórmulas (B8). Pillow 13 y pypdf 7, sin vulnerabilidades conocidas (B6).

### Rendimiento
- Escaneo, análisis, deshacer y revisión de licencia en segundo plano (B7, B10). Los hilos hablan con la ventana por una cola (B16).
- Solo se calcula el hash de archivos de tamaño repetido, en bloques de 1 MB (B12).
- «Detectar recibos» apagado por defecto y sin OCR en imágenes de más de 5 MB; tiempo estimado en la confirmación (B11).

### Funciones nuevas
- Facturas electrónicas DIAN (XML y .zip), dígito de verificación del NIT, edición de campos y exportación a Excel.
- Vista previa, reglas propias, historial de las 5 últimas organizaciones y vigilancia de carpeta (Premium).
- Aviso de versión nueva.

### Código
- `Organizador.py` se dividió en `filesync_core/` y `filesync_ui/` (de 6.675 a 6.115 líneas, aun con las funciones nuevas); reexporta lo movido.
- Sin `datetime.utcnow()`, sin código muerto, UPX desactivado (B17–B19). Textos con tildes (B20).
- CI con pruebas en Windows y Linux, `ruff` y `pip-audit`; Dependabot (B22). 159 pruebas automáticas.

### Firma RSA (5 de diciembre)
- Una clave pública mal pegada en el `.env` ya no impide abrir la app: se registra el error y se sigue con la firma anterior. También se acepta entre comillas, con saltos de Windows o sin las líneas BEGIN/END.
- `build.ps1` no compila si la clave pública está incompleta.
- `tools/diagnostico_licencia.py` muestra la respuesta real del servicio de licencias, comprueba las dos firmas y da la línea correcta de la clave para el `.env`.
- Make agrega `rsa_sig` filtrado, de modo que una página de error de Google nunca rompe la respuesta.
- El build de Windows en GitHub Actions ahora incluye la clave pública si está en `FILESYNC_PRO_RUNTIME_CONFIG`.
- `server/firma_licencias.gs` repara la clave privada cuando «Propiedades de script» convierte sus saltos de línea en espacios (error «Argumento no válido: key»).
