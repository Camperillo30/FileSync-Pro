"""Prueba real del botón «Actualizar ahora» en Windows (la ejecuta GitHub Actions).

Compila una app mínima en dos versiones con el instalador de verdad (MISMO .iss), instala la 1.0.0,
le pide que se actualice con el mismo código que usa la app y comprueba que la 2.0.0 la reemplaza,
se abre sola y queda un solo programa instalado.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import time
import winreg
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
NOMBRE, ISS = "FileSync Pro", RAIZ / "installer" / "FileSyncPro.iss"
TRABAJO = RAIZ / "build_actualizacion"
REGISTRO = TRABAJO / "registro.txt"
INSTALADA = Path(os.environ["LOCALAPPDATA"]) / "Programs" / NOMBRE / f"{NOMBRE}.exe"

APP = """
import os, sys, time, tkinter
from pathlib import Path
from filesync_core import actualizador as act
tkinter.Tk().destroy()
with open({registro!r}, "a") as f:
    f.write("{version} " + str(act.puede_actualizarse()) + "\\n")
if len(sys.argv) == 3:
    act.lanzar_instalador(Path(sys.argv[1]), sys.argv[2])
    time.sleep(3)
"""


def compilar(version):
    fuente = TRABAJO / f"app_{version}.py"
    fuente.write_text(APP.format(registro=str(REGISTRO), version=version), encoding="utf-8")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed", "--name", NOMBRE,
                    "--paths", str(RAIZ), "--distpath", str(RAIZ / "dist"), "--workpath", str(TRABAJO / version),
                    "--specpath", str(TRABAJO), str(fuente)], check=True)
    iscc = shutil.which("ISCC") or next(
        str(p) for base in ("ProgramFiles(x86)", "ProgramFiles")
        for p in Path(os.environ[base]).glob("Inno Setup */ISCC.exe"))
    subprocess.run([iscc, "/Q", f"/DAppVersion={version}", f"/O{TRABAJO}", f"/Fsetup-{version}", str(ISS)], check=True)
    return TRABAJO / f"setup-{version}.exe"


def instalados():
    base = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    versiones = []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as clave:
        for i in range(winreg.QueryInfoKey(clave)[0]):
            with winreg.OpenKey(clave, winreg.EnumKey(clave, i)) as sub:
                try:
                    if winreg.QueryValueEx(sub, "DisplayName")[0].startswith(NOMBRE):
                        versiones.append(winreg.QueryValueEx(sub, "DisplayVersion")[0])
                except OSError:
                    continue
    return versiones


def esperar(condicion, que, segundos=120):
    limite = time.monotonic() + segundos
    while not condicion():
        if time.monotonic() > limite:
            registro = REGISTRO.read_text() if REGISTRO.exists() else "(vacío)"
            raise SystemExit(f"FALLO: {que}. Instalados: {instalados()}. Registro:\n{registro}")
        time.sleep(1)


def main():
    shutil.rmtree(TRABAJO, ignore_errors=True)
    TRABAJO.mkdir()
    v1, v2 = compilar("1.0.0"), compilar("2.0.0")
    subprocess.run([str(v1), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True)
    assert instalados() == ["1.0.0"], instalados()
    time.sleep(3)
    assert not REGISTRO.exists(), "Una instalación silenciosa normal no debe abrir la app"
    sha = hashlib.sha256(v2.read_bytes()).hexdigest()
    subprocess.Popen([str(INSTALADA), str(v2), sha])
    esperar(lambda: REGISTRO.exists() and "2.0.0" in REGISTRO.read_text(), "la versión nueva no se abrió sola")
    esperar(lambda: instalados() == ["2.0.0"], "no quedó una sola versión instalada")
    time.sleep(5)
    assert REGISTRO.read_text().split() == ["1.0.0", "True", "2.0.0", "True"], REGISTRO.read_text()
    print("Actualización de 1.0.0 a 2.0.0: OK")


if __name__ == "__main__":
    main()
