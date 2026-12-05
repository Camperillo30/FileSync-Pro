"""Pruebas de rendimiento de la auditoría (B11 y B12): OCR de recibos acotado,
tiempo estimado y hash en bloques grandes."""

import hashlib

import pytest


@pytest.fixture()
def O(tmp_path, monkeypatch):  # noqa: N802
    pytest.importorskip("tkinter")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    import Organizador

    return Organizador


def test_no_se_hace_ocr_de_imagenes_pesadas(O, tmp_path, monkeypatch):
    organizador = O.ModernOrganizadorArchivos()
    foto = tmp_path / "IMG_0001.jpg"
    with open(foto, "wb") as handle:
        handle.truncate(O.ModernOrganizadorArchivos.MAX_RECEIPT_OCR_BYTES + 1)
    llamadas = []
    monkeypatch.setattr(organizador, "_extraer_texto_imagen", lambda ruta: llamadas.append(ruta) or "total iva nit")
    assert organizador.es_recibo(foto) is False
    assert llamadas == []


def test_las_imagenes_livianas_si_pasan_por_ocr(O, tmp_path, monkeypatch):
    organizador = O.ModernOrganizadorArchivos()
    foto = tmp_path / "IMG_0002.jpg"
    foto.write_bytes(b"x" * 1000)
    monkeypatch.setattr(organizador, "_extraer_texto_imagen", lambda ruta: "total iva nit 12/10/2026")
    assert organizador.es_recibo(foto) is True


def test_tiempo_estimado_refleja_el_ocr(O):
    gui = O.ModernOrganizadorGUI.__new__(O.ModernOrganizadorGUI)
    gui.organizador = O.ModernOrganizadorArchivos()
    fotos = [f"/x/foto{i}.jpg" for i in range(200)]
    assert gui._estimar_duracion(fotos, detectar_recibos=False) == "menos de 1 minuto"
    assert gui._estimar_duracion(fotos, detectar_recibos=True) == "unos 5 minutos"


def test_hash_en_bloques_grandes_da_el_mismo_resultado(O, tmp_path):
    archivo = tmp_path / "grande.bin"
    datos = bytes(range(256)) * 20000  # ~5 MB
    archivo.write_bytes(datos)
    assert O.ModernOrganizadorArchivos().calcular_hash_archivo(archivo) == hashlib.sha256(datos).hexdigest()
