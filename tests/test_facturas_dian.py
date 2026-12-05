"""Pruebas del extractor de facturas (auditoría B8 y funciones nuevas):
factura electrónica DIAN, dígito de verificación del NIT, CSV seguro y Excel."""

import csv
import zipfile
from pathlib import Path

import pytest

from filesync_core.facturas import (
    csv_safe,
    nit_check_digit,
    nit_status,
    parse_ubl_xml,
    read_invoice_zip,
    write_csv,
    write_xlsx,
)

FACTURA_UBL = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
 xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
 xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ID>SETP990000123</cbc:ID>
  <cbc:UUID>abc123cufe</cbc:UUID>
  <cbc:IssueDate>2026-11-28</cbc:IssueDate>
  <cac:AccountingSupplierParty><cac:Party>
    <cac:PartyName><cbc:Name>Papelería La Esquina</cbc:Name></cac:PartyName>
    <cac:PartyTaxScheme>
      <cbc:RegistrationName>Papelería La Esquina S.A.S.</cbc:RegistrationName>
      <cbc:CompanyID schemeID="{dv}" schemeName="31">900123456</cbc:CompanyID>
    </cac:PartyTaxScheme>
    <cac:Contact><cbc:ElectronicMail>facturas@esquina.co</cbc:ElectronicMail></cac:Contact>
  </cac:Party></cac:AccountingSupplierParty>
  <cac:TaxTotal><cbc:TaxAmount currencyID="COP">190000.00</cbc:TaxAmount>
    <cac:TaxSubtotal><cac:TaxCategory><cac:TaxScheme><cbc:Name>IVA</cbc:Name></cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal>
  </cac:TaxTotal>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="COP">1000000.00</cbc:LineExtensionAmount>
    <cbc:PayableAmount currencyID="COP">1190000.00</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
</Invoice>"""


def _factura():
    return FACTURA_UBL.replace("{dv}", str(nit_check_digit("900123456")))


# --- NIT -------------------------------------------------------------------------
def test_digito_de_verificacion_de_nit_conocidos():
    # NIT de la DIAN (800.197.268-4) y de Bancolombia (890.903.938-8), públicos.
    assert nit_check_digit("800197268") == 4
    assert nit_check_digit("890903938") == 8
    assert nit_status("800.197.268-4") == "válido"
    assert nit_status("800.197.268-5") == "revisar"
    assert nit_status("CC 1020304050") == ""


# --- Factura electrónica DIAN ---------------------------------------------------------
def test_lee_la_factura_electronica_sin_ocr():
    datos = parse_ubl_xml(_factura().encode())
    assert datos["proveedor"] == "Papelería La Esquina S.A.S."
    assert datos["numero"] == "SETP990000123"
    assert datos["fecha"] == "2026-11-28"
    assert nit_status(datos["nit"]) == "válido"
    assert datos["total"] == "1,190,000.00" and datos["iva"] == "190,000.00" and datos["subtotal"] == "1,000,000.00"
    assert datos["email"] == "facturas@esquina.co"


def test_lee_la_factura_dentro_de_attached_document_y_zip(tmp_path):
    envuelta = (
        '<AttachedDocument xmlns="urn:oasis:names:specification:ubl:schema:xsd:AttachedDocument-2" '
        'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
        'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
        "<cac:Attachment><cac:ExternalReference><cbc:Description><![CDATA["
        + _factura().split("?>", 1)[1]
        + "]]></cbc:Description></cac:ExternalReference></cac:Attachment></AttachedDocument>"
    )
    archivo = tmp_path / "fv.zip"
    with zipfile.ZipFile(archivo, "w") as z:
        z.writestr("ad0123.xml", envuelta)
        z.writestr("fv0123.pdf", b"%PDF-1.4")
    assert read_invoice_zip(archivo)["numero"] == "SETP990000123"


def test_rechaza_xml_con_entidades():
    bomba = '<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa">]><Invoice>&a;</Invoice>'
    assert parse_ubl_xml(bomba.encode()) is None


def test_zip_sin_factura_o_danado(tmp_path):
    vacio = tmp_path / "otro.zip"
    with zipfile.ZipFile(vacio, "w") as z:
        z.writestr("leeme.txt", "hola")
    assert read_invoice_zip(vacio) is None
    danado = tmp_path / "roto.zip"
    danado.write_bytes(b"no es un zip")
    assert read_invoice_zip(danado) is None


def test_el_extractor_usa_el_xml_y_marca_el_origen(tmp_path):
    pytest.importorskip("tkinter")
    import Organizador

    archivo = tmp_path / "factura.xml"
    archivo.write_text(_factura(), encoding="utf-8")
    resultado = Organizador.InvoiceExtractor().extract(archivo)
    assert resultado["estado"] == "ok" and resultado["confianza"] == "100%"
    assert resultado["origen"] == "XML DIAN" and resultado["nit_verificacion"] == "válido"


# --- B8: exportación segura -----------------------------------------------------------
def test_csv_neutraliza_formulas(tmp_path):
    filas = [{"proveedor": '=HYPERLINK("http://x","clic")', "numero": "+57", "email": "@x", "total": "-1,000.00"}]
    salida = tmp_path / "f.csv"
    write_csv(filas, salida)
    with open(salida, encoding="utf-8-sig", newline="") as handle:
        datos = list(csv.DictReader(handle))[0]
    assert datos["Proveedor"].startswith("'=")
    assert datos["Factura"] == "'+57" and datos["Correo"] == "'@x"
    assert datos["Total"] == "-1,000.00"  # un monto negativo legítimo no se altera
    assert csv_safe("Papelería") == "Papelería"


def test_excel_con_montos_numericos_y_totales(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    filas = [
        {"archivo": "a.pdf", "proveedor": "=1+1", "total": "1,190,000.00", "iva": "190,000.00", "subtotal": "1,000,000.00"},
        {"archivo": "b.pdf", "proveedor": "Otro", "total": "10.50"},
    ]
    salida = tmp_path / "f.xlsx"
    write_xlsx(filas, salida)
    hoja = openpyxl.load_workbook(salida).active
    encabezados = [c.value for c in hoja[1]]
    col_total = encabezados.index("Total") + 1
    assert hoja.cell(row=2, column=col_total).value == 1190000.0
    assert hoja.cell(row=2, column=encabezados.index("Proveedor") + 1).value == "'=1+1"
    assert hoja.cell(row=4, column=col_total).value.startswith("=SUM(")
    assert Path(salida).stat().st_size > 0
