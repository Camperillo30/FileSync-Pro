"""Facturas electrónicas DIAN, validación de NIT y exportación segura.

- `parse_ubl_xml` / `read_invoice_zip`: leen la factura electrónica que exige la
  DIAN (XML UBL 2.1, sola o envuelta en un `AttachedDocument`, dentro o fuera
  de un `.zip`). Los datos salen exactos, sin OCR.
- `nit_check_digit` / `nit_status`: dígito de verificación del NIT con el
  algoritmo público de la DIAN (módulo 11).
- `csv_safe`, `write_csv`, `write_xlsx`: exportan los resultados sin que un
  texto de la factura pueda convertirse en una fórmula de Excel.

No importa Tkinter, así que todo se prueba sin abrir ventanas.
"""

from __future__ import annotations

import csv
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

# --- Dígito de verificación del NIT ----------------------------------------------
_NIT_WEIGHTS = (3, 7, 13, 17, 19, 23, 29, 37, 41, 43, 47, 53, 59, 67, 71)


def nit_check_digit(base: str) -> int:
    """Dígito de verificación de un NIT colombiano (sin el dígito)."""
    digits = re.sub(r"\D", "", base or "")
    if not digits or len(digits) > len(_NIT_WEIGHTS):
        raise ValueError("NIT no válido")
    total = sum(int(d) * w for d, w in zip(reversed(digits), _NIT_WEIGHTS, strict=False))
    remainder = total % 11
    return remainder if remainder in (0, 1) else 11 - remainder


def nit_status(nit: str) -> str:
    """"válido", "revisar" o "" (cuando no hay NIT con dígito de verificación).

    Se espera el formato habitual `900.123.456-7`. Si el NIT no trae guion, no
    se puede saber cuál es el dígito de verificación y se deja en blanco."""
    text = str(nit or "").strip()
    match = re.fullmatch(r"([\d.\s]{6,})-\s*(\d)", text)
    if not match:
        return ""
    try:
        return "válido" if nit_check_digit(match.group(1)) == int(match.group(2)) else "revisar"
    except ValueError:
        return "revisar"


# --- Factura electrónica (UBL 2.1) ----------------------------------------------------
_NS = {
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
}
MAX_XML_BYTES = 5 * 1024 * 1024
MAX_ZIP_ENTRIES = 50


def _safe_parse(data: bytes) -> ET.Element | None:
    """Analiza XML rechazando DOCTYPE/ENTITY (evita ataques de expansión de
    entidades) y archivos demasiado grandes. Devuelve None si no es XML."""
    if len(data) > MAX_XML_BYTES:
        return None
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        return None
    try:
        # nosec B314: arriba se rechazan DOCTYPE y ENTITY (sin ellos no hay
        # expansión de entidades ni entidades externas) y el tamaño está acotado.
        return ET.fromstring(data)  # nosec B314
    except ET.ParseError:
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _text(node: ET.Element | None, path: str) -> str:
    if node is None:
        return ""
    found = node.find(path, _NS)
    return (found.text or "").strip() if found is not None and found.text else ""


def _money(value: str) -> str:
    """Monto UBL ("1190000.00") al formato de la app ("1,190,000.00")."""
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return ""


def _find_invoice(root: ET.Element) -> ET.Element | None:
    """Devuelve el nodo Invoice/CreditNote/DebitNote, aunque venga dentro de un
    AttachedDocument (como lo entregan los facturadores a los clientes)."""
    if _local(root.tag) in {"Invoice", "CreditNote", "DebitNote"}:
        return root
    if _local(root.tag) != "AttachedDocument":
        return None
    for description in root.iter(f"{{{_NS['cbc']}}}Description"):
        inner_text = (description.text or "").strip()
        if "<" not in inner_text:
            continue
        inner = _safe_parse(inner_text.encode("utf-8"))
        if inner is not None and _local(inner.tag) in {"Invoice", "CreditNote", "DebitNote"}:
            return inner
    return None


