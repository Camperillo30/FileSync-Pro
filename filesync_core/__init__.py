"""Core services shared by the FileSync Pro desktop application.

Paquete con la lógica "de bajo nivel" reutilizable por la app de escritorio
(Organizador.py), separada para poder probarla sin abrir ninguna ventana:

- `safety.py`: operaciones seguras de archivos (validación de rutas, escritura
  atómica, cuarentena de duplicados y su purga, borrado seguro).
- `platform_compat.py`: todo lo que cambia entre Windows y macOS (tipografías,
  carpeta de datos, recorrido de carpetas, identificador del equipo, Tesseract).
- `organizador.py`: reglas de organización (categorías, fechas, recibos, reglas propias).
- `extractor_facturas.py` y `facturas.py`: lectura de facturas (OCR, PDF, XML DIAN),
  NIT y exportación segura a CSV/Excel.
- `journal.py` y `recuperacion.py`: diario de cada organización, reanudar, deshacer e historial.
- `licencias.py`: licencia local, demo, modo desarrollador y canje de códigos con Make.
- `rsa_verify.py`: verificación de firmas RSA de licencias, sin dependencias.
- `almacenamiento.py`: carpeta de datos de la app y registro.
"""
