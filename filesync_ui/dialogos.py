"""Ventanas de aviso y pregunta con la paleta de la app (en español)."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from filesync_core.almacenamiento import APP_NAME
from filesync_core.platform_compat import FONT_UI

from .tema import TEMA_CLARO, TEMA_OSCURO, _fs, aplicar_barra_titulo

class DialogosTema:
    """Cuadros de diálogo modales con la paleta de la app, en español.

    La ventana principal registra en `paleta` una función que devuelve el
    diccionario de colores activo (`TEMA_CLARO` o `TEMA_OSCURO`); si no hay
    ninguna registrada se usa el tema claro."""

    paleta = None  # Función sin argumentos que devuelve la paleta activa.

    # Ícono de cada tipo de aviso: (símbolo, clave de color en la paleta).
    _ICONOS = {
        "info": ("i", "accent"),
        "warning": ("!", "log_advertencia"),
        "error": ("✕", "log_error"),
        "question": ("?", "accent"),
    }

    @classmethod
    def _colores(cls):
        try:
            return cls.paleta() if cls.paleta else TEMA_CLARO
        except Exception:
            return TEMA_CLARO

    @classmethod
    def _crear_ventana(cls, title, parent):
        parent = parent or tk._default_root
        paleta = cls._colores()
        dialog = tk.Toplevel(parent)
        dialog.withdraw()
        dialog.title(title or APP_NAME)
        dialog.configure(bg=paleta["bg_app"])
        dialog.resizable(False, False)
        if parent is not None and parent.winfo_viewable():
            dialog.transient(parent)
        aplicar_barra_titulo(dialog, paleta is TEMA_OSCURO)
        wrapper = ttk.Frame(dialog, padding=(20, 18, 20, 16))
        wrapper.pack(fill=tk.BOTH, expand=True)
        return parent, dialog, wrapper, paleta

    @staticmethod
    def _dibujar_icono(contenedor, tipo, paleta):
        simbolo, clave = DialogosTema._ICONOS.get(tipo, DialogosTema._ICONOS["info"])
        lado = _fs(34)
        icono = tk.Canvas(
            contenedor, width=lado, height=lado, highlightthickness=0, bd=0, bg=paleta["bg_app"]
        )
        icono.create_oval(1, 1, lado - 1, lado - 1, fill=paleta[clave], outline=paleta[clave])
        icono.create_text(
            lado / 2, lado / 2, text=simbolo, fill="#ffffff", font=(FONT_UI, _fs(13), "bold")
        )
        icono.pack(side=tk.LEFT, anchor=tk.N, padx=(0, 14))

    @staticmethod
    def _mostrar_modal(parent, dialog, foco):
        dialog.update_idletasks()
        ancho, alto = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
        if parent is not None and parent.winfo_viewable():
            x = parent.winfo_rootx() + max((parent.winfo_width() - ancho) // 2, 0)
            y = parent.winfo_rooty() + max((parent.winfo_height() - alto) // 3, 0)
        else:
            x = max((dialog.winfo_screenwidth() - ancho) // 2, 0)
            y = max((dialog.winfo_screenheight() - alto) // 3, 0)
        dialog.geometry(f"+{x}+{y}")
        dialog.deiconify()
        dialog.lift()
        try:
            dialog.grab_set()
        except tk.TclError:
            pass  # Otra ventana ya tiene el foco exclusivo; el diálogo igual queda encima.
        foco.focus_set()
        dialog.wait_window()

    @classmethod
    def _aviso(cls, tipo, title, message, parent=None, botones=(("Aceptar", True),), **_ignorado):
        """Muestra un aviso con uno o varios botones y devuelve el valor del
        botón pulsado (el del último botón si se cierra con la X o Escape)."""
        parent, dialog, wrapper, paleta = cls._crear_ventana(title, parent)
        cuerpo = ttk.Frame(wrapper)
        cuerpo.pack(fill=tk.BOTH, expand=True)
        cls._dibujar_icono(cuerpo, tipo, paleta)
        ttk.Label(
            cuerpo, text=str(message or ""), wraplength=_fs(400), justify=tk.LEFT, font=(FONT_UI, _fs(10))
        ).pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        resultado = {"valor": botones[-1][1]}
        acciones = ttk.Frame(wrapper)
        acciones.pack(fill=tk.X, pady=(18, 0))

        def elegir(valor):
            resultado["valor"] = valor
            dialog.destroy()

        principal = None
        # Se empacan de derecha a izquierda: el primer botón (la acción principal) queda a la derecha.
        for i, (texto, valor) in enumerate(reversed(botones)):
            es_principal = i == len(botones) - 1
            boton = ttk.Button(
                acciones,
                text=texto,
                command=lambda v=valor: elegir(v),
                style="Primary.TButton" if es_principal else "Secondary.TButton",
            )
            boton.pack(side=tk.RIGHT, padx=(8, 0))
            if es_principal:
                principal = boton

        dialog.protocol("WM_DELETE_WINDOW", lambda: elegir(botones[-1][1]))
        dialog.bind("<Escape>", lambda _: elegir(botones[-1][1]))
        dialog.bind("<Return>", lambda _: elegir(botones[0][1]))
        cls._mostrar_modal(parent, dialog, principal)
        return resultado["valor"]

    @classmethod
    def showinfo(cls, title=None, message=None, **opciones):
        cls._aviso("info", title, message, **opciones)
        return "ok"

    @classmethod
    def showwarning(cls, title=None, message=None, **opciones):
        cls._aviso("warning", title, message, **opciones)
        return "ok"

    @classmethod
    def showerror(cls, title=None, message=None, **opciones):
        cls._aviso("error", title, message, **opciones)
        return "ok"

    @classmethod
    def askyesno(cls, title=None, message=None, icon="question", **opciones):
        """Pregunta con botones "Sí" / "No". Devuelve True o False."""
        tipo = icon if icon in cls._ICONOS else "question"
        return bool(cls._aviso(tipo, title, message, botones=(("Sí", True), ("No", False)), **opciones))

    # Lo que devuelve `askstring` si se pulsa el botón de `accion_extra`.
    ACCION_EXTRA = object()

    @classmethod
    def askstring(
        cls, title=None, prompt=None, parent=None, initialvalue="", show=None, accion_extra="", **_ignorado
    ):
        """Pide un texto con botones "Aceptar" / "Cancelar". Devuelve el texto
        escrito, o None si se cancela (igual que `simpledialog.askstring` de Tkinter).
        Con `accion_extra` agrega a la izquierda un botón con ese texto; si se pulsa,
        devuelve `DialogosTema.ACCION_EXTRA`."""
        parent, dialog, wrapper, paleta = cls._crear_ventana(title, parent)
        ttk.Label(
            wrapper, text=str(prompt or ""), wraplength=_fs(420), justify=tk.LEFT, font=(FONT_UI, _fs(10))
        ).pack(anchor=tk.W, pady=(0, 10))
        valor = tk.StringVar(value=initialvalue or "")
        entrada = ttk.Entry(wrapper, textvariable=valor, width=48, show=show or "")
        entrada.pack(fill=tk.X)

        resultado = {"texto": None}
        acciones = ttk.Frame(wrapper)
        acciones.pack(fill=tk.X, pady=(16, 0))

        def aceptar():
            resultado["texto"] = valor.get()
            dialog.destroy()

        def cancelar():
            dialog.destroy()

        def usar_accion_extra():
            resultado["texto"] = cls.ACCION_EXTRA
            dialog.destroy()

        ttk.Button(acciones, text="Cancelar", command=cancelar, style="Secondary.TButton").pack(side=tk.RIGHT)
        ttk.Button(acciones, text="Aceptar", command=aceptar, style="Primary.TButton").pack(
            side=tk.RIGHT, padx=(0, 8)
        )
        if accion_extra:
            ttk.Button(acciones, text=accion_extra, command=usar_accion_extra, style="Secondary.TButton").pack(
                side=tk.LEFT, padx=(0, 24)
            )
        dialog.protocol("WM_DELETE_WINDOW", cancelar)
        dialog.bind("<Return>", lambda _: aceptar())
        dialog.bind("<Escape>", lambda _: cancelar())
        cls._mostrar_modal(parent, dialog, entrada)
        return resultado["texto"]
