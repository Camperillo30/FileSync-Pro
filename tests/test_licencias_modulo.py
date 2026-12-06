"""El módulo de licencias se separó de Organizador.py (filesync_core/licencias.py).

Estas pruebas cuidan lo delicado de esa separación: Organizador lo importa después
de cargar el .env, así que el modo desarrollador y la simulación de cliente deben
seguir leyéndose del entorno, y las clases deben ser las mismas en los dos lugares.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("tkinter")
RAIZ = Path(__file__).resolve().parents[1]


def _acceso_dev(tmp_path, **entorno):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FILESYNC_PRO_")}
    # Valores explícitos: así el .env del desarrollador (que Organizador también lee) no cambia el resultado.
    env.update({"APPDATA": str(tmp_path), "HOME": str(tmp_path), "FILESYNC_PRO_UPDATE_CHECK": "0",
                "FILESYNC_PRO_DEV_MODE": "0", "FILESYNC_PRO_DEV_HOSTNAMES": "", "FILESYNC_PRO_SIMULATE_CUSTOMER": "0",
                **entorno})
    codigo = (
        "import sys; sys.path.insert(0, sys.argv[1]); import Organizador as O; "
        "print(O.LicenseManager().is_developer_access_enabled())"
    )
    salida = subprocess.run(
        [sys.executable, "-c", codigo, str(RAIZ)], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=120, check=True,
    )
    return salida.stdout.strip().splitlines()[-1]


def test_organizador_reexporta_las_mismas_clases():
    import Organizador as O
    from filesync_core import licencias

    assert O.LicenseManager is licencias.LicenseManager
    assert O.MakeCodeLicenseClient is licencias.MakeCodeLicenseClient
    assert O.LicensingError is licencias.LicensingError
    assert O.DEMO_ARCHIVOS == licencias.DEMO_ARCHIVOS


def test_el_modo_desarrollador_se_sigue_leyendo_del_entorno(tmp_path):
    assert _acceso_dev(tmp_path) == "False"
    assert _acceso_dev(tmp_path, FILESYNC_PRO_DEV_MODE="1") == "True"
    assert _acceso_dev(tmp_path, FILESYNC_PRO_DEV_MODE="1", FILESYNC_PRO_SIMULATE_CUSTOMER="1") == "False"
