"""Controles reutilizables de la interfaz."""

from __future__ import annotations

import tkinter as tk

class TooltipCelda:
    """Muestra el texto completo de una celda de un `ttk.Treeview` al pasar
    el mouse, cuando la columna es más angosta que su contenido. Toma los
    colores del tema activo (`paleta` es una función que devuelve el dict)."""

    def __init__(self, tree, paleta):
        self.tree = tree
        self.paleta = paleta
        self.ventana = None
        self._celda = None
        tree.bind("<Motion>", self._mover, add="+")
        tree.bind("<Leave>", lambda _e: self.ocultar(), add="+")

    def _texto_celda(self, x, y):
        fila = self.tree.identify_row(y)
        columna = self.tree.identify_column(x)
        if not fila or not columna:
            return None, ""
        try:
            indice = int(columna.lstrip("#")) - 1
            valor = str(self.tree.item(fila, "values")[indice])
            ancho = int(self.tree.column(columna, "width"))
        except (ValueError, IndexError, tk.TclError):
            return None, ""
        # Aproximación: unos 7 px por carácter en la fuente de la tabla.
        return (fila, columna), (valor if len(valor) * 7 > ancho - 8 else "")

    def _mover(self, event):
        celda, texto = self._texto_celda(event.x, event.y)
        if celda == self._celda and self.ventana is not None:
            return
        self.ocultar()
        self._celda = celda
        if not texto:
            return
        colores = self.paleta()
        self.ventana = tk.Toplevel(self.tree)
        self.ventana.wm_overrideredirect(True)
        self.ventana.wm_geometry(f"+{event.x_root + 14}+{event.y_root + 12}")
        tk.Label(
            self.ventana, text=texto, justify=tk.LEFT, wraplength=420, padx=8, pady=4,
            bg=colores["bg_card"], fg=colores["text_primary"], relief=tk.SOLID, borderwidth=1,
        ).pack()

    def ocultar(self):
        if self.ventana is not None:
            self.ventana.destroy()
            self.ventana = None
        self._celda = None
