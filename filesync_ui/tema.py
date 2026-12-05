"""Paletas de color y utilidades visuales compartidas por toda la interfaz."""

from __future__ import annotations

import ctypes

from filesync_core.platform_compat import IS_WINDOWS, scale_font_size

# --- Paletas de color para el modo claro y el modo oscuro ---
# Un solo diccionario por tema: `configurar_estilos` y los pocos widgets
# tk "crudos" (canvas, barra de licencia, registro) leen sus colores de
# aquí, así que agregar o ajustar un color se hace en un solo lugar y se
# aplica igual en ambos temas.
TEMA_CLARO = {
    "bg_app": "#f4f6f8",
    "bg_card": "#ffffff",
    "bg_alt": "#f7fafc",
    "bg_header": "#10233b",
    "fg_header": "#ffffff",
    "text_primary": "#10233b",
    "text_secondary": "#607086",
    "text_muted": "#2f4258",
    "accent": "#0f5f8c",
    "accent_hover": "#1b789f",
    "accent_pressed": "#0b4c70",
    "accent_disabled_bg": "#8ea8b8",
    "accent_disabled_fg": "#eef4f7",
    "btn_bg": "#ffffff",
    "btn_bg_hover": "#f7fafc",
    "btn_bg_pressed": "#e8eef2",
    "btn_bg_disabled": "#dde4ea",
    "btn_fg_disabled": "#6f7c8c",
    "border": "#c6d0d8",
    "border_hover": "#a6b8c4",
    "entry_bg": "#ffffff",
    "entry_fg": "#10233b",
    "tree_bg": "#ffffff",
    "tree_fg": "#10233b",
    "tree_heading_bg": "#eef2f6",
    "log_bg": "#f8fafc",
    "log_exito": "#117a37",
    "log_error": "#b42318",
    "log_advertencia": "#b54708",
    "log_info": "#175cd3",
    "tutorial_bg": "#dff5ff",
    "tutorial_fg": "#0f5f8c",
    "scrollbar_trough": "#e7ebef",
}

TEMA_OSCURO = {
    "bg_app": "#141b23",
    "bg_card": "#1c2530",
    "bg_alt": "#212b36",
    "bg_header": "#0a121a",
    "fg_header": "#eef2f6",
    "text_primary": "#eef2f6",
    "text_secondary": "#93a3b5",
    "text_muted": "#c3ccd6",
    "accent": "#4098d7",
    "accent_hover": "#5cb1e8",
    "accent_pressed": "#2f7fb3",
    "accent_disabled_bg": "#334454",
    "accent_disabled_fg": "#6c7c8c",
    "btn_bg": "#1c2530",
    "btn_bg_hover": "#243040",
    "btn_bg_pressed": "#141b23",
    "btn_bg_disabled": "#202932",
    "btn_fg_disabled": "#5c6b7a",
    "border": "#2c3a49",
    "border_hover": "#3d4f61",
    "entry_bg": "#212b36",
    "entry_fg": "#eef2f6",
    "tree_bg": "#1c2530",
    "tree_fg": "#eef2f6",
    "tree_heading_bg": "#212b36",
    "log_bg": "#10161d",
    "log_exito": "#3ecf7e",
    "log_error": "#ff6b5e",
    "log_advertencia": "#f5a55a",
    "log_info": "#5cb1e8",
    "tutorial_bg": "#17324a",
    "tutorial_fg": "#5cb1e8",
    "scrollbar_trough": "#1a232c",
}


_fs = scale_font_size  # Tamaño de fuente ajustado a la plataforma (en Windows no cambia nada).


def aplicar_barra_titulo(ventana, oscuro):
    """En Windows 10/11 pinta la barra de título de `ventana` en oscuro o claro
    (atributo DWMWA_USE_IMMERSIVE_DARK_MODE de DWM). En otros sistemas, o si
    Windows no lo admite, no hace nada."""
    if not IS_WINDOWS:
        return
    try:
        ventana.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(ventana.winfo_id()) or ventana.winfo_id()
        valor = ctypes.c_int(1 if oscuro else 0)
        for atributo in (20, 19):  # 20 en Windows 10 20H1+ y 11; 19 en versiones anteriores.
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, atributo, ctypes.byref(valor), ctypes.sizeof(valor)
            ) == 0:
                break
    except Exception:
        pass
