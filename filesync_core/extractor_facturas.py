"""Extractor de facturas: obtiene proveedor, número, fecha, NIT y montos de
imágenes (OCR), PDF digitales, texto plano y facturas electrónicas DIAN.

Separado de la ventana (`Organizador.py`, que lo reexporta) para probarlo sin
Tkinter.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

from .facturas import nit_status, parse_ubl_xml, read_invoice_zip

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    import pytesseract
except ImportError:
    pytesseract = None

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


class InvoiceExtractor:
    """Extrae campos comunes desde facturas en imagen, PDF digital o texto.

    Es la clase detrás de la pestaña "Facturas" de la interfaz: recibe la
    ruta de una factura (foto, PDF o texto plano), obtiene su texto (con
    OCR si es imagen, o con `pypdf` si es un PDF con texto digital) y luego
    usa expresiones regulares + palabras clave para intentar rellenar
    proveedor, número de factura, fecha, NIT, correo, subtotal, IVA y
    total. Todo esto es una heurística (no hay garantía de acierto), por
    eso cada resultado incluye un porcentaje de "confianza" calculado en
    `_confidence_score` según cuántos campos se lograron completar.
    """

    IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".webp"}
    PDF_EXTENSIONS = {".pdf"}
    TEXT_EXTENSIONS = {".txt", ".csv", ".xml"}
    # Facturas electrónicas DIAN: el XML UBL (o el .zip que lo trae) se lee
    # campo por campo, sin OCR (ver `filesync_core/facturas.py`).
    DIAN_EXTENSIONS = {".xml", ".zip"}
    SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS | TEXT_EXTENSIONS | DIAN_EXTENSIONS

    # Palabras clave (en minúscula, sin tildes) que ayudan a ubicar cada
    # campo dentro del texto extraído de la factura.
    INVOICE_LABELS = (
        "factura electronica de venta",
        "factura de venta",
        "factura",
        "invoice",
        "comprobante",
    )
    NUMBER_LABELS = (
        "numero",
        "nro",
        "no",
        "num",
        "factura",
        "invoice",
        "consecutivo",
    )
    TOTAL_LABELS = (
        "total a pagar",
        "valor total",
        "total factura",
        "total",
        "importe total",
        "amount due",
    )
    SUBTOTAL_LABELS = (
        "subtotal",
        "sub total",
        "base gravable",
        "base imponible",
        "valor bruto",
    )
    TAX_LABELS = (
        "iva",
        "impuesto",
        "impuestos",
        "tax",
        "vat",
    )

    # Patrón de fecha: DD/MM/AAAA (o con "-"/".") o AAAA/MM/DD.
    date_pattern = re.compile(
        r"\b("
        r"\d{1,2}[\/\-.]\d{1,2}[\/\-.]\d{2,4}"
        r"|"
        r"\d{4}[\/\-.]\d{1,2}[\/\-.]\d{1,2}"
        r")\b"
    )
    # Patrón de "monto de dinero": número con separadores de miles/decimales,
    # opcionalmente con un código de moneda o el símbolo "$" antes o después.
    amount_pattern = re.compile(r"(?:COP|USD|EUR|MXN|ARS|CLP|\$)?\s*[-+]?\d[\d.,]*(?:\s*(?:COP|USD|EUR|MXN|ARS|CLP))?", re.IGNORECASE)
    # Identificación tributaria: NIT, RUC, CUIT, RFC, CIF... seguida del número.
    id_pattern = re.compile(r"\b(?:NIT|RUC|CUIT|RFC|CIF|ID|Identificacion)\s*[:#\-]?\s*([0-9A-Z.\-]{5,})", re.IGNORECASE)
    # Número de factura: "Factura No. 12345", "Invoice #ABC-99", etc.
    invoice_number_pattern = re.compile(
        r"\b(?:Factura|Invoice|No\.?|Nro\.?|Numero|Num\.?|Consecutivo)\s*(?:No\.?|Nro\.?|Numero|#|:|-)?\s*([A-Z0-9][A-Z0-9\-_.]{2,})",
        re.IGNORECASE,
    )
    email_pattern = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)

    def __init__(self):
        self._ocr_cache = {}  # texto OCR ya calculado, por ruta de archivo.

    def is_supported(self, path):
        """True si la extensión del archivo es una de las que esta clase
        sabe leer (imagen, PDF o texto plano)."""
        return Path(path).suffix.lower() in self.SUPPORTED_EXTENSIONS

    def extract_many(self, paths):
        """Aplica `extract` a una lista de rutas y devuelve la lista de
        resultados en el mismo orden (se usa al seleccionar varias
        facturas a la vez en la interfaz)."""
        results = []
        for path in paths:
            results.append(self.extract(path))
        return results

    def extract(self, path):
        """Procesa una factura y devuelve un diccionario con todos los
        campos encontrados (o vacíos si no se pudieron detectar), más
        `confianza` (0-100%) y `estado` ("ok", "parcial", "sin_texto" o
        un mensaje de error)."""
        invoice_path = Path(path)
        result = {
            "archivo": invoice_path.name,
            "ruta": str(invoice_path),
            "proveedor": "",
            "numero": "",
            "fecha": "",
            "nit": "",
            "email": "",
            "subtotal": "",
            "iva": "",
            "total": "",
            "confianza": "0%",
            "estado": "sin_texto",
            "texto": "",
            "nit_verificacion": "",
            "origen": "",
        }

        suffix = invoice_path.suffix.lower()
        if suffix in self.DIAN_EXTENSIONS:
            try:
                if suffix == ".zip":
                    dian = read_invoice_zip(invoice_path)
                else:
                    dian = parse_ubl_xml(invoice_path.read_bytes()[: 5 * 1024 * 1024 + 1])
            except OSError as exc:
                result["estado"] = f"error: {exc}"
                return result
            if dian is not None:
                result.update({k: v for k, v in dian.items() if k in result})
                result["texto"] = f"Factura electrónica DIAN (XML UBL). CUFE: {dian.get('cufe', '')}"
                result["confianza"] = "100%"
                result["estado"] = "ok"
                result["origen"] = "XML DIAN"
                result["nit_verificacion"] = nit_status(result["nit"])
                return result
            if suffix == ".zip":
                result["estado"] = "sin factura electrónica"
                return result

        try:
            text = self.extract_text(invoice_path)
        except Exception as exc:
            result["estado"] = f"error: {exc}"
            return result

        normalized_text = self._normalize_text(text)
        result["texto"] = normalized_text[:4000]
        if not normalized_text:
            return result

        lines = self._clean_lines(normalized_text)
        result.update(
            {
                "proveedor": self._extract_supplier(lines),
                "numero": self._extract_invoice_number(normalized_text, lines),
                "fecha": self._extract_date(normalized_text, lines),
                "nit": self._extract_tax_id(normalized_text),
                "email": self._extract_email(normalized_text),
                "subtotal": self._find_labeled_amount(lines, self.SUBTOTAL_LABELS),
                "iva": self._find_labeled_amount(lines, self.TAX_LABELS),
                "total": self._extract_total(lines),
            }
        )
        score = self._confidence_score(result)
        result["confianza"] = f"{score}%"
        result["estado"] = "ok" if score >= 65 else "parcial"
        result["nit_verificacion"] = nit_status(result["nit"])
        result["origen"] = {".pdf": "PDF"}.get(suffix, "OCR" if suffix in self.IMAGE_EXTENSIONS else "Texto")
        return result

    def extract_text(self, path):
        """Obtiene el texto crudo de la factura según su tipo de archivo:
        OCR para imágenes, extracción de texto de PDF, o lectura directa
        si ya es un archivo de texto. Lanza `ValueError` si la extensión
        no está soportada."""
        suffix = path.suffix.lower()
        if suffix in self.IMAGE_EXTENSIONS:
            return self._extract_image_text(path)
        if suffix in self.PDF_EXTENSIONS:
            return self._extract_pdf_text(path)
        if suffix in self.TEXT_EXTENSIONS:
            return path.read_text(encoding="utf-8", errors="ignore")
        raise ValueError("Formato no soportado")

    def _extract_image_text(self, path):
        """OCR de una imagen de factura (más agresivo que el de
        `ModernOrganizadorArchivos`: agranda hasta 1800px de lado en vez de
        1600, porque aquí se necesita leer números y textos pequeños con
        precisión, no solo detectar palabras clave)."""
        if Image is None or pytesseract is None:
            raise RuntimeError("Falta instalar Pillow o Tesseract OCR para leer imágenes.")
        cache_key = str(path)
        if cache_key in self._ocr_cache:
            return self._ocr_cache[cache_key]
        with Image.open(path) as image:
            text = self._ocr_pil_image(image)
        self._ocr_cache[cache_key] = text
        return text

    @staticmethod
    def _ocr_pil_image(image):
        """OCR de una imagen ya abierta (PIL): la pasa a escala de grises y
        la agranda hasta ~1800px de lado si es pequeña, para que Tesseract
        lea mejor los números. Lo usan las imágenes de factura y los PDFs
        escaneados."""
        processed = image.convert("L")
        width, height = processed.size
        longest_side = max(width, height, 1)
        if longest_side < 1800:
            scale = max(1, round(1800 / longest_side))
            if scale > 1:
                processed = processed.resize((width * scale, height * scale))
        return pytesseract.image_to_string(processed, lang="spa+eng")

    # Un PDF escaneado trae cada página como una imagen; si el texto digital
    # tiene menos de estos caracteres útiles, se intenta leer con OCR.
    PDF_MIN_TEXT_CHARS = 20
    PDF_MAX_OCR_IMAGES_PER_PAGE = 3

    def _extract_pdf_text(self, path):
        """Extrae el texto de un PDF (primeras 5 páginas; las facturas casi
        siempre tienen lo relevante al inicio).

        1. Primero intenta el texto "digital" con `pypdf` (PDFs generados
           por un programa de facturación).
        2. Si casi no hay texto, el PDF probablemente es escaneado (cada
           página es una foto): entonces saca las imágenes incrustadas de
           cada página y les aplica OCR. Si no hay Tesseract instalado, se
           devuelve lo que se haya podido leer (puede quedar vacío)."""
        if PdfReader is None:
            raise RuntimeError("Falta instalar pypdf para leer PDFs digitales.")
        cache_key = str(path)
        if cache_key in self._ocr_cache:
            return self._ocr_cache[cache_key]
        reader = PdfReader(str(path))
        pages = reader.pages[:5]
        digital_text = "\n".join((page.extract_text() or "") for page in pages)
        if len(re.sub(r"\s+", "", digital_text)) >= self.PDF_MIN_TEXT_CHARS:
            return digital_text
        if Image is None or pytesseract is None:
            return digital_text

        ocr_parts = []
        for page in pages:
            try:
                page_images = list(page.images)[: self.PDF_MAX_OCR_IMAGES_PER_PAGE]
            except Exception:
                continue
            for embedded in page_images:
                try:
                    image = embedded.image
                    if image is None:
                        image = Image.open(io.BytesIO(embedded.data))
                    ocr_parts.append(self._ocr_pil_image(image))
                except Exception:
                    continue
        text = "\n".join(part for part in ocr_parts if part.strip()) or digital_text
        self._ocr_cache[cache_key] = text
        return text

    @staticmethod
    def _normalize_text(text):
        """Colapsa espacios/tabs repetidos y unifica saltos de línea."""
        return re.sub(r"[ \t]+", " ", str(text or "")).replace("\r", "\n").strip()

    @staticmethod
    def _clean_lines(text):
        """Divide el texto en líneas, descartando las que quedan vacías."""
        return [line.strip() for line in text.splitlines() if line.strip()]

    @staticmethod
    def _fold(text):
        """Versión en minúsculas y sin tildes de un texto, solo para
        comparar contra palabras clave (el texto original no se modifica)."""
        translation = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN")
        return str(text or "").translate(translation).lower()

    def _extract_supplier(self, lines):
        """Adivina el nombre del proveedor: recorre las primeras 12 líneas
        y devuelve la primera que no sea una etiqueta conocida (factura,
        NIT, fecha...), no sea muy corta, y no parezca en sí misma un monto
        o una fecha. Es una heurística simple: en la mayoría de facturas el
        nombre del negocio aparece cerca del encabezado."""
        ignored = ("factura", "invoice", "nit", "ruc", "fecha", "total", "subtotal", "iva", "www.", "http")
        for line in lines[:12]:
            folded = self._fold(line)
            if len(line) < 4 or any(token in folded for token in ignored):
                continue
            if self.amount_pattern.search(line) or self.date_pattern.search(line):
                continue
            return line[:120]
        return ""

    def _extract_invoice_number(self, text, lines):
        """Busca el número de factura: primero en las líneas que contienen
        una etiqueta relevante ("número", "factura", "consecutivo"...), y
        si no aparece ahí, como último recurso en todo el texto."""
        for line in lines[:30]:
            folded = self._fold(line)
            if not any(label in folded for label in self.NUMBER_LABELS):
                continue
            match = self.invoice_number_pattern.search(line)
            if match:
                return match.group(1).strip(" .:-#")
        match = self.invoice_number_pattern.search(text)
        if match:
            return match.group(1).strip(" .:-#")
        return ""

    def _extract_date(self, text, lines):
        """Busca la fecha de la factura: prioriza líneas que mencionan
        "fecha"/"date"/"emisión"; si ninguna tiene una fecha reconocible,
        busca cualquier fecha en todo el texto."""
        for line in lines[:40]:
            folded = self._fold(line)
            if "fecha" in folded or "date" in folded or "emision" in folded:
                match = self.date_pattern.search(line)
                if match:
                    return match.group(1)
        match = self.date_pattern.search(text)
        return match.group(1) if match else ""

    def _extract_tax_id(self, text):
        """Busca un NIT/RUC/RFC/CUIT/CIF en el texto completo."""
        match = self.id_pattern.search(text)
        return match.group(1).strip(" .:-#") if match else ""

    def _extract_email(self, text):
        """Busca la primera dirección de correo que aparezca en el texto."""
        match = self.email_pattern.search(text)
        return match.group(0) if match else ""

    def _extract_total(self, lines):
        """Busca el total de la factura: primero cerca de una etiqueta
        como "total a pagar" (tomando el último monto encontrado, porque
        el total real suele ser el último número de esa línea); si no hay
        ninguna etiqueta de total, usa el último monto de dinero que
        aparezca en todo el documento como aproximación."""
        total = self._find_labeled_amount(lines, self.TOTAL_LABELS, prefer_last=True)
        if total:
            return total
        all_amounts = []
        for line in lines:
            all_amounts.extend(self._extract_amounts(line))
        if not all_amounts:
            return ""
        return all_amounts[-1]

    def _find_labeled_amount(self, lines, labels, prefer_last=False):
        """Busca montos de dinero solo en las líneas que contienen alguna
        de las `labels` dadas (por ejemplo, las etiquetas de subtotal o de
        IVA), y devuelve el primero o el último encontrado según
        `prefer_last`."""
        candidates = []
        for line in lines:
            folded = self._fold(line)
            if any(label in folded for label in labels):
                amounts = self._extract_amounts(line)
                if amounts:
                    candidates.extend(amounts)
        if not candidates:
            return ""
        return candidates[-1] if prefer_last else candidates[0]

    def _extract_amounts(self, line):
        """Encuentra todos los montos de dinero en una línea de texto y
        los normaliza a un formato numérico consistente."""
        amounts = []
        for match in self.amount_pattern.finditer(line):
            raw = match.group(0)
            # Un número seguido de "%" es una tarifa ("IVA 19%"), no un
            # monto: si se tomara, el IVA saldría como 19.00.
            if line[match.end():].lstrip().startswith("%"):
                continue
            normalized = self._normalize_money(raw)
            if normalized:
                amounts.append(normalized)
        return amounts

    @staticmethod
    def _normalize_money(raw):
        """Convierte un texto de monto (que puede venir en formato
        colombiano "1.234.567,89" o en formato inglés "1,234,567.89",
        entre otros) a un número con formato consistente "1,234,567.89".

        La parte delicada es decidir cuál símbolo (`,` o `.`) es el
        separador decimal cuando aparecen los dos: se asume que el que
        aparece MÁS A LA DERECHA es el decimal (así "1.234,56" y
        "1,234.56" se interpretan correctamente). Si el texto no resulta
        ser un número válido al final, se devuelve tal cual llegó.
        """
        text = re.sub(r"(?i)\b(COP|USD|EUR|MXN|ARS|CLP)\b", "", str(raw or ""))
        text = text.replace("$", "").strip()
        text = re.sub(r"[^0-9,.\-]", "", text)
        if not re.search(r"\d", text):
            return ""
        if "," in text and "." in text:
            decimal_separator = "," if text.rfind(",") > text.rfind(".") else "."
            thousand_separator = "." if decimal_separator == "," else ","
            text = text.replace(thousand_separator, "").replace(decimal_separator, ".")
        elif "," in text:
            parts = text.split(",")
            text = "".join(parts[:-1]) + "." + parts[-1] if len(parts[-1]) <= 2 else "".join(parts)
        elif "." in text:
            parts = text.split(".")
            text = "".join(parts[:-1]) + "." + parts[-1] if len(parts[-1]) <= 2 else "".join(parts)
        try:
            return f"{float(text):,.2f}"
        except ValueError:
            return raw.strip()

    @staticmethod
    def _confidence_score(result):
        """Porcentaje de "confianza" del resultado: qué proporción de los
        7 campos importantes se logró completar. No mide si los valores
        son correctos, solo si se encontró algo para cada campo."""
        important_fields = ("proveedor", "numero", "fecha", "nit", "subtotal", "iva", "total")
        found = sum(1 for field in important_fields if result.get(field))
        return round((found / len(important_fields)) * 100)
