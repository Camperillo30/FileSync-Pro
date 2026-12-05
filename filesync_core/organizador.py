"""Reglas de organización de archivos (categorías, fechas, recibos, nombres).

Separado de la ventana (`Organizador.py`) para poder probarlo y reutilizarlo
sin abrir Tkinter. `Organizador.py` reexporta `ModernOrganizadorArchivos`, así
que el código existente que lo importa desde allí sigue funcionando.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path

try:
    from PIL import ExifTags, Image, UnidentifiedImageError
except ImportError:  # la app sigue funcionando sin Pillow (sin EXIF ni OCR)
    ExifTags = None
    Image = None
    UnidentifiedImageError = OSError

try:
    import pytesseract
except ImportError:
    pytesseract = None

MONTH_FOLDER_NAMES = {
    1: "01 - Enero",
    2: "02 - Febrero",
    3: "03 - Marzo",
    4: "04 - Abril",
    5: "05 - Mayo",
    6: "06 - Junio",
    7: "07 - Julio",
    8: "08 - Agosto",
    9: "09 - Septiembre",
    10: "10 - Octubre",
    11: "11 - Noviembre",
    12: "12 - Diciembre",
}


class ModernOrganizadorArchivos:
    """Lógica de organización de archivos.

    Esta clase no toca la interfaz gráfica ni mueve archivos por sí misma:
    solo decide cosas (a qué categoría pertenece un archivo, en qué carpeta
    de fecha debería ir, si dos archivos son duplicados por su hash, si una
    imagen parece un recibo/factura, qué nombre único usar si ya existe un
    archivo con ese nombre en el destino...). Quien realmente copia/mueve
    los archivos usando esta información es `ModernOrganizadorGUI`.
    """

    def __init__(self):
        # Mapa de categoría -> lista de extensiones que pertenecen a ella.
        # "Recibos" se deja vacío a propósito: no se detecta por extensión,
        # sino por contenido (ver `es_recibo`) cuando la detección de
        # recibos está activada.
        self.categorias = {
            "Recibos": [],
            "Imagenes": [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".svg", ".webp", ".ico"],
            "Documentos": [".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".xls", ".xlsx", ".ppt", ".pptx", ".csv"],
            "Audio": [".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".mid", ".midi"],
            "Video": [".mp4", ".avi", ".mov", ".mkv", ".flv", ".wmv", ".mpeg", ".mpg", ".webm"],
            "Comprimidos": [".zip", ".rar", ".7z", ".tar", ".gz", ".bz2"],
            "Ejecutables": [".exe", ".msi", ".app", ".sh", ".bat", ".cmd"],
            "Codigo": [".py", ".java", ".cpp", ".c", ".js", ".html", ".css", ".php", ".rb", ".pl", ".json", ".xml"],
            "Sistema": [".dll", ".sys", ".ini", ".cfg", ".log", ".bak"],
            # .csv vive solo en Documentos (junto a las hojas de cálculo, como
            # siempre se organizó); antes también figuraba aquí sin efecto.
            "Datos": [".db", ".sqlite", ".mdb", ".accdb"],
            "Diseno": [".psd", ".ai", ".eps", ".indd", ".xd", ".fig", ".sketch"],
            "eBooks": [".epub", ".mobi", ".azw", ".azw3"],
            "Otros": [],
        }
        self.categorias_ui = {
            "Imagenes": "Imágenes",
            "Video": "Vídeo",
            "Codigo": "Código",
            "Diseno": "Diseño",
        }
        self.image_extensions = set(self.categorias["Imagenes"])
        # Palabras que, si aparecen en el nombre del archivo o su carpeta,
        # bastan por sí solas para marcarlo como recibo/factura.
        self.receipt_keywords = (
            "recibo",
            "receipt",
            "factura",
            "invoice",
            "ticket",
            "boleta",
            "comprobante",
            "pago",
            "payment",
        )
        # Palabras "fuertes": si el OCR encuentra varias de estas en el
        # texto de la imagen, es buena señal de que es un recibo.
        self.receipt_primary_keywords = (
            "recibo",
            "receipt",
            "factura",
            "invoice",
            "ticket",
            "boleta",
            "comprobante",
            "subtotal",
            "total",
            "iva",
            "nit",
        )
        # Palabras "débiles": por sí solas no bastan, pero suman puntos
        # junto con las palabras primarias (ver la fórmula en `es_recibo`).
        self.receipt_secondary_keywords = (
            "fecha",
            "hora",
            "transaccion",
            "autorizacion",
            "cliente",
            "cajero",
            "efectivo",
            "tarjeta",
            "debito",
            "credito",
            "cantidad",
            "precio",
            "pagado",
            "gracias por su compra",
        )
        self.receipt_amount_pattern = re.compile(r"(cop|usd|eur|mxn|ars|clp|\$)\s*\d", re.IGNORECASE)  # ¿hay un monto con moneda?
        self.receipt_date_pattern = re.compile(r"\b\d{1,4}[\/\-:]\d{1,2}[\/\-:]\d{1,4}\b")  # ¿hay algo con forma de fecha?
        # Dos formas de fecha que se buscan dentro del NOMBRE del archivo:
        # AAAA-MM-DD (y variantes con "_" o ".") o DD-MM-AAAA.
        self.filename_date_patterns = (
            re.compile(r"(?P<year>19\d{2}|20\d{2})[-_\.]?(?P<month>0[1-9]|1[0-2])[-_\.]?(?P<day>0[1-9]|[12]\d|3[01])"),
            re.compile(r"(?P<day>0[1-9]|[12]\d|3[01])[-_\.](?P<month>0[1-9]|1[0-2])[-_\.](?P<year>19\d{2}|20\d{2})"),
        )
        # Tabla para quitar tildes/ñ al comparar texto (ver `_normalizar_texto`).
        self._text_translation = str.maketrans(
            {
                "á": "a",
                "é": "e",
                "í": "i",
                "ó": "o",
                "ú": "u",
                "ü": "u",
                "ñ": "n",
            }
        )
        self._exif_tag_ids = {}
        if ExifTags is not None:
            self._exif_tag_ids = {str(name): tag_id for tag_id, name in ExifTags.TAGS.items()}
        # Cachés en memoria (por ruta de archivo) para no repetir trabajo
        # costoso (OCR, lectura EXIF) si se consulta el mismo archivo varias
        # veces durante una misma organización.
        self._receipt_detection_cache = {}
        self._date_reference_cache = {}
        self._ocr_text_cache = {}
        self.hashes_archivos = {}  # hash SHA-256 -> ruta del primer archivo visto con ese contenido (detecta duplicados).
        self.estadisticas = self._nuevas_estadisticas()

    @staticmethod
    def _nuevas_estadisticas():
        """Diccionario "en blanco" para llevar la cuenta de una corrida:
        cuántos archivos había, cuántos se procesaron, cuántos duplicados y
        errores hubo, y qué categorías se usaron."""
        return {
            "total_archivos": 0,
            "procesados": 0,
            "duplicados": 0,
            "errores": 0,
            "carpetas_vacias_eliminadas": 0,
            "ya_organizados": 0,  # Archivos que ya estaban en su carpeta correcta (no se tocaron).
            "archivos_vacios": [],  # Rutas de archivos de 0 bytes encontrados (se avisa al final).
            "categorias_usadas": set(),
        }

    def reset(self):
        """Limpia cachés y estadísticas para empezar una organización nueva
        desde cero (se llama antes de cada corrida)."""
        self._receipt_detection_cache = {}
        self._date_reference_cache = {}
        self._ocr_text_cache = {}
        self.hashes_archivos = {}
        self.estadisticas = self._nuevas_estadisticas()

    def calcular_hash_archivo(self, ruta_archivo):
        """Calcula el hash SHA-256 del contenido de un archivo, leyéndolo
        en bloques de 1 MB (para no cargar archivos grandes enteros en
        memoria). Dos archivos con el mismo hash tienen el mismo contenido
        byte a byte; así es como se detectan duplicados. Devuelve `None`
        si el archivo no se puede leer."""
        hash_obj = hashlib.sha256()
        try:
            with open(ruta_archivo, "rb") as archivo:
                for bloque in iter(lambda: archivo.read(1024 * 1024), b""):
                    hash_obj.update(bloque)
            return hash_obj.hexdigest()
        except OSError:
            return None

    def es_imagen(self, extension):
        """True si la extensión (por ejemplo `.jpg`) corresponde a una
        imagen conocida."""
        return extension.lower() in self.image_extensions

    def obtener_categoria(self, extension, nombre_archivo="", ruta_archivo=None, detectar_recibos=False):
        """Decide a qué categoría pertenece un archivo.

        Orden de decisión:
        1. Si la detección de recibos está activada y es una imagen que
           parece un recibo/factura -> "Recibos".
        2. Si su extensión está en el mapa `self.categorias` -> esa
           categoría.
        3. Si no, se intenta adivinar por palabras clave en el nombre
           (instaladores, licencias/readme, copias de seguridad...).
        4. Si nada aplica -> "Otros".
        """
        extension = extension.lower()
        if detectar_recibos and ruta_archivo is not None and self.es_imagen(extension) and self.es_recibo(ruta_archivo, nombre_archivo):
            return "Recibos"
        for categoria, extensiones in self.categorias.items():
            if extension in extensiones:
                return categoria

        nombre_lower = nombre_archivo.lower()
        if any(word in nombre_lower for word in ["setup", "install", "installer"]):
            return "Ejecutables"
        if any(word in nombre_lower for word in ["readme", "license", "changelog"]):
            return "Documentos"
        if any(word in nombre_lower for word in ["backup", "old", "copy"]):
            return "Sistema"
        return "Otros"

    def obtener_nombre_categoria_ui(self, categoria):
        """Nombre "bonito" de la categoría para mostrar en pantalla (por
        ejemplo "Codigo" -> "Código"); si no hay traducción, devuelve el
        nombre interno tal cual."""
        return self.categorias_ui.get(categoria, categoria)

    def construir_ruta_destino(
        self,
        destino_base,
        ruta_archivo,
        organizar_por_categoria=True,
        organizar_por_fecha=True,
        detectar_recibos=False,
    ):
        """Calcula la carpeta de destino final para un archivo, combinando
        (según lo que esté activado) año/mes de la fecha de referencia y
        categoría. Por ejemplo: `destino/2024/03 - Marzo/Imagenes/`.
        Una regla propia del usuario (`reglas_usuario`) que coincida con el
        nombre del archivo reemplaza a la categoría automática.
        Devuelve tanto la categoría detectada como la ruta completa."""
        categoria = self.categoria_por_regla(ruta_archivo.name) or self.obtener_categoria(
            ruta_archivo.suffix,
            ruta_archivo.name,
            ruta_archivo=ruta_archivo,
            detectar_recibos=detectar_recibos,
        )
        ruta_destino = Path(destino_base)
        if organizar_por_fecha:
            fecha_referencia = self.obtener_fecha_referencia(ruta_archivo)
            ruta_destino = ruta_destino / str(fecha_referencia.year) / self.formatear_carpeta_mes(fecha_referencia)
        if organizar_por_categoria:
            ruta_destino = ruta_destino / categoria
        return categoria, ruta_destino

    # --- Reglas propias del usuario -------------------------------------------
    MAX_REGLAS = 50

    @staticmethod
    def nombre_carpeta_seguro(nombre):
        """Nombre de carpeta válido en Windows y macOS, o "" si no sirve.

        Impide separadores de ruta, `..` y caracteres prohibidos, para que una
        regla nunca pueda mandar archivos fuera de la carpeta de destino."""
        limpio = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(nombre or "")).strip().strip(".")
        if not limpio or limpio in {".", ".."} or len(limpio) > 60:
            return ""
        if limpio.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?i)(COM|LPT)\d", limpio):
            return ""
        return limpio

    def configurar_reglas(self, reglas):
        """Carga reglas `[{"contiene": "extracto", "carpeta": "Bancos"}, ...]`.
        Se ignoran las inválidas; se conservan como mucho `MAX_REGLAS`."""
        validas = []
        for regla in reglas or []:
            if not isinstance(regla, dict):
                continue
            palabra = self._normalizar_texto(regla.get("contiene", "")).strip()
            carpeta = self.nombre_carpeta_seguro(regla.get("carpeta", ""))
            if len(palabra) >= 2 and carpeta:
                validas.append((palabra, carpeta))
        self.reglas_usuario = validas[: self.MAX_REGLAS]

    def categoria_por_regla(self, nombre_archivo):
        """Carpeta de la primera regla cuyo texto aparece en el nombre del
        archivo (sin distinguir mayúsculas ni tildes), o None."""
        reglas = getattr(self, "reglas_usuario", None)
        if not reglas:
            return None
        nombre = self._normalizar_texto(nombre_archivo)
        for palabra, carpeta in reglas:
            if palabra in nombre:
                return carpeta
        return None

    @staticmethod
    def formatear_carpeta_mes(fecha_referencia):
        """Nombre de la subcarpeta del mes, por ejemplo "03 - Marzo"."""
        return MONTH_FOLDER_NAMES.get(fecha_referencia.month, f"{fecha_referencia.month:02d}")

    def obtener_fecha_referencia(self, ruta_archivo):
        """Fecha que se usa para decidir en qué carpeta año/mes va el
        archivo. Se intenta en este orden (y se cachea el resultado):
        1. Fecha EXIF de la foto (si es una imagen con esos metadatos).
        2. Fecha detectada en el propio nombre del archivo.
        3. Fecha de última modificación del archivo en disco.
        4. Si todo falla, la fecha/hora actual.
        """
        cache_key = str(ruta_archivo)
        if cache_key in self._date_reference_cache:
            return self._date_reference_cache[cache_key]

        fecha_referencia = None
        if self.es_imagen(ruta_archivo.suffix):
            fecha_referencia = self._extraer_fecha_exif(ruta_archivo)
        if fecha_referencia is None:
            fecha_referencia = self._extraer_fecha_desde_nombre(ruta_archivo.stem)
        if fecha_referencia is None:
            try:
                fecha_referencia = dt.datetime.fromtimestamp(ruta_archivo.stat().st_mtime)
            except OSError:
                fecha_referencia = dt.datetime.now()
        self._date_reference_cache[cache_key] = fecha_referencia
        return fecha_referencia

    def _extraer_fecha_exif(self, ruta_archivo):
        """Intenta leer la fecha en que se tomó la foto desde sus metadatos
        EXIF (`DateTimeOriginal`, luego `DateTimeDigitized`, luego
        `DateTime`, en ese orden de preferencia). Devuelve `None` si no hay
        Pillow instalado, no es imagen, o no tiene esos metadatos."""
        if Image is None or not self.es_imagen(ruta_archivo.suffix):
            return None
        try:
            with Image.open(ruta_archivo) as imagen:
                exif_data = imagen.getexif()
        except (OSError, ValueError, UnidentifiedImageError):
            return None
        if not exif_data:
            return None

        for tag_name in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
            tag_id = self._exif_tag_ids.get(tag_name)
            if tag_id is None:
                continue
            fecha = self._parsear_fecha_candidata(exif_data.get(tag_id))
            if fecha is not None:
                return fecha
        return None

    def _extraer_fecha_desde_nombre(self, nombre_archivo):
        """Busca una fecha con forma AAAA-MM-DD o DD-MM-AAAA dentro del
        nombre del archivo (por ejemplo `factura_2024-03-15.pdf`)."""
        for patron in self.filename_date_patterns:
            match = patron.search(nombre_archivo)
            if not match:
                continue
            try:
                return dt.datetime(
                    int(match.group("year")),
                    int(match.group("month")),
                    int(match.group("day")),
                )
            except ValueError:
                continue
        return None

    @staticmethod
    def _parsear_fecha_candidata(raw_value):
        """Convierte un valor EXIF crudo (texto o bytes, en varios formatos
        posibles de fecha/hora) en un `datetime` de Python, o `None` si no
        se pudo interpretar de ninguna forma conocida."""
        if not raw_value:
            return None
        if isinstance(raw_value, bytes):
            for encoding in ("utf-8", "latin-1"):
                try:
                    raw_value = raw_value.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                return None

        texto = str(raw_value).strip()
        if not texto:
            return None
        texto = texto.replace("T", " ")
        if len(texto) >= 19:
            candidato = texto[:19]
            for formato in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                try:
                    return dt.datetime.strptime(candidato, formato)
                except ValueError:
                    continue
        for formato in ("%Y:%m:%d", "%Y-%m-%d"):
            try:
                return dt.datetime.strptime(texto[:10], formato)
            except ValueError:
                continue
        return None

    MAX_RECEIPT_OCR_BYTES = 5 * 1024 * 1024
    # Segundos aproximados de OCR por imagen, solo para el tiempo estimado.
    SEGUNDOS_OCR_POR_IMAGEN = 1.5

    def es_recibo(self, ruta_archivo, nombre_archivo=""):
        """Decide si una imagen es probablemente un recibo/factura.

        Primero revisa si el nombre del archivo o de su carpeta ya lo
        delata (por ejemplo "factura_super.jpg"). Si no, y hay OCR
        disponible, extrae el texto de la imagen y aplica una fórmula de
        puntaje: 2 o más palabras "primarias" (total, IVA, NIT...), o 1
        primaria más 2 secundarias / un monto con moneda / algo con forma
        de fecha. El resultado se guarda en caché por archivo.
        """
        cache_key = str(ruta_archivo)
        if cache_key in self._receipt_detection_cache:
            return self._receipt_detection_cache[cache_key]

        if not self.es_imagen(ruta_archivo.suffix):
            self._receipt_detection_cache[cache_key] = False
            return False

        texto_base = self._normalizar_texto(f"{ruta_archivo.parent.name} {nombre_archivo or ruta_archivo.name}")
        if any(keyword in texto_base for keyword in self.receipt_keywords):
            self._receipt_detection_cache[cache_key] = True
            return True

        # Una foto de cámara pesada casi nunca es un recibo y el OCR sobre ella
        # tarda varios segundos: se omite por encima de `MAX_RECEIPT_OCR_BYTES`.
        try:
            demasiado_grande = ruta_archivo.stat().st_size > self.MAX_RECEIPT_OCR_BYTES
        except OSError:
            demasiado_grande = True
        if demasiado_grande:
            self._receipt_detection_cache[cache_key] = False
            return False

        texto_ocr = self._extraer_texto_imagen(ruta_archivo)
        if not texto_ocr:
            self._receipt_detection_cache[cache_key] = False
            return False

        primarias = sum(1 for keyword in self.receipt_primary_keywords if keyword in texto_ocr)
        secundarias = sum(1 for keyword in self.receipt_secondary_keywords if keyword in texto_ocr)
        tiene_importe = bool(self.receipt_amount_pattern.search(texto_ocr))
        tiene_fecha = bool(self.receipt_date_pattern.search(texto_ocr))
        es_recibo = primarias >= 2 or (primarias >= 1 and (secundarias >= 2 or tiene_importe or tiene_fecha))
        self._receipt_detection_cache[cache_key] = es_recibo
        return es_recibo

    def _extraer_texto_imagen(self, ruta_archivo):
        """Ejecuta OCR (Tesseract, español+inglés) sobre una imagen y
        devuelve el texto reconocido, normalizado. Antes de reconocer,
        convierte la imagen a escala de grises y la agranda si es pequeña
        (el OCR funciona mejor con imágenes de al menos ~1600px de lado),
        lo cual mejora la precisión sin modificar el archivo original.
        Cualquier error (imagen corrupta, Tesseract no instalado, etc.) se
        traduce simplemente en texto vacío. Resultado cacheado por archivo.
        """
        cache_key = str(ruta_archivo)
        if cache_key in self._ocr_text_cache:
            return self._ocr_text_cache[cache_key]
        if Image is None or pytesseract is None:
            self._ocr_text_cache[cache_key] = ""
            return ""

        try:
            with Image.open(ruta_archivo) as imagen:
                procesada = imagen.convert("L")
                ancho, alto = procesada.size
                lado_mayor = max(ancho, alto, 1)
                if lado_mayor < 1600:
                    factor = max(1, round(1600 / lado_mayor))
                    if factor > 1:
                        procesada = procesada.resize((ancho * factor, alto * factor))
                texto = pytesseract.image_to_string(procesada, lang="spa+eng")
        except Exception:
            texto = ""

        texto_normalizado = self._normalizar_texto(texto)
        self._ocr_text_cache[cache_key] = texto_normalizado
        return texto_normalizado

    def _normalizar_texto(self, valor):
        """Pasa un texto a minúsculas, sin espacios sobrantes y sin
        tildes/ñ, para que las comparaciones de palabras clave no dependan
        de cómo estén escritas exactamente."""
        return str(valor or "").strip().lower().translate(self._text_translation)

    def generar_nombre_unico(self, ruta_destino, nombre_original):
        """Si `nombre_original` ya existe en `ruta_destino`, genera un
        nombre alternativo agregando una marca de tiempo (y un contador si
        hiciera falta), para nunca sobrescribir un archivo existente."""
        nombre_base = Path(nombre_original).stem
        extension = Path(nombre_original).suffix
        candidato = ruta_destino / nombre_original
        if not candidato.exists():
            return candidato

        timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        contador = 0
        while True:
            sufijo = f"_{timestamp}" if contador == 0 else f"_{timestamp}_{contador}"
            candidato = ruta_destino / f"{nombre_base}{sufijo}{extension}"
            if not candidato.exists():
                return candidato
            contador += 1

    @staticmethod
    def clave_orden_personalizada(nombre_archivo):
        """Clave de ordenamiento para listar archivos: los que empiezan
        con número van primero y se ordenan numéricamente (para que
        "2.txt" quede antes que "10.txt", en vez de orden alfabético puro);
        el resto se ordena alfabéticamente después."""
        nombre_sin_ext = Path(nombre_archivo).stem.lower()
        if nombre_sin_ext and nombre_sin_ext[0].isdigit():
            match = re.match(r"^(\d+)", nombre_sin_ext)
            return (0, int(match.group(1)) if match else 0, nombre_sin_ext)
        return (1, nombre_sin_ext, nombre_sin_ext)

    def obtener_todas_extensiones(self):
        """Lista ordenada de todas las extensiones conocidas por la app
        (unión de todas las categorías); se usa para poblar el filtro de
        "tipo de archivo" en la interfaz."""
        extensiones = set()
        for lista in self.categorias.values():
            extensiones.update(lista)
        return sorted(extensiones)
