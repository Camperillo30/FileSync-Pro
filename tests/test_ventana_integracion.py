"""Pruebas de integración con la ventana REAL de la app (Tkinter).

Abren `ModernOrganizadorGUI` completa (en CI y en Linux bajo una pantalla
virtual, Xvfb), hacen clic por código en los mismos métodos que los botones y
esperan a que los hilos terminen. Los diálogos se reemplazan por respuestas
automáticas para que nada quede esperando a una persona.

Cubren: arranque de la app, escaneo en segundo plano (B10), organización
completa con su hilo y la cola hacia la ventana (B16), detección de recibos
apagada por defecto (B11), deshacer en segundo plano (B15), exportación de
facturas (B8) y la protección de carpetas al elegir el origen (B1).
"""

import gc
import os
import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")


def _hay_pantalla():
    try:
        raiz = tk.Tk()
        raiz.destroy()
        return True
    except tk.TclError:
        return False


pytestmark = pytest.mark.skipif(not _hay_pantalla(), reason="Se necesita una pantalla (o Xvfb) para abrir la ventana")


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    # En macOS los datos van a ~/Library/Application Support (no usa APPDATA):
    # sin esto, el historial y la licencia se compartían entre pruebas.
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FILESYNC_PRO_UPDATE_CHECK", "0")  # las pruebas no consultan GitHub
    import Organizador as O

    dialogos = []
    respuestas = {"askyesno": True}

    def registrar(tipo):
        def _f(*args, **kwargs):
            dialogos.append((tipo, args, kwargs))
            return respuestas.get(tipo)

        return _f

    for nombre in ("showinfo", "showwarning", "showerror", "askyesno", "askstring"):
        monkeypatch.setattr(O.DialogosTema, nombre, registrar(nombre))
    monkeypatch.setattr(O.LicenseManager, "is_developer_access_enabled", lambda self: True)
    for metodo in ("_mostrar_avisos_licencia", "_ofrecer_reanudar_proceso", "_purgar_cuarentena_automatica"):
        monkeypatch.setattr(O.ModernOrganizadorGUI, metodo, lambda self: None)
    ventana = O.ModernOrganizadorGUI()
    ventana.dialogos = dialogos
    ventana.respuestas = respuestas
    ventana.O = O
    yield ventana
    ventana.destroy()
    # Las variables de Tkinter deben liberarse en el hilo principal: si el
    # recolector lo hace dentro de un hilo de trabajo de la PRÓXIMA prueba,
    # Tcl protesta ("main thread is not in main loop") y la prueba puede colgarse.
    gc.collect()


def _esperar(app, condicion, segundos=60):
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        app.update()
        if condicion():
            return True
        time.sleep(0.02)
    return False


def test_la_app_arranca_con_recibos_apagados(app):
    assert app.winfo_exists()
    assert app.detectar_recibos.get() is False
    assert app._cola_ui is not None


def test_organizacion_completa_desde_la_ventana(app, tmp_path):
    origen, destino = tmp_path / "Descargas", tmp_path / "Ordenado"
    origen.mkdir()
    contenidos = {"informe.pdf": "pdf", "foto.jpg": "jpg!", "cancion.mp3": "mp3..", "copia.pdf": "pdf"}
    for nombre, contenido in contenidos.items():
        (origen / nombre).write_text(contenido)
    app.directorio_origen.set(str(origen))
    app.directorio_destino.set(str(destino))
    app.organizar_por_fecha.set(False)
    app.iniciar_organizacion()
    # El escaneo no bloquea: la llamada vuelve antes de tener la lista.
    assert app._escaneo_en_curso
    terminado = _esperar(
        app,
        lambda: not app._escaneo_en_curso
        and not app._run_in_progress
        and app.organizador.estadisticas["procesados"] == 3,
    )
    registro = app.texto_log.get("1.0", "end")
    assert terminado, f"estadísticas={app.organizador.estadisticas} diálogos={app.dialogos} registro={registro[-1500:]}"
    confirmacion = [d for d in app.dialogos if d[0] == "askyesno"][0]
    assert "Tiempo estimado" in confirmacion[1][1] and "Modo: MOVER" in confirmacion[1][1]
    assert not any(origen.iterdir()) or all(p.is_dir() for p in origen.iterdir())
    assert app.organizador.estadisticas["duplicados"] == 1  # copia.pdf tiene el mismo contenido

    # Deshacer desde el historial devuelve todo, también en segundo plano.
    resumen = app.process_recovery.list_history()[0]
    app._deshacer_corrida(resumen, app.process_recovery.get_history_entries(resumen["run_id"]))
    assert _esperar(app, lambda: (origen / "informe.pdf").exists() and (origen / "cancion.mp3").exists())
    assert _esperar(app, lambda: app.process_recovery.list_history()[0].get("deshecho"))


