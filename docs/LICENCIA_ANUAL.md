# Licencias anuales, renovaciones y código perdido

## Cómo funciona

- **Duración.** `meses` vale 1 (mensual) o 12 (anual). Vence en `created_at + meses * 30 + floor(meses / 12) * 5` días: 12 meses son 365 días. La app y Make usan la misma fórmula.
- **Reconocer el pago.** Los mensuales, por el identificador del enlace de Wompi. Los anuales, por el identificador del enlace y su valor exacto, que viene firmado por Wompi: `R8z8ja` $189.000, `Hdki0Q` $339.000 y `lsN7bZ` $599.000. Si cambia un precio, hay que actualizar el filtro y las fórmulas de «Proceso».
- **Renovar la misma licencia.** Se conserva `created_at` y se suman los meses pagados: no se pierden días.
- **Cambiar de licencia.** El tiempo restante se multiplica por precio anterior / precio nuevo y `created_at` queda en el futuro por ese tiempo. Sin esto, un año de Básica más un mes de Premium daría trece meses de Premium.
- **Cupos.** Se cuentan por mes calendario (`AAAA-MM`), también en la anual.
- **Código perdido.** El código sale de la referencia del primer pago, el correo y una clave que solo está en Make. La app manda `action: "recuperar"` al webhook de canje; Make vuelve a calcular el código, comprueba que su hash coincide y lo envía al correo de la compra, como mucho una vez cada 10 minutos. La respuesta es igual exista o no la compra.

## Reembolsos

La app solo consulta cerca del vencimiento, así que una anual reembolsada sigue activa en los equipos ya activados hasta esa fecha.

## Para empezar a vender

1. Hecho el 24 de diciembre de 2026: cambios en los dos escenarios de Make.
2. Hecho: los tres enlaces de Wompi con el valor exacto.
3. Agregar los enlaces a `WOMPI_SUBSCRIPTION_LINK_MAP` (`.env` y secret `FILESYNC_PRO_RUNTIME_CONFIG`).
4. Probar con `tools/probar_licencias_make.py --anual` y publicar la 3.4.0 antes de vender: las versiones anteriores cuentan 360 días y no traen «Perdí mi código».
