# Registro de progreso: implementación de la auditoría

Auditoría de referencia: «Auditoría técnica de FileSync Pro 3.2.0» (4 de diciembre de 2026).
Regla de este registro: una mejora solo se marca como **Verificada** cuando una prueba automática o una ejecución real la comprobó. Modificar el código no basta.

## Copia de seguridad

- `_respaldo_original/FileSync_Pro_original_2026-12-04.zip`: los 42 archivos de código, configuración, documentación e imágenes del proyecto tal como estaban antes de cualquier cambio. Hash SHA-256 `0f253efe8e241d68fec226a07f2ece8fe8b8f022e544fb71724db4492a8fc0c5`, comprobado después de copiarlo al PC.
- No incluye `.env` ni `desktop_runtime_config*.json`, porque guardan secretos y ningún cambio los toca.
- Restaurar: cerrar la app, descomprimir el zip sobre la carpeta del proyecto y aceptar reemplazar. Con Git también sirve `git checkout -- .` si aún no hiciste commit de los cambios.

## Módulos

| Módulo | Estado |
| --- | --- |
| M1 Seguridad de archivos | Terminado y verificado |
| M2 Licencias | Terminado y verificado (la parte de servidor requiere tus pasos) |
| M3 Facturas y dependencias | Terminado y verificado |
| M4 Rendimiento | Terminado y verificado |
| M5 Arquitectura y limpieza | Terminado y verificado |
| M6 Interfaz y funciones nuevas | Terminado y verificado |
| M7 CI y pruebas integrales | Terminado y verificado (Windows lo comprobará el CI) |
| M8 Documentación y entrega | Terminado |

## Bitácora

- 2026-12-04: copia de seguridad creada y verificada. Línea base: 96 pruebas en verde (Linux, Python 3.13, Xvfb).
- M1 terminado. 21 pruebas nuevas en `tests/test_seguridad_archivos.py`, todas en verde junto con las 96 originales (117 en total):
  - B1: `protected_folder_reason` rechaza la carpeta de usuario completa, la raíz del disco del sistema, `AppData`, `Program Files`, `~/Library` y los datos de la app; el recorrido nunca entra a los datos de la app; aviso extra por encima de 5.000 archivos.
  - B2: un archivo que ya está en su carpeta correcta se deja intacto (nuevo contador «ya organizados»).
  - B3: los errores de un archivo ya no detienen la corrida; el diario se escribe en un `finally`.
  - B9: línea `pending` antes de cada movimiento y `fsync` por lotes; `filesync_core/journal.py` resuelve los cortes mirando el disco.
  - B12: solo se calcula el hash de archivos cuyo tamaño se repite; bloques de 1 MB.
  - B13: `.csv` queda solo en Documentos (donde siempre se organizó).
  - B14: en Windows se omiten archivos ocultos y de sistema (`desktop.ini`, `Thumbs.db`, `$RECYCLE.BIN`).
  - B15: Deshacer conserva las copias editadas, se puede reintentar y corre en segundo plano.
  - B16 (adelantado): los hilos hablan con la ventana por una cola (`_post_ui`).
  - Problema nuevo encontrado y corregido: al deshacer una organización hecha copiando, cada duplicado se contaba como error.
  - Historial de las 5 últimas organizaciones (base para «deshacer cualquiera reciente»).
- M2 terminado. 13 pruebas nuevas en `tests/test_licencias_seguras.py` con un servidor falso que firma con RSA de verdad (130 pruebas en total, todas en verde):
  - B4: `filesync_core/rsa_verify.py` verifica firmas RSA sin bibliotecas nuevas. Con `FILESYNC_PRO_LICENSE_PUBLIC_KEY` configurada, la app exige la firma RSA y el secreto deja de bastar. Servidor en `server/firma_licencias.gs`, claves con `tools/generar_claves_licencia.py`, pasos en `docs/LICENCIAS_RSA.md`. **Activado el 5 de diciembre:** Apps Script publicado, módulos HTTP en Make con filtro de `rsa_sig`, y la 3.3.0 publicada con la clave pública.
  - B5: la licencia guardada necesita la respuesta firmada del servidor para este equipo; editar plan o fecha, o copiar `license.json` a otro equipo, la bloquea. Se detecta el reloj atrasado más de 24 h. El código del correo ya no se guarda (se guarda una credencial derivada).
  - B7: la revisión automática corre en segundo plano, solo al enfocar la ventana principal y como mucho cada 12 horas, falle o no.