def test_analizar_directorio_en_segundo_plano(app, tmp_path):
    carpeta = tmp_path / "origen"
    carpeta.mkdir()
    for i in range(5):
        (carpeta / f"f{i}.txt").write_text("1")
    app.directorio_origen.set(str(carpeta))
    app.analizar_directorio()
    assert app._escaneo_en_curso
    assert _esperar(app, lambda: not app._escaneo_en_curso)
    assert app.estadisticas["total"].get() == "5"


def test_elegir_la_carpeta_de_usuario_como_origen_se_rechaza(app, monkeypatch):
    monkeypatch.setattr(app.O.filedialog, "askdirectory", lambda **_: str(Path.home()))
    app.seleccionar_origen()
    assert app.directorio_origen.get() == ""
    assert app.dialogos[-1][0] == "showwarning"


def test_exportar_facturas_desde_la_ventana(app, tmp_path, monkeypatch):
    app._agregar_factura_extraida({"archivo": "a.pdf", "proveedor": "=1+1", "total": "1,000.00", "estado": "ok"})
    salida = tmp_path / "facturas.csv"
    monkeypatch.setattr(app.O.filedialog, "asksaveasfilename", lambda **_: str(salida))
    app.exportar_facturas_csv()
    assert "'=1+1" in salida.read_text(encoding="utf-8-sig")
    app._guardar_edicion_factura("0", {"proveedor": "Proveedor real"})
    assert app.invoice_results[0]["estado"] == "revisada"
    assert app.invoice_tree.item("0", "values")[1] == "Proveedor real"


def test_un_hilo_no_toca_la_ventana_directamente(app):
    vistos = []
    hilo_ventana = __import__("threading").get_ident()

    def en_ventana():
        vistos.append(__import__("threading").get_ident())

    app._en_segundo_plano(lambda: 1, lambda _r: en_ventana())
    assert _esperar(app, lambda: vistos)
    assert vistos == [hilo_ventana]
    assert os.getpid()  # la app sigue viva


# --- Funciones nuevas (M6) -------------------------------------------------------------
def test_vista_previa_no_mueve_nada(app, tmp_path):
    origen = tmp_path / "origen"
    origen.mkdir()
    (origen / "extracto_banco.pdf").write_text("1")
    (origen / "foto.jpg").write_text("22")
    app._guardar_reglas([{"contiene": "extracto", "carpeta": "Bancos"}])
    app.directorio_origen.set(str(origen))
    app.directorio_destino.set(str(origen))
    app.organizar_por_fecha.set(False)
    app.vista_previa()
    assert _esperar(app, lambda: app.__dict__.get("_ventana_vista_previa") is not None)
    tabla = [w for w in app._ventana_vista_previa.winfo_children()[0].winfo_children() if w.winfo_class() == "TFrame"][0]
    arbol = [w for w in tabla.winfo_children() if w.winfo_class() == "Treeview"][0]
    filas = {arbol.item(i, "values")[0]: arbol.item(i, "values")[1] for i in arbol.get_children()}
    assert filas == {"extracto_banco.pdf": "Bancos", "foto.jpg": "Imagenes"}
    assert sorted(p.name for p in origen.iterdir()) == ["extracto_banco.pdf", "foto.jpg"]


def test_reglas_propias_se_guardan_y_se_aplican(app, tmp_path):
    app._guardar_reglas([{"contiene": "Nómina", "carpeta": "Recursos Humanos"}, {"contiene": "x", "carpeta": "../fuera"}])
    app._reglas = []
    app._cargar_reglas()
    assert app.organizador.reglas_usuario == [("nomina", "Recursos Humanos")]
    origen, destino = tmp_path / "o", tmp_path / "d"
    origen.mkdir()
    (origen / "NOMINA_octubre.xlsx").write_text("n")
    app.directorio_origen.set(str(origen))
    app.directorio_destino.set(str(destino))
    app.organizar_por_fecha.set(False)
    app.iniciar_organizacion()
    assert _esperar(app, lambda: (destino / "Recursos Humanos" / "NOMINA_octubre.xlsx").exists())


def test_historial_se_abre_con_las_organizaciones(app, tmp_path):
    origen, destino = tmp_path / "o", tmp_path / "d"
    origen.mkdir()
    (origen / "a.txt").write_text("a")
    app.directorio_origen.set(str(origen))
    app.directorio_destino.set(str(destino))
    app.iniciar_organizacion()
    assert _esperar(app, lambda: app.process_recovery.list_history())
    app.mostrar_historial()
    ventanas = [w for w in app.winfo_children() if w.winfo_class() == "Toplevel"]
    arboles = [w for w in ventanas[-1].winfo_children()[0].winfo_children() if w.winfo_class() == "Treeview"]
    assert len(arboles[0].get_children()) == 1


