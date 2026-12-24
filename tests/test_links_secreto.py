"""El secret de GitHub debe llevar todos los links de pago (la 3.4.0 salió sin los anuales)."""

import sys
from pathlib import Path

import pytest

pytest.importorskip("tkinter")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import diagnostico_licencia as d  # noqa: E402

MENSUALES = {p: f"https://pago.example/{p}" for p in ("basica", "pro", "premium")}
ANUALES = {f"{p}_anual": f"https://pago.example/{p}a" for p in ("basica", "pro", "premium")}


def test_avisa_si_faltan_los_anuales():
    assert d.links_faltantes(MENSUALES) == ["basica_anual", "pro_anual", "premium_anual"]


def test_completo_con_o_sin_sufijo_mensual():
    assert d.links_faltantes({**MENSUALES, **ANUALES}) == []
    assert d.links_faltantes({**{f"{p}_mensual": u for p, u in MENSUALES.items()}, **ANUALES}) == []


def test_sin_links():
    assert len(d.links_faltantes(None)) == 6
