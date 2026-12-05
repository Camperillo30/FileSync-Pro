/**
 * FileSync Pro — servidor de firmas RSA para licencias (Google Apps Script).
 *
 * Make sigue haciendo todo lo de antes (pago, data store, canje). Este script
 * solo FIRMA el mensaje que Make le manda, con una clave privada que nunca
 * sale de aquí. La app lleva la clave pública y comprueba la firma, así que
 * nadie puede fabricar una respuesta "válida" aunque desarme el ejecutable.
 *
 * Costo: $0. Apps Script es gratuito con una cuenta de Gmail; si se supera
 * una cuota diaria, el script devuelve un error y se detiene, nunca cobra.
 *
 * Instalación: ver docs/LICENCIAS_RSA.md. En resumen, en
 * Proyecto > Configuración > Propiedades del script crear:
 *   PRIVATE_KEY  = la clave privada PKCS#8 ("-----BEGIN PRIVATE KEY-----...")
 *   SHARED_TOKEN = una cadena larga y aleatoria que solo conocen Make y este script
 * y publicar como "Aplicación web" (Ejecutar como: yo; Acceso: cualquier usuario).
 */

/** Recibe {"token": "...", "message": "campo1|campo2|..."} y responde {"ok": true, "rsa_sig": "..."}. */
function doPost(e) {
  var props = PropertiesService.getScriptProperties();
  var respuesta;
  try {
    var body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    var token = String(body.token || "");
    var esperado = String(props.getProperty("SHARED_TOKEN") || "");
    // El token evita que cualquiera use este script para firmar lo que quiera.
    if (!esperado || esperado.length < 32 || !igualesEnTiempoConstante_(token, esperado)) {
      respuesta = { ok: false, error: "unauthorized" };
    } else {
      var mensaje = String(body.message || "");
      if (!mensaje || mensaje.length > 2000) {
        respuesta = { ok: false, error: "bad_message" };
      } else {
        var firma = Utilities.computeRsaSha256Signature(mensaje, clavePrivada_());
        respuesta = { ok: true, rsa_sig: Utilities.base64Encode(firma) };
      }
    }
  } catch (err) {
    respuesta = { ok: false, error: "server_error" };
  }
  return ContentService.createTextOutput(JSON.stringify(respuesta)).setMimeType(ContentService.MimeType.JSON);
}

/**
 * Lee PRIVATE_KEY y la deja en formato PEM válido. Al pegar la clave en
 * "Propiedades de script", los saltos de línea suelen convertirse en espacios
 * (o en el texto "\n"), y Apps Script responde "Argumento no válido: key".
 * Aquí se quitan encabezados y espacios y se vuelve a armar la clave con
 * líneas de 64 caracteres.
 */
function clavePrivada_() {
  var cruda = String(PropertiesService.getScriptProperties().getProperty("PRIVATE_KEY") || "");
  var cuerpo = cruda
    .replace(/\\n/g, "\n")
    .replace(/-----BEGIN [A-Z ]+-----/g, "")
    .replace(/-----END [A-Z ]+-----/g, "")
    .replace(/[^A-Za-z0-9+\/=]/g, "");
  if (!cuerpo) throw new Error("Falta la propiedad PRIVATE_KEY");
  var lineas = cuerpo.match(/.{1,64}/g).join("\n");
  return "-----BEGIN PRIVATE KEY-----\n" + lineas + "\n-----END PRIVATE KEY-----\n";
}

function igualesEnTiempoConstante_(a, b) {
  if (a.length !== b.length) return false;
  var diferencia = 0;
  for (var i = 0; i < a.length; i++) diferencia |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diferencia === 0;
}

/** Prueba manual desde el editor: debe registrar una firma en Base64. */
function probarFirma() {
  var firma = Utilities.computeRsaSha256Signature("prueba|filesync", clavePrivada_());
  Logger.log(Utilities.base64Encode(firma));
}