def test_vigilancia_organiza_archivos_listos_y_omite_descargas(app, tmp_path, monkeypatch):
    origen, destino = tmp_path / "Descargas", tmp_path / "Ordenado"
    origen.mkdir()
    (origen / "listo.pdf").write_text("1")
    (origen / "bajando.pdf.crdownload").write_text("2")
    viejo = time.time() - 600
    os.utime(origen / "listo.pdf", (viejo, viejo))
    os.utime(origen / "bajando.pdf.crdownload", (viejo, viejo))
    (origen / "recien.pdf").write_text("3")  # todavía puede estar descargándose
    app.directorio_origen.set(str(origen))
    app.directorio_destino.set(str(destino))
    app.organizar_por_fecha.set(False)
    app.alternar_vigilancia()
    assert app._vigilancia_activa
    assert _esperar(app, lambda: (destino / "Documentos" / "listo.pdf").exists())
    assert (origen / "recien.pdf").exists() and (origen / "bajando.pdf.crdownload").exists()
    app.alternar_vigilancia()
    assert not app._vigilancia_activa


def test_aviso_de_version_nueva(app, monkeypatch):
    import io
    import json as _json

    monkeypatch.setenv("FILESYNC_PRO_UPDATE_CHECK", "1")
    # Solo cuenta la versión normal: las de prueba (prerelease o con guion) y los borradores no se anuncian.
    respuesta = _json.dumps([{"tag_name": "v9.0.0", "prerelease": False, "draft": False},
                             {"tag_name": "v10.0.0", "prerelease": True, "draft": False},
                             {"tag_name": "v11.0.0-dev", "prerelease": False, "draft": False},
                             {"tag_name": "v99.0.0", "draft": True}]).encode()

    class Respuesta(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(app.O.request, "urlopen", lambda req, timeout: Respuesta(respuesta))
    abiertos = []
    monkeypatch.setattr(app.O.webbrowser, "open", lambda url: abiertos.append(url))
    app._buscar_actualizacion(forzar=True)
    assert _esperar(app, lambda: app.__dict__.get("_version_nueva") == "v9.0.0")
    # El aviso trae un enlace que se puede pulsar y lleva a la página web (sección de descargas).
    etiqueta = next(t for t in app.texto_log.tag_names() if t.startswith("enlace") and t != "enlace")
    inicio, fin = app.texto_log.tag_ranges(etiqueta)[:2]
    assert "página de FileSync Pro" in app.texto_log.get(inicio, fin)
    app.texto_log.see(inicio)
    app.update()
    x, y, ancho, alto = app.texto_log.bbox(inicio)
    app.texto_log.event_generate("<Motion>", x=x + 2, y=y + alto // 2)
    app.texto_log.event_generate("<Button-1>", x=x + 2, y=y + alto // 2)
    app.update()
    assert abiertos == [app.O.WEB_DESCARGAS_URL]
    assert app.O.WEB_DESCARGAS_URL.endswith("#demo")


def test_aviso_de_version_sin_internet_no_falla(app, monkeypatch):
    monkeypatch.setenv("FILESYNC_PRO_UPDATE_CHECK", "1")

    def sin_red(*a, **k):
        raise OSError("sin conexión")

    monkeypatch.setattr(app.O.request, "urlopen", sin_red)
    app._buscar_actualizacion(forzar=True)
    for _ in range(20):
        app.update()
        time.sleep(0.02)
    assert app.__dict__.get("_version_nueva") is None


# --- Compra mensual/anual y código perdido ---

LINKS = {f"{plan}{sufijo}": f"https://pago.example/{plan}{sufijo}"
         for plan in ("basica", "pro", "premium") for sufijo in ("", "_anual")}


def _textos(widget):
    """Todos los textos visibles de un diálogo."""
    salida = []
    for hijo in widget.winfo_children():
        try:
            salida.append(str(hijo.cget("text")))
        except tk.TclError:
            pass
        salida += _textos(hijo)
    return salida


def _boton(widget, texto):
    for hijo in widget.winfo_children():
        if hijo.winfo_class() in ("TButton", "TRadiobutton") and str(hijo.cget("text")) == texto:
            return hijo
        encontrado = _boton(hijo, texto)
        if encontrado is not None:
            return encontrado
    return None


def _con_dialogo(ventana, monkeypatch, accion):
    """Ejecuta `accion(diálogo)` cuando la ventana se queda esperando un diálogo."""
    def esperar(dialogo):
        accion(dialogo)
        if dialogo.winfo_exists():
            dialogo.destroy()

    monkeypatch.setattr(ventana, "wait_window", esperar)


def test_selector_mensual_anual(app, monkeypatch):
    import Organizador as O

    ventana = app
    monkeypatch.setattr(O, "SUBSCRIPTION_LINK_MAP", LINKS)
    vistos = {}

    def accion(dialogo):
        vistos["mensual"] = " ".join(_textos(dialogo))
        _boton(dialogo, "Licencia Pro — Mensual").invoke()
        _boton(dialogo, "Anual").invoke()
        vistos["anual"] = " ".join(_textos(dialogo))
        _boton(dialogo, "Continuar").invoke()

    _con_dialogo(ventana, monkeypatch, accion)
    assert ventana._elegir_plan(ventana._sort_plan_codes(LINKS), "basica") == "pro_anual"
    assert "$33.900 COP/mes" in vistos["mensual"] and "/año" not in vistos["mensual"]
    assert "$339.000 COP/año (equivale a $28.250 COP/mes)" in vistos["anual"]
    assert "gratis" not in vistos["anual"].lower()


def test_sin_links_anuales_no_aparece_el_selector(app, monkeypatch):
    import Organizador as O

    ventana = app
    mensuales = {k: v for k, v in LINKS.items() if not k.endswith("_anual")}
    monkeypatch.setattr(O, "SUBSCRIPTION_LINK_MAP", mensuales)
    vistos = []

    def accion(dialogo):
        vistos.extend(_textos(dialogo))
        _boton(dialogo, "Continuar").invoke()

    _con_dialogo(ventana, monkeypatch, accion)
    assert ventana._elegir_plan(ventana._sort_plan_codes(mensuales), "basica") == "basica"
    assert "Forma de pago:" not in vistos and not any("/año" in t for t in vistos)


def test_perdi_mi_codigo_lo_pide_y_vuelve_al_dialogo(app, monkeypatch):
    import Organizador as O

    ventana = app
    respuestas = iter([O.DialogosTema.ACCION_EXTRA, None])
    pedidos = []
    monkeypatch.setattr(O.DialogosTema, "askstring", lambda *a, **k: next(respuestas))
    monkeypatch.setattr(ventana.api_client, "request_code_recovery", pedidos.append)
    ventana._verificar_suscripcion_pendiente("cliente@example.com", "")
    assert pedidos == ["cliente@example.com"]
    assert next(respuestas, "fin") == "fin"


# --- «Actualizar ahora» ---


def _con_version_nueva(app, monkeypatch, tmp_path):
    act = app.O.actualizador
    inst = act.Instalador("9.0.0", "https://example.invalid", "0" * 64, 10)
    monkeypatch.setattr(act, "buscar_instalador", lambda *a: inst)
    monkeypatch.setattr(act, "descargar", lambda i, nombre, avance: (avance(50), tmp_path / nombre)[1])
    lanzados = []
    monkeypatch.setattr(act, "lanzar_instalador", lambda ruta, sha: lanzados.append((ruta, sha)))
    cerrada = []
    monkeypatch.setattr(app, "destroy", lambda: cerrada.append(True))
    app._mostrar_barra_version("v9.0.0")
    app.update()
    assert app._barra_version.winfo_ismapped()
    return inst, lanzados, cerrada


def test_actualizar_ahora_descarga_instala_y_cierra(app, monkeypatch, tmp_path):
    inst, lanzados, cerrada = _con_version_nueva(app, monkeypatch, tmp_path)
    app._btn_actualizar.invoke()
    assert _esperar(app, lambda: bool(cerrada))
    assert lanzados == [(tmp_path / "FileSync-Pro-Setup.exe", inst.sha256)]
    monkeypatch.undo()


def test_actualizar_no_cierra_con_una_organizacion_en_curso(app, monkeypatch, tmp_path):
    _inst, lanzados, cerrada = _con_version_nueva(app, monkeypatch, tmp_path)
    app._run_in_progress = True
    app._btn_actualizar.invoke()
    assert _esperar(app, lambda: any(d[0] == "showinfo" for d in app.dialogos))
    assert not lanzados and not cerrada
    app._run_in_progress = False
    app._btn_actualizar.invoke()  # ya descargada: ahora sí instala
    assert lanzados and cerrada
    monkeypatch.undo()


def test_si_la_actualizacion_falla_la_app_sigue_abierta(app, monkeypatch, tmp_path):
    _inst, lanzados, cerrada = _con_version_nueva(app, monkeypatch, tmp_path)
    abiertos = []
    monkeypatch.setattr(app.O.webbrowser, "open", abiertos.append)

    def sin_red(*a):
        raise OSError("sin conexión")

    monkeypatch.setattr(app.O.actualizador, "buscar_instalador", sin_red)
    app._btn_actualizar.invoke()
    assert _esperar(app, lambda: bool(abiertos))
    assert not lanzados and not cerrada and not app._btn_actualizar.instate(["disabled"])
    monkeypatch.undo()