def parse_ubl_xml(data: bytes) -> dict | None:
    """Campos de una factura electrónica DIAN, o None si el XML no es una."""
    root = _safe_parse(data)
    if root is None:
        return None
    invoice = _find_invoice(root)
    if invoice is None:
        return None
    supplier = invoice.find("cac:AccountingSupplierParty/cac:Party", _NS)
    name = _text(supplier, "cac:PartyTaxScheme/cbc:RegistrationName") or _text(supplier, "cac:PartyName/cbc:Name") or _text(
        supplier, "cac:PartyLegalEntity/cbc:RegistrationName"
    )
    tax_scheme = supplier.find("cac:PartyTaxScheme/cbc:CompanyID", _NS) if supplier is not None else None
    nit = (tax_scheme.text or "").strip() if tax_scheme is not None and tax_scheme.text else ""
    check = tax_scheme.get("schemeID", "") if tax_scheme is not None else ""
    if nit and check.isdigit() and "-" not in nit:
        nit = f"{nit}-{check}"
    payable = _text(invoice, "cac:LegalMonetaryTotal/cbc:PayableAmount")
    subtotal = _text(invoice, "cac:LegalMonetaryTotal/cbc:LineExtensionAmount")
    iva = ""
    for tax_total in invoice.findall("cac:TaxTotal", _NS):
        scheme = _text(tax_total, "cac:TaxSubtotal/cac:TaxCategory/cac:TaxScheme/cbc:Name")
        if not scheme or scheme.upper() == "IVA":
            iva = _text(tax_total, "cbc:TaxAmount")
            break
    return {
        "proveedor": name,
        "numero": _text(invoice, "cbc:ID"),
        "fecha": _text(invoice, "cbc:IssueDate"),
        "nit": nit,
        "email": _text(supplier, "cac:Contact/cbc:ElectronicMail"),
        "subtotal": _money(subtotal),
        "iva": _money(iva),
        "total": _money(payable),
        "cufe": _text(invoice, "cbc:UUID"),
    }


def read_invoice_zip(path: str | Path) -> dict | None:
    """Busca una factura electrónica dentro de un .zip (sin extraerlo a disco).

    Se ignoran archivos grandes o zips con demasiadas entradas, para que un zip
    malicioso no agote la memoria."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ZIP_ENTRIES:
                return None
            for entry in entries:
                if not entry.filename.lower().endswith(".xml") or entry.file_size > MAX_XML_BYTES:
                    continue
                with archive.open(entry) as handle:
                    data = handle.read(MAX_XML_BYTES + 1)
                parsed = parse_ubl_xml(data)
                if parsed is not None:
                    return parsed
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return None
    return None


# --- Exportación segura ------------------------------------------------------------
EXPORT_FIELDS = (
    "archivo", "ruta", "proveedor", "numero", "fecha", "nit", "nit_verificacion", "email",
    "subtotal", "iva", "total", "confianza", "estado", "origen",
)
EXPORT_HEADERS = {
    "archivo": "Archivo", "ruta": "Ruta", "proveedor": "Proveedor", "numero": "Factura", "fecha": "Fecha",
    "nit": "NIT/ID", "nit_verificacion": "Dígito NIT", "email": "Correo", "subtotal": "Subtotal", "iva": "IVA",
    "total": "Total", "confianza": "Confianza", "estado": "Estado", "origen": "Origen",
}
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_MONEY_FIELDS = {"subtotal", "iva", "total"}


def csv_safe(value: object) -> str:
    """Texto que Excel no puede interpretar como fórmula.

    Un campo que empieza por = + - @ o un tabulador se trata como fórmula al
    abrir el archivo; anteponer un apóstrofo lo deja como texto. Los montos
    negativos válidos ("-1,000.00") no se tocan."""
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_START) and not re.fullmatch(r"-[\d,]+(\.\d+)?", text):
        return "'" + text
    return text


def write_csv(rows: list[dict], path: str | Path) -> None:
    """CSV en UTF-8 con BOM (Excel en Windows lee bien tildes y ñ)."""
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow([EXPORT_HEADERS[f] for f in EXPORT_FIELDS])
        for row in rows:
            writer.writerow([csv_safe(row.get(f, "")) for f in EXPORT_FIELDS])


def _number(text: str) -> float | None:
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


def write_xlsx(rows: list[dict], path: str | Path) -> None:
    """Libro de Excel con encabezados en negrita, montos como números y una
    fila de totales. Requiere `openpyxl` (licencia MIT)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Facturas"
    sheet.append([EXPORT_HEADERS[f] for f in EXPORT_FIELDS])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="13284A")
    for row in rows:
        values = []
        for field in EXPORT_FIELDS:
            raw = row.get(field, "")
            number = _number(raw) if field in _MONEY_FIELDS and raw else None
            values.append(number if number is not None else csv_safe(raw))
        sheet.append(values)
    last = sheet.max_row
    if rows:
        sheet.append(["Total"] + [""] * (len(EXPORT_FIELDS) - 1))
        for field in _MONEY_FIELDS:
            column = get_column_letter(EXPORT_FIELDS.index(field) + 1)
            cell = sheet[f"{column}{last + 1}"]
            cell.value = f"=SUM({column}2:{column}{last})"
            cell.font = Font(bold=True)
        sheet[f"A{last + 1}"].font = Font(bold=True)
    for field in _MONEY_FIELDS:
        column = get_column_letter(EXPORT_FIELDS.index(field) + 1)
        for cell in sheet[column][1:]:
            cell.number_format = "#,##0.00"
    for index, field in enumerate(EXPORT_FIELDS, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = 40 if field == "ruta" else 18
    sheet.freeze_panes = "A2"
    workbook.save(path)