- M3 terminado. 8 pruebas nuevas en `tests/test_facturas_dian.py` (138 en total, todas en verde):
  - B6: Pillow 13.0 y pypdf 7.x en `requirements-desktop.txt`; `pip-audit` ya no encuentra vulnerabilidades conocidas. Las pruebas pasan con esas versiones en Linux; falta compilar y probar en Windows y Mac (lo hace el CI de GitHub o tu PC).
  - B8: CSV y Excel neutralizan cualquier texto que empiece por `=`, `+`, `-`, `@`, tabulador o retorno (sin tocar montos negativos).
  - Nuevo: lectura exacta de facturas electrónicas DIAN (XML UBL, `AttachedDocument` y `.zip`), con protección contra XML malicioso y zips enormes.
  - Nuevo: dígito de verificación del NIT (probado con los NIT públicos de la DIAN y de Bancolombia); columna «Dígito NIT» y filas a revisar resaltadas.
  - Nuevo: editar los campos de una factura antes de exportar (doble clic en la fila).
  - Nuevo: exportar a Excel con montos numéricos y fila de totales. Dependencia nueva: `openpyxl` 3.1.5 (licencia MIT, gratuita).
  - Tabla de facturas con barra horizontal y texto completo de la celda al pasar el mouse.
- M4 terminado. 4 pruebas en `tests/test_rendimiento.py` y 6 de integración en `tests/test_ventana_integracion.py`, que abren la ventana real bajo Xvfb y recorren organizar → deshacer → exportar (148 en total):
  - B10: «Iniciar organización» y «Analizar directorio» recorren la carpeta en segundo plano y una sola vez (antes, dos veces en el hilo de la ventana). Deshacer también corre en segundo plano (desde M1).
  - B11: «Detectar recibos» viene apagado; no se hace OCR de imágenes de más de 5 MB; el resumen muestra el tiempo estimado.
  - B12 y B16 quedaron hechos en M1.
  - Confirmación más clara: estructura real del destino y qué significa MOVER o COPIAR (antes decía «orden numérico y alfabético», que no ocurre).
  - Nota honesta: la prueba de integración de organización falló una vez en la primera de 22 ejecuciones completas y no se volvió a reproducir. Le agregué un mensaje de diagnóstico detallado por si vuelve a pasar en el CI.
- M5 terminado (148 pruebas en verde en 5 ejecuciones completas seguidas, sin avisos):
  - `Organizador.py` pasó de 6.675 a 5.677 líneas. Salieron a `filesync_core/`: `organizador.py` (reglas de organización), `extractor_facturas.py`, `recuperacion.py` (diario, reanudar, historial) y `almacenamiento.py`; y a un paquete nuevo `filesync_ui/`: `tema.py`, `dialogos.py` y `widgets.py`. `Organizador.py` los reexporta, así que nada que los importe desde allí se rompe.
  - 5 de diciembre: las licencias (`LicenseManager`, `MakeCodeLicenseClient`, demo y modo desarrollador) pasaron a `filesync_core/licencias.py`; `Organizador.py` queda en unas 5.000 líneas. `tests/test_licencias_modulo.py` comprueba que el modo desarrollador se sigue leyendo del `.env`.
  - Las licencias (`LicenseManager`, `MakeCodeLicenseClient`) se quedan en `Organizador.py` por ahora: dependen de la configuración que se carga al iniciar y moverlas exige cambiar las pruebas de configuración embebida. Es el siguiente paso natural, sin urgencia.
  - B17: `datetime.utcnow()` reemplazado en todo el código y las pruebas (ya no hay avisos de obsolescencia).
  - B18: UPX desactivado en el `.exe`; `openpyxl` declarado en el `.spec`.
  - B19: borrado el código muerto (`TRIAL_DAYS`, `days_left_in_trial`, `warm_up`, `health_check`, la rama de activación automática del flujo antiguo, `plan_links` sin uso, importaciones sin uso).
  - Problema nuevo encontrado y corregido: en las pruebas, Python podía liberar variables de Tkinter desde un hilo de trabajo; ahora se liberan en el hilo principal. Es la causa probable de la falla intermitente vista en M4.
- M6 terminado. 6 pruebas nuevas con la ventana real y 1 de reglas (155 en total, todas en verde). Captura de la ventana revisada bajo Xvfb (las fuentes de Linux difieren de Windows):
  - B20: textos con tildes y signos de pregunta («Extracción finalizada», «¿Deseas limpiar…?», «imágenes», «organización»).
  - Vista previa: muestra a dónde iría cada archivo sin mover nada (primeros 300).
  - Historial: las 5 últimas organizaciones, con «Deshacer la seleccionada».
  - Reglas propias: «si el nombre contiene X, va a la carpeta Y», sin distinguir mayúsculas ni tildes; los nombres de carpeta se limpian para que una regla nunca saque archivos del destino.
  - Vigilar carpeta (solo Premium, que no tiene límite de usos): cada minuto organiza los archivos nuevos que llevan 2 minutos sin cambiar; ignora descargas en curso (`.crdownload`, `.part`…).
  - Aviso de versión nueva: una consulta al día a la lista pública de versiones de GitHub (gratis, 60 consultas por hora sin cuenta, sin forma de generar cobros); se apaga con `FILESYNC_PRO_UPDATE_CHECK=0`.
  - Versión de la app: 3.3.0.
- M7 terminado:
  - `.github/workflows/ci.yml`: en cada push corre `ruff`, `pip-audit` y las pruebas en Linux (con Xvfb) y en Windows. Solo ejecutores estándar, gratuitos en repositorios públicos. `.github/dependabot.yml` avisa cada semana de dependencias nuevas o vulnerables. `requirements-dev.txt` lista las herramientas (todas gratuitas).
  - `bandit` (análisis de seguridad) ya no reporta problemas de gravedad media ni alta: la URL de licencias ahora exige HTTPS (prueba nueva) y el análisis de XML quedó documentado como protegido.
  - `pip-audit`: sin vulnerabilidades conocidas. `ruff`: sin errores.
  - 156 pruebas en verde en 3 ejecuciones completas seguidas (96 originales + 60 nuevas).
  - Arranque real como usuario nuevo, sin licencia: sin excepciones, sin diálogos inesperados, licencia Básica bloqueada como corresponde, cierre limpio.
  - Limitación: aquí no hay Windows ni Mac. El CI de GitHub ejecutará las pruebas en Windows en tu próximo push; el `.exe` y el `.dmg` hay que compilarlos y probarlos en tus equipos.
- M8 terminado: README, `CHANGELOG.md`, notas de versión, avisos de terceros (openpyxl, MIT) y guía `docs/LICENCIAS_RSA.md`. Antes de copiar al PC, las 156 pruebas se corrieron sobre una copia del proyecto original con los archivos nuevos encima: todas en verde.

## Resultado por mejora

| Mejora de auditoría | Implementada | Verificada | Costo |
| --- | --- | --- | --- |
| B1 Carpetas protegidas como origen y destino | Sí | Sí | $0 |
| B2 No renombrar lo ya organizado | Sí | Sí | $0 |
| B3 Errores por archivo sin detener la corrida | Sí | Sí | $0 |
| B4 Firma RSA de licencias | Sí, en la app | Sí, con servidor de prueba | $0 (falta publicar el Apps Script y el módulo HTTP en Make) |
| B5 Licencia local con respaldo firmado y reloj atrasado | Sí | Sí | $0 |
| B6 Pillow 13 y pypdf 7 | Sí | Sí en Linux; falta el build de Windows y Mac | $0 |
| B7 Revisión de licencia en segundo plano y cada 12 h | Sí | Sí | $0 |
| B8 CSV y Excel sin fórmulas | Sí | Sí | $0 |
| B9 Diario con intención previa y `fsync` | Sí | Sí | $0 |
| B10 Escaneo, análisis y deshacer en segundo plano | Sí | Sí, con la ventana real | $0 |
| B11 Recibos apagados por defecto y OCR acotado | Sí | Sí | $0 |
| B12 Hash solo de tamaños repetidos, bloques de 1 MB | Sí | Sí | $0 |
| B13 `.csv` en una sola categoría | Sí | Sí | $0 |
| B14 Omitir ocultos y de sistema en Windows | Sí | Sí (por nombre; los atributos reales los prueba el CI de Windows) | $0 |
| B15 Deshacer seguro y reintentable | Sí | Sí | $0 |
| B16 Cola entre hilos y ventana | Sí | Sí | $0 |
| B17 Sin `datetime.utcnow()` | Sí | Sí | $0 |
| B18 UPX desactivado | Sí | Sí (el `.spec` se analiza bien); falta compilar | $0 |
| B19 Código muerto eliminado | Sí | Sí | $0 |
| B20 Textos con tildes | Sí | Sí | $0 |
| B20 Capturas nuevas del README | No | No | $0 (requiere tomar capturas en Windows) |
| B21 Limpiar variables del `.env` | No | No | $0 (no toqué tu `.env` porque guarda secretos; ver pendientes) |
| B22 CI en Windows y Linux, ruff, pip-audit, Dependabot | Sí | Sí en local; el CI correrá en tu próximo push | $0 |
| Dividir `Organizador.py` en módulos | Sí | Sí | $0 |
| Factura electrónica DIAN | Sí | Sí | $0 |
| Dígito de verificación del NIT | Sí | Sí | $0 |
| Vista previa | Sí | Sí | $0 |
| Corregir campos de facturas | Sí | Sí | $0 |
| Exportar a Excel | Sí | Sí | $0 |
| Reglas propias | Sí | Sí | $0 |
| Aviso de versión nueva | Sí | Sí | $0 |
| Historial de organizaciones | Sí | Sí | $0 |
| Vigilar una carpeta (Premium) | Sí | Sí | $0 |
| Firma de código de Windows | No | No | De pago (desde unos EUR 169 al año); se mantiene la alternativa gratuita actual |
| Apple Developer Program | No | No | De pago (USD 99 al año); se mantiene la aprobación manual actual |

## Pendientes y por qué

- **Firma RSA en el servidor (B4):** gratuita, pero requiere tus cuentas de Google y de Make y cambia el flujo de producción, que también usa CipherVault. Pasos en `docs/LICENCIAS_RSA.md`.
- **Compilar y probar el `.exe` y el `.dmg`:** aquí no hay Windows ni Mac. El CI de GitHub corre las pruebas en Windows en el próximo push; el instalador hay que generarlo con `build.ps1`.
- **Capturas del README:** hay que tomarlas en Windows para que se vean con las fuentes reales.
- **Limpiar el `.env` (B21):** no lo modifiqué porque guarda secretos. Puedes borrar a mano `FILESYNC_PRO_OWNER_HOSTNAMES`, `FILESYNC_PRO_OWNER_DEVICE_IDS`, `FILESYNC_PRO_DEV_DEVICE_IDS` y, si ya no lo usas en ningún proyecto, `WOMPI_EVENTS_SECRET`.
- **Sitio web (`docs/index.html`):** actualizado a v3.3.0 el 5 de diciembre, junto con la publicación de la versión.
