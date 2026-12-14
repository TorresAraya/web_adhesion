import base64
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import formataddr
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
import smtplib
import threading
from typing import Annotated, Any
import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
import psycopg2
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from pypdf import PdfReader

from pdf_adhesion import generar_pdf_adhesion

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("adhesion")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

_SHEETS_SYNC_LOCK = threading.Lock()
MAX_FIRMA_PDF_BYTES = 15 * 1024 * 1024

# ============================================================================
# CARGA OPCIONAL DE .env EN LOCAL (sin dependencias externas)
# ============================================================================
def _cargar_env_local(ruta: str = ".env") -> None:
    if not os.path.exists(ruta):
        return
    with open(ruta, "r", encoding="utf-8") as f:
        for linea in f:
            linea = linea.strip()
            if not linea or linea.startswith("#") or "=" not in linea:
                continue
            clave, valor = linea.split("=", 1)
            clave = clave.strip()
            valor = valor.strip().strip('"').strip("'")
            os.environ.setdefault(clave, valor)


_cargar_env_local()

# ============================================================================
# CONFIGURACIÓN (100% por variables de entorno en producción)
# ============================================================================
CARPETA_DRIVE_ID = os.getenv("CARPETA_DRIVE_ID", "1t8ex3UXH58bM5Z_RgUHpJyb765IbhkFH").strip()
TALLY_SIGNING_SECRET = os.getenv("TALLY_SIGNING_SECRET", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
GOOGLE_TOKEN_JSON = os.getenv("GOOGLE_TOKEN_JSON", "").strip()
GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "").strip()
CRON_SECRET = os.getenv("CRON_SECRET", "").strip()
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_APP_PASSWORD = os.getenv("SMTP_APP_PASSWORD", "").strip()
RESUMEN_EMAILS = os.getenv("RESUMEN_EMAILS", "").strip()
PUBLIC_BASE_URL = os.getenv(
    "PUBLIC_BASE_URL", "https://adhesion-chbc-461941631795.europe-west1.run.app"
).strip().rstrip("/")

SCOPES = ["https://www.googleapis.com/auth/drive.file"]

ISLAS_MAP = {
    "gran canaria": 1,
    "tenerife": 2,
    "lanzarote": 3,
    "fuerteventura": 4,
    "la palma": 5,
    "la gomera": 6,
    "el hierro": 7,
    "la graciosa": 8,
}

ISLAS_NOMBRES = {
    1: "Gran Canaria",
    2: "Tenerife",
    3: "Lanzarote",
    4: "Fuerteventura",
    5: "La Palma",
    6: "La Gomera",
    7: "El Hierro",
    8: "La Graciosa",
}


def conectar_bd():
    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL no está configurada. Defínela en el entorno o en el archivo local .env."
        )
    return psycopg2.connect(DATABASE_URL)


# ============================================================================
# FUNCIONES DE GOOGLE DRIVE Y GOOGLE SHEETS
# ============================================================================
def obtener_credenciales_google():
    creds = None
    if GOOGLE_TOKEN_JSON:
        info = json.loads(GOOGLE_TOKEN_JSON)
        creds = Credentials.from_authorized_user_info(info, SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(GoogleAuthRequest())
    else:
        if os.path.exists("token.json"):
            creds = Credentials.from_authorized_user_file("token.json", SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(GoogleAuthRequest())
            else:
                flow = InstalledAppFlow.from_client_secrets_file("credentials.json", SCOPES)
                creds = flow.run_local_server(port=0)
            with open("token.json", "w", encoding="utf-8") as token:
                token.write(creds.to_json())

    return creds


def obtener_servicio_drive(creds=None):
    return build(
        "drive",
        "v3",
        credentials=creds or obtener_credenciales_google(),
        cache_discovery=False,
    )


def obtener_servicio_sheets(creds=None):
    return build(
        "sheets",
        "v4",
        credentials=creds or obtener_credenciales_google(),
        cache_discovery=False,
    )


def crear_carpeta_persona(servicio, nombre_apellidos: str, dni_nie: str) -> str:
    # Limpia caracteres no válidos para nombres de carpeta
    nombre_limpio = re.sub(r'[\\/:*?"<>|]', "", nombre_apellidos).strip()
    nombre_carpeta = f"{nombre_limpio} - {dni_nie}"

    metadata = {
        "name": nombre_carpeta,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [CARPETA_DRIVE_ID],
    }
    carpeta = servicio.files().create(body=metadata, fields="id").execute()
    return carpeta.get("id")


def subir_a_drive_con_id(
    servicio, contenido: bytes, nombre_archivo: str, mime_type: str, carpeta_destino_id: str
) -> tuple[str, str]:
    metadata = {
        "name": nombre_archivo,
        "parents": [carpeta_destino_id],
    }
    media = MediaIoBaseUpload(io.BytesIO(contenido), mimetype=mime_type, resumable=True)
    archivo_subido = (
        servicio.files()
        .create(body=metadata, media_body=media, fields="id, webViewLink")
        .execute()
    )
    return archivo_subido.get("id"), archivo_subido.get("webViewLink")


def subir_a_drive(
    servicio, contenido: bytes, nombre_archivo: str, mime_type: str, carpeta_destino_id: str
) -> str:
    _, enlace = subir_a_drive_con_id(
        servicio, contenido, nombre_archivo, mime_type, carpeta_destino_id
    )
    return enlace


def eliminar_archivo_drive(servicio, file_id: str) -> None:
    if not file_id:
        return
    try:
        servicio.files().delete(fileId=file_id).execute()
        logger.info("Archivo borrador %s eliminado de Google Drive.", file_id)
    except Exception:
        logger.warning("No se pudo eliminar el archivo %s de Google Drive.", file_id, exc_info=True)


# ============================================================================
# RUTAS DE LA APLICACIÓN
# ============================================================================
@app.get("/health")
async def health_check():
    return {"estado": "ok"}


# ============================================================================
# WEBHOOK DE TALLY (POST /webhook-tally)
# ============================================================================
def verificar_firma_tally(raw_body: bytes, firma_recibida: str | None) -> bool:
    if not TALLY_SIGNING_SECRET:
        logger.error("TALLY_SIGNING_SECRET no configurado; rechazando webhook por seguridad.")
        return False
    if not firma_recibida:
        return False
    calculada = base64.b64encode(
        hmac.new(TALLY_SIGNING_SECRET.encode("utf-8"), raw_body, hashlib.sha256).digest()
    ).decode("utf-8")
    return hmac.compare_digest(calculada, firma_recibida)


def resolver_opciones_tally(field: dict[str, Any]) -> list[str]:
    """Devuelve los textos seleccionados de un campo DROPDOWN / MULTIPLE_CHOICE / CHECKBOXES."""
    valor = field.get("value")
    if not valor:
        return []
    opciones = {opt.get("id"): opt.get("text", "") for opt in (field.get("options") or [])}
    valores = valor if isinstance(valor, list) else [valor]
    textos: list[str] = []
    for item in valores:
        if isinstance(item, str) and item in opciones:
            textos.append(opciones[item])
        elif isinstance(item, str):
            textos.append(item)
    return textos


def mapear_isla(nombre_isla: str) -> int:
    clave = nombre_isla.strip().lower()
    if clave not in ISLAS_MAP:
        raise ValueError(f"Isla no reconocida: '{nombre_isla}'")
    return ISLAS_MAP[clave]


def mapear_tipo_titulacion(texto: str) -> str:
    t = texto.strip().lower()
    if "superior" in t or "logse" in t or "loe" in t:
        return "TS_LOGSE_LOE"
    if "especialista" in t or "fp ii" in t or "fp2" in t:
        return "TE_FP2"
    if "otra" in t:
        return "OTRA"
    raise ValueError(f"Tipo de titulación no reconocido: '{texto}'")


def mapear_situacion_profesional(texto: str) -> str:
    t = texto.strip().lower()
    if "cuenta ajena" in t:
        return "CUENTA_AJENA"
    if "cuenta propia" in t or "autónomo" in t or "autonomo" in t:
        return "AUTONOMO"
    if "servicio canario" in t or "administración" in t or "administracion" in t:
        return "SCS_ADMIN"
    if "otra" in t:
        return "OTRA"
    raise ValueError(f"Situación profesional no reconocida: '{texto}'")


def mapear_censo_2015(texto: str) -> str:
    t = texto.strip().lower()
    if t in ("sí", "si"):
        return "SI"
    if t == "no":
        return "NO"
    if "no lo s" in t:
        return "NO_LO_SE"
    raise ValueError(f"Valor de Censo 2015 no reconocido: '{texto}'")


def extraer_archivo_tally(field: dict[str, Any] | None) -> dict[str, Any] | None:
    if not field:
        return None
    valor = field.get("value")
    if isinstance(valor, list) and len(valor) > 0 and isinstance(valor[0], dict):
        return valor[0]
    if isinstance(valor, str) and valor.startswith("http"):
        return {"url": valor, "name": "firma.png", "mimeType": "image/png"}
    return None


def validar_es_pdf(archivo: dict[str, Any], etiqueta: str) -> None:
    nombre = (archivo.get("name") or "").lower()
    mime = (archivo.get("mimeType") or "").lower()
    if not nombre.endswith(".pdf") and mime != "application/pdf":
        raise ValueError(f"El archivo '{archivo.get('name')}' de '{etiqueta}' no es un PDF.")


def descargar_pdf_tally(url: str) -> bytes:
    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.content


def validar_documentos_capa1(
    dni_bytes: bytes, titulo_bytes: bytes | None, acred_bytes: bytes | None
) -> str:
    """Validación determinista Capa 1: detecta PDFs duplicados (SHA-256) y DNI de 1 sola página."""
    avisos: list[str] = []
    h_dni = hashlib.sha256(dni_bytes).hexdigest()
    h_tit = hashlib.sha256(titulo_bytes).hexdigest() if titulo_bytes else None
    h_acr = hashlib.sha256(acred_bytes).hexdigest() if acred_bytes else None

    if h_tit and h_tit == h_dni:
        avisos.append("Archivo DNI duplicado en Título")
    if h_acr and h_acr == h_dni:
        avisos.append("Archivo DNI duplicado en Acreditación")
    if h_tit and h_acr and h_tit == h_acr:
        avisos.append("Archivo Título duplicado en Acreditación")

    try:
        num_paginas_dni = len(PdfReader(io.BytesIO(dni_bytes)).pages)
        if num_paginas_dni < 2:
            avisos.append("DNI con solo 1 página (verificar anverso y reverso)")
    except Exception:
        logger.warning("No se pudo contar las páginas del PDF de DNI.", exc_info=True)

    return "OK" if not avisos else "REVISAR: " + " | ".join(avisos)


def registrar_error_webhook(
    submission_id: str,
    motivo: str,
    payload: dict[str, Any] | None = None,
    dni_nie: str | None = None,
    email: str | None = None,
    sincronizar_sheets: bool = True,
) -> None:
    """Guarda el error en la tabla errores_webhook para auditoría en producción."""
    conn_err = None
    cur_err = None
    try:
        conn_err = conectar_bd()
        cur_err = conn_err.cursor()
        cur_err.execute(
            """
            INSERT INTO errores_webhook (submission_id, dni_nie, email, motivo, payload_json)
            VALUES (%s, %s, %s, %s, %s::jsonb);
            """,
            (
                submission_id,
                dni_nie,
                email,
                motivo,
                json.dumps(payload, ensure_ascii=False) if payload is not None else None,
            ),
        )
        conn_err.commit()
    except Exception:
        logger.exception("No se pudo registrar el error en errores_webhook (%s)", submission_id)
    finally:
        if cur_err:
            cur_err.close()
        if conn_err:
            conn_err.close()

    if sincronizar_sheets and GOOGLE_SHEET_ID:
        try:
            sincronizar_google_sheets()
        except Exception:
            logger.warning("No se pudo sincronizar Sheets tras registrar incidencia %s", submission_id)


def procesar_envio_tally(payload: dict[str, Any]) -> None:
    submission_id = payload.get("data", {}).get("submissionId", "desconocido")
    logger.info("Iniciando procesamiento en segundo plano del envío Tally %s", submission_id)

    fields = payload.get("data", {}).get("fields") or []
    por_etiqueta: dict[str, dict[str, Any]] = {}
    islas_ejercicio_ids: set[int] = set()
    dni_limpio: str | None = None
    email_limpio: str | None = None

    for f in fields:
        label = (f.get("label") or "").strip()
        ftype = f.get("type")
        # En Tally los CHECKBOXES pueden llegar como un campo principal con lista de IDs
        # y/o subcampos individuales por opción con value=True/False.
        if ftype == "CHECKBOXES" and isinstance(f.get("value"), bool):
            if f.get("value") is True:
                # Extrae el nombre de la isla si el label es "Isla(s)... (Gran Canaria)" o el texto directo
                for nombre_isla, isla_id in ISLAS_MAP.items():
                    if nombre_isla in label.lower():
                        islas_ejercicio_ids.add(isla_id)
            continue
        if label:
            por_etiqueta[label] = f

    conn = None
    cur = None
    try:
        # 1. Extraer y normalizar datos de Apartados 1 y 2
        nombre_limpio = str(por_etiqueta["Nombre y Apellidos"]["value"]).strip()
        dni_limpio = str(por_etiqueta["DNI / NIE"]["value"]).strip().upper()
        fecha_nacimiento = str(por_etiqueta["Fecha de nacimiento"]["value"]).strip()
        domicilio = str(por_etiqueta["Domicilio (notificaciones)"]["value"]).strip()
        codigo_postal = str(por_etiqueta["Código Postal"]["value"]).strip()
        localidad = str(por_etiqueta["Localidad"]["value"]).strip()
        isla_res_txt = resolver_opciones_tally(por_etiqueta["Isla de residencia"])[0]
        id_isla_residencia = mapear_isla(isla_res_txt)
        telefono = str(por_etiqueta["Teléfono de contacto"]["value"]).strip()
        email_limpio = str(por_etiqueta["Correo electrónico"]["value"]).strip().lower()

        titulacion_txt = resolver_opciones_tally(por_etiqueta["Titulación habilitante"])[0]
        tipo_titulacion = mapear_tipo_titulacion(titulacion_txt)

        otra_tit_raw = (
            por_etiqueta.get("Especifica la titulación equivalente / homologada", {}).get("value")
        )
        otra_titulacion_detalle = (
            str(otra_tit_raw).strip() if otra_tit_raw and str(otra_tit_raw).strip() else None
        )

        centro_expedicion = str(por_etiqueta["Centro de expedición del título"]["value"]).strip()
        anio_titulo = int(por_etiqueta["Año del título"]["value"])

        situacion_txt = resolver_opciones_tally(
            por_etiqueta["Situación profesional actual en Canarias"]
        )[0]
        situacion_profesional = mapear_situacion_profesional(situacion_txt)

        det_sit_raw = por_etiqueta.get("Clínica / Centro o detalle", {}).get("value")
        detalle_situacion = (
            str(det_sit_raw).strip() if det_sit_raw and str(det_sit_raw).strip() else None
        )
        if situacion_profesional == "OTRA" and "Especifica la otra situación profesional" in por_etiqueta:
            otra_sit_opts = resolver_opciones_tally(
                por_etiqueta["Especifica la otra situación profesional"]
            )
            if otra_sit_opts:
                detalle_situacion = otra_sit_opts[0].strip()

        censo_txt = resolver_opciones_tally(
            por_etiqueta["¿Constaba inscrito/a en el Censo Definitivo de 2015?"]
        )[0]
        inscrito_censo_2015 = mapear_censo_2015(censo_txt)

        if "Isla(s) donde ejerce habitualmente" in por_etiqueta:
            for nombre_isla in resolver_opciones_tally(
                por_etiqueta["Isla(s) donde ejerce habitualmente"]
            ):
                islas_ejercicio_ids.add(mapear_isla(nombre_isla))

        if not islas_ejercicio_ids:
            raise ValueError("No se seleccionó ninguna isla de ejercicio habitual.")

        # 2. Extraer y validar archivos PDF (antes de tocar Drive)
        archivo_dni = extraer_archivo_tally(por_etiqueta.get("Copia del DNI / NIE en vigor"))
        archivo_titulo = extraer_archivo_tally(
            por_etiqueta.get("Copia del Título Oficial de Higienista Bucodental")
        )
        archivo_acreditacion = extraer_archivo_tally(
            por_etiqueta.get("Documento acreditativo del ejercicio profesional")
        )

        if not archivo_dni:
            raise ValueError("Falta el archivo obligatorio de DNI / NIE.")
        if not archivo_titulo and not archivo_acreditacion:
            raise ValueError("Debe adjuntarse el Título Oficial o el Documento acreditativo.")

        validar_es_pdf(archivo_dni, "DNI / NIE")
        if archivo_titulo:
            validar_es_pdf(archivo_titulo, "Título Oficial")
        if archivo_acreditacion:
            validar_es_pdf(archivo_acreditacion, "Documento acreditativo")

        # 3. Comprobar idempotencia (reintento de Tally) y duplicados en PostgreSQL ANTES de subir a Drive
        conn = conectar_bd()
        cur = conn.cursor()
        if submission_id and submission_id != "desconocido":
            cur.execute(
                "SELECT 1 FROM profesional WHERE tally_submission_id = %s;",
                (submission_id,),
            )
            if cur.fetchone():
                logger.info(
                    "Reintento idempotente de Tally %s ya procesado anteriormente; ignorado sin error.",
                    submission_id,
                )
                return

        cur.execute(
            "SELECT 1 FROM profesional WHERE dni_nie = %s OR email = %s;",
            (dni_limpio, email_limpio),
        )
        if cur.fetchone():
            motivo = f"Duplicado: DNI ({dni_limpio}) o email ({email_limpio}) ya registrado."
            logger.warning("Envío Tally %s ignorado: %s", submission_id, motivo)
            registrar_error_webhook(
                submission_id=submission_id,
                motivo=motivo,
                payload=payload,
                dni_nie=dni_limpio,
                email=email_limpio,
            )
            return

        # 4. Fase A (en paralelo): crear subcarpeta en Drive, descargar archivos de Tally y generar PDF oficial
        creds_google = obtener_credenciales_google()
        archivo_firma = extraer_archivo_tally(
            por_etiqueta.get("Firma del/de la profesional interesado/a")
        )
        lugar_firma_raw = por_etiqueta.get("Lugar de firma (municipio / localidad)", {}).get("value")
        fecha_firma_raw = por_etiqueta.get("Fecha de firma", {}).get("value")
        datos_pdf = {
            "nombre_apellidos": nombre_limpio,
            "dni_nie": dni_limpio,
            "fecha_nacimiento": fecha_nacimiento,
            "domicilio_notificaciones": domicilio,
            "codigo_postal": codigo_postal,
            "localidad": localidad,
            "isla_residencia": ISLAS_NOMBRES.get(id_isla_residencia, isla_res_txt),
            "telefono": telefono,
            "email": email_limpio,
            "tipo_titulacion": tipo_titulacion,
            "otra_titulacion_detalle": otra_titulacion_detalle,
            "centro_expedicion": centro_expedicion,
            "anio_titulo": anio_titulo,
            "situacion_profesional": situacion_profesional,
            "detalle_situacion": detalle_situacion,
            "islas_ejercicio": ", ".join(
                ISLAS_NOMBRES[i] for i in sorted(islas_ejercicio_ids) if i in ISLAS_NOMBRES
            ),
            "inscrito_censo_2015": inscrito_censo_2015,
            "tiene_titulo": bool(archivo_titulo),
            "tiene_acreditacion": bool(archivo_acreditacion),
            "lugar_firma": str(lugar_firma_raw).strip() if lugar_firma_raw else localidad,
            "fecha_firma": str(fecha_firma_raw).strip() if fecha_firma_raw else None,
        }

        def _crear_subcarpeta() -> str:
            return crear_carpeta_persona(
                obtener_servicio_drive(creds_google), nombre_limpio, dni_limpio
            )

        def _descargar_firma_opcional() -> bytes | None:
            if not (archivo_firma and archivo_firma.get("url")):
                return None
            try:
                return descargar_pdf_tally(archivo_firma["url"])
            except Exception:
                logger.exception("No se pudo descargar la firma dibujada del envío %s", submission_id)
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            f_carpeta = pool.submit(_crear_subcarpeta)
            f_dni = pool.submit(descargar_pdf_tally, archivo_dni["url"])
            f_titulo = (
                pool.submit(descargar_pdf_tally, archivo_titulo["url"]) if archivo_titulo else None
            )
            f_acred = (
                pool.submit(descargar_pdf_tally, archivo_acreditacion["url"])
                if archivo_acreditacion
                else None
            )
            f_firma = pool.submit(_descargar_firma_opcional)
            f_pdf_oficial = pool.submit(generar_pdf_adhesion, datos_pdf)

            subcarpeta_id = f_carpeta.result()
            dni_bytes = f_dni.result()
            titulo_bytes = f_titulo.result() if f_titulo else None
            acred_bytes = f_acred.result() if f_acred else None
            firma_bytes = f_firma.result()
            pdf_adhesion_bytes = None
            error_pdf_gen = None
            try:
                pdf_adhesion_bytes = f_pdf_oficial.result()
            except Exception as e_gen:
                error_pdf_gen = e_gen
                logger.exception(
                    "Error generando el PDF de adhesión para el envío %s", submission_id
                )

        # Fase B (en paralelo): subir todos los archivos a la subcarpeta en Google Drive
        def _subir_con_id_hilo(contenido: bytes, nombre_archivo: str, mime_type: str) -> tuple[str, str]:
            return subir_a_drive_con_id(
                obtener_servicio_drive(creds_google),
                contenido,
                nombre_archivo,
                mime_type,
                subcarpeta_id,
            )

        def _subir_firma_hilo(contenido: bytes, mime_type: str) -> str | None:
            try:
                _, enlace = _subir_con_id_hilo(contenido, f"FIRMA_{dni_limpio}.png", mime_type)
                return enlace
            except Exception:
                logger.exception("No se pudo subir la firma dibujada del envío %s", submission_id)
                return None

        titulo_nombre = (
            (archivo_titulo.get("name") or f"TITULO_{dni_limpio}.pdf") if archivo_titulo else None
        )
        acred_nombre = (
            (archivo_acreditacion.get("name") or f"ACREDITACION_{dni_limpio}.pdf")
            if archivo_acreditacion
            else None
        )

        with ThreadPoolExecutor(max_workers=5) as pool:
            u_dni = pool.submit(
                _subir_con_id_hilo, dni_bytes, f"DNI_{dni_limpio}.pdf", "application/pdf"
            )
            u_titulo = (
                pool.submit(
                    _subir_con_id_hilo,
                    titulo_bytes,
                    f"TITULO_{dni_limpio}.pdf",
                    "application/pdf",
                )
                if titulo_bytes is not None
                else None
            )
            u_acred = (
                pool.submit(
                    _subir_con_id_hilo,
                    acred_bytes,
                    f"ACREDITACION_{dni_limpio}.pdf",
                    "application/pdf",
                )
                if acred_bytes is not None
                else None
            )
            u_firma = (
                pool.submit(
                    _subir_firma_hilo,
                    firma_bytes,
                    (archivo_firma.get("mimeType") or "image/png") if archivo_firma else "image/png",
                )
                if firma_bytes is not None
                else None
            )
            u_pendiente = (
                pool.submit(
                    _subir_con_id_hilo,
                    pdf_adhesion_bytes,
                    f"ADHESION_PENDIENTE_FIRMA_{dni_limpio}.pdf",
                    "application/pdf",
                )
                if pdf_adhesion_bytes is not None
                else None
            )

            _, dni_ruta = u_dni.result()
            titulo_ruta = u_titulo.result()[1] if u_titulo else None
            acred_ruta = u_acred.result()[1] if u_acred else None
            firma_ruta = u_firma.result() if u_firma else None
            pendiente_file_id = None
            if u_pendiente:
                try:
                    pendiente_file_id, _ = u_pendiente.result()
                except Exception as e_up:
                    error_pdf_gen = error_pdf_gen or e_up
                    logger.exception(
                        "Error subiendo ADHESION_PENDIENTE_FIRMA para el envío %s", submission_id
                    )

        # 5. Insertar en PostgreSQL en una sola transacción
        cur.execute(
            """
            INSERT INTO profesional (
                dni_nie, nombre_apellidos, fecha_nacimiento, domicilio_notificaciones,
                codigo_postal, localidad, id_isla_residencia, telefono, email,
                tipo_titulacion, otra_titulacion_detalle, centro_expedicion, anio_titulo,
                situacion_profesional, detalle_situacion, inscrito_censo_2015,
                tally_submission_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id_profesional;
            """,
            (
                dni_limpio,
                nombre_limpio,
                fecha_nacimiento,
                domicilio,
                codigo_postal,
                localidad,
                id_isla_residencia,
                telefono,
                email_limpio,
                tipo_titulacion,
                otra_titulacion_detalle,
                centro_expedicion,
                anio_titulo,
                situacion_profesional,
                detalle_situacion,
                inscrito_censo_2015,
                submission_id if submission_id and submission_id != "desconocido" else None,
            ),
        )
        id_prof = cur.fetchone()[0]

        for id_isla in sorted(islas_ejercicio_ids):
            cur.execute(
                "INSERT INTO profesional_isla_ejercicio (id_profesional, id_isla) VALUES (%s, %s);",
                (id_prof, id_isla),
            )

        token_firma = secrets.token_urlsafe(32)
        validacion_docs = validar_documentos_capa1(dni_bytes, titulo_bytes, acred_bytes)

        cur.execute(
            """
            INSERT INTO documentacion_adjunta (
                id_profesional, dni_nombre_archivo, dni_ruta_archivo,
                titulo_nombre_archivo, titulo_ruta_archivo,
                acreditacion_nombre_archivo, acreditacion_ruta_archivo,
                firma_ruta_archivo, carpeta_drive_id, adhesion_pendiente_drive_id,
                estado_firma, token_firma, validacion_docs
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'PENDIENTE', %s, %s);
            """,
            (
                id_prof,
                archivo_dni.get("name") or f"DNI_{dni_limpio}.pdf",
                dni_ruta,
                titulo_nombre,
                titulo_ruta,
                acred_nombre,
                acred_ruta,
                firma_ruta,
                subcarpeta_id,
                pendiente_file_id,
                token_firma,
                validacion_docs,
            ),
        )

        conn.commit()
        logger.info(
            "Envío Tally %s procesado OK -> id_profesional=%s, carpeta='%s - %s'",
            submission_id,
            id_prof,
            nombre_limpio,
            dni_limpio,
        )

        # 6. Fase C (en paralelo): enviar correo con PDF al solicitante y sincronizar Google Sheets
        url_subida_firma = f"{PUBLIC_BASE_URL}/subir-firma/{token_firma}"

        def _enviar_correo_seguro() -> None:
            if pdf_adhesion_bytes is None:
                registrar_error_webhook(
                    submission_id=submission_id,
                    motivo=f"Adhesión guardada OK, pero falló generación de PDF oficial: {error_pdf_gen}",
                    payload=None,
                    dni_nie=dni_limpio,
                    email=email_limpio,
                )
                return
            try:
                enviar_correo_pdf_solicitante(
                    email_destino=email_limpio,
                    nombre_apellidos=nombre_limpio,
                    dni_nie=dni_limpio,
                    pdf_bytes=pdf_adhesion_bytes,
                    url_subida=url_subida_firma,
                )
            except Exception as e_mail:
                logger.exception(
                    "Error enviando el PDF de adhesión por correo del envío %s", submission_id
                )
                registrar_error_webhook(
                    submission_id=submission_id,
                    motivo=f"Adhesión guardada OK, pero falló envío de PDF por correo: {e_mail}",
                    payload=None,
                    dni_nie=dni_limpio,
                    email=email_limpio,
                )

        def _sincronizar_sheets_seguro() -> None:
            if not GOOGLE_SHEET_ID:
                return
            try:
                sincronizar_google_sheets()
            except Exception:
                logger.exception(
                    "No se pudo sincronizar Google Sheets tras el envío %s", submission_id
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_mail = pool.submit(_enviar_correo_seguro)
            f_sheets = pool.submit(_sincronizar_sheets_seguro)
            f_mail.result()
            f_sheets.result()
    except Exception as e:
        if conn:
            conn.rollback()
        logger.exception("Error procesando envío Tally %s", submission_id)
        registrar_error_webhook(
            submission_id=submission_id,
            motivo=str(e),
            payload=payload,
            dni_nie=dni_limpio,
            email=email_limpio,
        )
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


def enviar_correo_pdf_solicitante(
    email_destino: str,
    nombre_apellidos: str,
    dni_nie: str,
    pdf_bytes: bytes,
    url_subida: str = "",
) -> None:
    """Envía al solicitante su Documento de Adhesión ya relleno en PDF para firmar con AutoFirma."""
    if not (SMTP_USER and SMTP_APP_PASSWORD):
        logger.warning(
            "SMTP_USER / SMTP_APP_PASSWORD no configurados; no se envió el PDF a %s.",
            email_destino,
        )
        return

    nombre_archivo = f"SIN_FIRMAR_Adhesion_{dni_nie}.pdf"
    bloque_boton = ""
    texto_paso3 = (
        "Envía el PDF ya firmado a <b>higienistascanarias@gmail.com</b> "
        f"(indicando en el asunto <i>Adhesión firmada - {html.escape(dni_nie)}</i>)."
    )
    texto_plano_paso3 = "y envíalo a higienistascanarias@gmail.com."
    if url_subida:
        bloque_boton = (
            "<p style='margin:20px 0;text-align:center;'>"
            f"<a href='{html.escape(url_subida)}' "
            "style='display:inline-block;background:#1B365D;color:#ffffff;padding:12px 22px;"
            "text-decoration:none;border-radius:6px;font-weight:bold;font-size:15px;'>"
            "Subir mi documento ya firmado (.pdf)</a></p>"
            "<p style='font-size:12px;color:#64748b;text-align:center;'>"
            f"Enlace directo personal: <a href='{html.escape(url_subida)}'>{html.escape(url_subida)}</a></p>"
        )
        texto_paso3 = (
            "Pulsa el botón azul de abajo para <b>subir directamente tu PDF ya firmado</b> "
            "(quedará archivado automáticamente en tu expediente, sin necesidad de enviar correos)."
        )
        texto_plano_paso3 = f"y súbelo directamente en tu enlace personal: {url_subida}"

    cuerpo_html = (
        "<div style='font-family:Arial,sans-serif;color:#1d2939;max-width:680px;line-height:1.5;'>"
        "<div style='background:#1B365D;color:#ffffff;padding:16px 20px;border-radius:6px 6px 0 0;'>"
        "<h2 style='margin:0;font-size:18px;'>Comisión Gestora / Promotora — CHBC</h2>"
        "<p style='margin:4px 0 0;font-size:12px;opacity:0.9;'>"
        "Colegio Profesional de Higienistas Bucodentales de Canarias · Expediente Ref.: 04/2/AGR</p></div>"
        "<div style='border:1px solid #cbd5e1;border-top:none;padding:20px;border-radius:0 0 6px 6px;'>"
        f"<p>Hola <b>{html.escape(nombre_apellidos)}</b>,</p>"
        "<p>Hemos recibido correctamente tus datos y la documentación adjunta para la iniciativa de creación del "
        "<b>Colegio Profesional de Higienistas Bucodentales de Canarias</b>.</p>"
        "<p>Adjunto a este correo encontrarás tu <b>Documento de Adhesión Individualizada ya rellenado</b> "
        f"(<code>{html.escape(nombre_archivo)}</code>) para que completes el último paso de <b>firma digital</b>:</p>"
        "<ol>"
        "<li>Descarga el archivo PDF adjunto y comprueba que tus datos son correctos.</li>"
        "<li>Fírmalo con tu <b>Certificado Digital (FNMT / DNIe) mediante AutoFirma</b> "
        "(<a href='https://firmaelectronica.gob.es/Home/Descargas.html'>descargar AutoFirma oficial</a>; "
        "AutoFirma creará un archivo nuevo terminado en <code>_signed.pdf</code>) "
        "o, si no dispones de certificado digital, imprímelo, fírmalo a mano y escanéalo en PDF.</li>"
        f"<li>{texto_paso3} <i>(Asegúrate de subir el archivo ya firmado y no el borrador <code>SIN_FIRMAR_...</code>).</i></li>"
        "</ol>"
        f"{bloque_boton}"
        "<p style='font-size:13px;color:#475569;margin-top:18px;'>"
        "Muchas gracias por tu apoyo.<br>Comisión Gestora / Promotora — Colegio Profesional de Higienistas Bucodentales de Canarias</p>"
        "</div></div>"
    )

    msg = EmailMessage()
    msg["Subject"] = f"[CHBC] Tu Documento de Adhesión listo para firmar ({dni_nie})"
    msg["From"] = formataddr(("Comisión Gestora / Promotora CHBC", SMTP_USER))
    msg["To"] = email_destino
    msg["Reply-To"] = "higienistascanarias@gmail.com"
    msg.set_content(
        f"Hola {nombre_apellidos},\n\n"
        "Adjuntamos tu Documento de Adhesión Individualizada ya rellenado (Ref. Exp.: 04/2/AGR).\n"
        "Por favor, fírmalo con Certificado Digital / AutoFirma (o imprímelo, fírmalo a mano y escanéalo) "
        f"{texto_plano_paso3}\n\n"
        "Gracias por tu apoyo.\nComisión Gestora / Promotora - Colegio Profesional de Higienistas Bucodentales de Canarias"
    )
    msg.add_alternative(cuerpo_html, subtype="html")
    msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename=nombre_archivo)

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(SMTP_USER, SMTP_APP_PASSWORD)
        smtp.send_message(msg)

    logger.info("PDF de adhesión (%s) enviado por correo a %s", nombre_archivo, email_destino)


@app.post("/webhook-tally")
async def webhook_tally(request: Request):
    raw_body = await request.body()
    firma = request.headers.get("tally-signature")

    if not verificar_firma_tally(raw_body, firma):
        raise HTTPException(status_code=401, detail="Firma Tally-Signature inválida.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")

    if payload.get("eventType") == "FORM_RESPONSE":
        # En Cloud Run con facturación basada en solicitudes, la CPU se congela al responder.
        # Ejecutar en threadpool antes del 200 OK garantiza que Drive + Neon terminen (~5s).
        await run_in_threadpool(procesar_envio_tally, payload)

    return {"estado": "ok", "mensaje": "Webhook procesado"}


# ============================================================================
# SINCRONIZACIÓN A GOOGLE SHEETS (SOLO LECTURA) Y RESUMEN DIARIO POR CORREO
# ============================================================================
def _asegurar_pestana_sheets(sheets, spreadsheet_id: str, titulo: str) -> None:
    """Crea la pestaña si aún no existe en el libro de Google Sheets."""
    meta = sheets.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="sheets.properties.title",
    ).execute()
    existentes = {
        s.get("properties", {}).get("title")
        for s in (meta.get("sheets") or [])
    }
    if titulo not in existentes:
        sheets.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={
                "requests": [
                    {
                        "addSheet": {
                            "properties": {
                                "title": titulo,
                                "gridProperties": {"frozenRowCount": 1},
                            }
                        }
                    }
                ]
            },
        ).execute()
        logger.info("Pestaña '%s' creada en Google Sheet %s.", titulo, spreadsheet_id)


def _absorber_cambios_manuales_sheets(sheets, spreadsheet_id: str, conn, cur) -> int:
    """Lee cambios manuales hechos en Google Sheets (Estado firma y enlaces Drive) y los consolida en Neon.

    Evita que una sincronización posterior sobrescriba correcciones manuales hechas en el Excel,
    sin degradar nunca un estado FIRMADO ya registrado automáticamente en Neon.
    """
    try:
        resp = sheets.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id,
            range="Adhesiones!A2:Z",
        ).execute()
        filas_sheet = resp.get("values") or []
    except Exception:
        logger.warning("No se pudo leer Adhesiones!A2:Z para absorber cambios manuales.", exc_info=True)
        return 0

    if not filas_sheet:
        return 0

    cur.execute(
        """
        SELECT id_profesional,
               COALESCE(dni_ruta_archivo, ''),
               COALESCE(titulo_ruta_archivo, ''),
               COALESCE(acreditacion_ruta_archivo, ''),
               COALESCE(estado_firma, 'PENDIENTE'),
               COALESCE(adhesion_firmada_ruta_archivo, ''),
               COALESCE(validacion_docs, '')
        FROM documentacion_adjunta;
        """
    )
    neon_docs = {
        row[0]: {
            "dni": row[1],
            "titulo": row[2],
            "acreditacion": row[3],
            "estado": row[4],
            "firmada": row[5],
            "val_docs": row[6],
        }
        for row in cur.fetchall()
    }

    def _celda(fila: list[str], idx: int) -> str:
        return str(fila[idx]).strip() if idx < len(fila) and fila[idx] is not None else ""

    def _es_enlace_drive_manual(url_sheet: str, url_neon: str) -> bool:
        if not url_sheet.startswith("https://drive.google.com/"):
            return False
        if url_sheet == url_neon:
            return False
        # Absorbe cualquier enlace pegado manualmente desde Drive (usp=drive_link) o si Neon estaba vacío
        return ("usp=drive_link" in url_sheet) or (not url_neon)

    actualizados = 0
    for fila in filas_sheet:
        raw_id = _celda(fila, 0)
        if not raw_id.isdigit():
            continue
        pid = int(raw_id)
        actual = neon_docs.get(pid)
        if not actual:
            continue

        set_clauses: list[str] = []
        params: list[Any] = []

        # Col T (19): PDF DNI (Drive)
        dni_s = _celda(fila, 19)
        if _es_enlace_drive_manual(dni_s, actual["dni"]):
            set_clauses.append("dni_ruta_archivo = %s")
            params.append(dni_s)

        # Col U (20): PDF Título (Drive)
        tit_s = _celda(fila, 20)
        if _es_enlace_drive_manual(tit_s, actual["titulo"]):
            set_clauses.append("titulo_ruta_archivo = %s")
            set_clauses.append("titulo_nombre_archivo = COALESCE(titulo_nombre_archivo, 'TITULO_MANUAL.pdf')")
            params.append(tit_s)

        # Col V (21): PDF Acreditación (Drive)
        acr_s = _celda(fila, 21)
        if _es_enlace_drive_manual(acr_s, actual["acreditacion"]):
            set_clauses.append("acreditacion_ruta_archivo = %s")
            set_clauses.append(
                "acreditacion_nombre_archivo = COALESCE(acreditacion_nombre_archivo, 'ACREDITACION_MANUAL.pdf')"
            )
            params.append(acr_s)

        # Col Y (24): PDF Adhesión Firmada (Drive)
        fir_s = _celda(fila, 24)
        if _es_enlace_drive_manual(fir_s, actual["firmada"]):
            set_clauses.append("adhesion_firmada_ruta_archivo = %s")
            params.append(fir_s)

        # Col X (23): Estado firma (solo promociones: PENDIENTE -> FIRMADO_REVISAR/FIRMADO, FIRMADO_REVISAR -> FIRMADO)
        est_s = _celda(fila, 23).upper()
        est_n = (actual["estado"] or "PENDIENTE").upper()
        if est_s == "FIRMADO" and est_n != "FIRMADO":
            set_clauses.append("estado_firma = 'FIRMADO'")
            set_clauses.append("fecha_firma_recibida = COALESCE(fecha_firma_recibida, NOW())")
        elif est_s == "FIRMADO_REVISAR" and est_n == "PENDIENTE":
            set_clauses.append("estado_firma = 'FIRMADO_REVISAR'")
            set_clauses.append("fecha_firma_recibida = COALESCE(fecha_firma_recibida, NOW())")

        # Col Z (25): Validación docs (si un humano marca OK tras revisar)
        val_s = _celda(fila, 25)
        if val_s.upper() == "OK" and actual["val_docs"].upper().startswith("REVISAR"):
            set_clauses.append("validacion_docs = 'OK'")

        if set_clauses:
            params.append(pid)
            cur.execute(
                f"UPDATE documentacion_adjunta SET {', '.join(set_clauses)} WHERE id_profesional = %s;",
                tuple(params),
            )
            actualizados += 1

    if actualizados:
        conn.commit()
        logger.info("Absorbidos %d cambios manuales desde Google Sheets hacia Neon.", actualizados)
    return actualizados


def sincronizar_google_sheets(sheet_id: str | None = None) -> int:
    """Sincroniza cambios manuales del Sheet hacia Neon y vuelca Adhesiones (A:Y) e Incidencias."""
    target_sheet_id = (sheet_id or GOOGLE_SHEET_ID).strip()
    if not target_sheet_id:
        logger.warning("GOOGLE_SHEET_ID no configurado; omitiendo sincronización de Sheets.")
        return 0

    sheets = obtener_servicio_sheets()
    conn = None
    cur = None
    try:
        conn = conectar_bd()
        cur = conn.cursor()
        _absorber_cambios_manuales_sheets(sheets, target_sheet_id, conn, cur)
        cur.execute(
            """
            SELECT
                p.id_profesional,
                TO_CHAR(p.fecha_registro AT TIME ZONE 'Atlantic/Canary', 'YYYY-MM-DD HH24:MI'),
                p.dni_nie,
                p.nombre_apellidos,
                TO_CHAR(p.fecha_nacimiento, 'YYYY-MM-DD'),
                p.telefono,
                p.email,
                p.domicilio_notificaciones,
                p.codigo_postal,
                p.localidad,
                ir.nombre AS isla_residencia,
                p.tipo_titulacion::text,
                COALESCE(p.otra_titulacion_detalle, ''),
                p.centro_expedicion,
                p.anio_titulo,
                p.situacion_profesional::text,
                COALESCE(p.detalle_situacion, ''),
                COALESCE((
                    SELECT STRING_AGG(ie.nombre, ', ' ORDER BY ie.id_isla)
                    FROM profesional_isla_ejercicio pie
                    JOIN isla ie ON ie.id_isla = pie.id_isla
                    WHERE pie.id_profesional = p.id_profesional
                ), '') AS islas_ejercicio,
                p.inscrito_censo_2015::text,
                COALESCE(d.dni_ruta_archivo, ''),
                COALESCE(d.titulo_ruta_archivo, ''),
                COALESCE(d.acreditacion_ruta_archivo, ''),
                COALESCE(d.firma_ruta_archivo, ''),
                COALESCE(d.estado_firma, 'PENDIENTE'),
                COALESCE(d.adhesion_firmada_ruta_archivo, ''),
                COALESCE(d.validacion_docs, 'OK')
            FROM profesional p
            JOIN isla ir ON ir.id_isla = p.id_isla_residencia
            LEFT JOIN documentacion_adjunta d ON d.id_profesional = p.id_profesional
            ORDER BY p.id_profesional ASC;
            """
        )
        filas_bd = cur.fetchall()

        cur.execute(
            """
            SELECT
                p.id_profesional,
                COALESCE(d.estado_firma, 'PENDIENTE') AS estado_firma,
                TO_CHAR(
                    COALESCE(d.fecha_firma_recibida, p.fecha_registro) AT TIME ZONE 'Atlantic/Canary',
                    'YYYY-MM-DD HH24:MI'
                ) AS fecha_ref,
                p.dni_nie,
                p.nombre_apellidos,
                p.telefono,
                p.email,
                COALESCE(d.adhesion_firmada_ruta_archivo, ''),
                COALESCE(d.carpeta_drive_id, '')
            FROM profesional p
            LEFT JOIN documentacion_adjunta d ON d.id_profesional = p.id_profesional
            WHERE COALESCE(d.estado_firma, 'PENDIENTE') <> 'FIRMADO'
            ORDER BY
                CASE WHEN d.estado_firma = 'FIRMADO_REVISAR' THEN 0 ELSE 1 END,
                COALESCE(d.fecha_firma_recibida, p.fecha_registro) DESC;
            """
        )
        filas_firmas_inc = cur.fetchall()

        cur.execute(
            """
            SELECT
                p.id_profesional,
                TO_CHAR(p.fecha_registro AT TIME ZONE 'Atlantic/Canary', 'YYYY-MM-DD HH24:MI') AS fecha_ref,
                p.dni_nie,
                p.nombre_apellidos,
                p.telefono,
                p.email,
                d.validacion_docs,
                COALESCE(d.carpeta_drive_id, '')
            FROM profesional p
            JOIN documentacion_adjunta d ON d.id_profesional = p.id_profesional
            WHERE COALESCE(d.validacion_docs, '') LIKE 'REVISAR%%'
            ORDER BY p.fecha_registro DESC;
            """
        )
        filas_docs_inc = cur.fetchall()

        cur.execute(
            """
            SELECT
                id_error,
                TO_CHAR(fecha_error AT TIME ZONE 'Atlantic/Canary', 'YYYY-MM-DD HH24:MI') AS fecha_err,
                COALESCE(submission_id, ''),
                COALESCE(dni_nie, ''),
                COALESCE(email, ''),
                motivo
            FROM errores_webhook
            ORDER BY fecha_error DESC
            LIMIT 250;
            """
        )
        filas_errores_bd = cur.fetchall()
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

    cabecera = [
        "ID",
        "Fecha registro (Canarias)",
        "DNI / NIE",
        "Nombre y Apellidos",
        "Fecha nacimiento",
        "Teléfono",
        "Email",
        "Domicilio",
        "CP",
        "Localidad",
        "Isla residencia",
        "Titulación",
        "Detalle otra titulación",
        "Centro expedición",
        "Año título",
        "Situación profesional",
        "Clínica / Centro",
        "Islas de ejercicio",
        "Censo 2015",
        "PDF DNI (Drive)",
        "PDF Título (Drive)",
        "PDF Acreditación (Drive)",
        "Firma dibujada (Drive)",
        "Estado firma",
        "PDF Adhesión Firmada (Drive)",
        "Validación docs",
    ]
    valores = [cabecera] + [[str(c) if c is not None else "" for c in fila] for fila in filas_bd]

    cabecera_inc = [
        "Tipo de incidencia",
        "Fecha (Canarias)",
        "ID / Ref",
        "DNI / NIE",
        "Nombre y Apellidos",
        "Teléfono",
        "Email",
        "Detalle / Motivo",
        "Enlace Drive",
    ]
    valores_inc: list[list[str]] = [cabecera_inc]

    for pid, est, fecha_ref, dni, nombre, tel, mail, url_firmado, carpeta_id in filas_firmas_inc:
        if est == "FIRMADO_REVISAR":
            tipo = "FIRMA_REVISAR"
            motivo = "Sin firma digital PAdES/AutoFirma — revisar firma física visualmente"
            enlace = url_firmado or (f"https://drive.google.com/drive/folders/{carpeta_id}" if carpeta_id else "")
        else:
            tipo = "FIRMA_PENDIENTE"
            motivo = "Pendiente de subir el Documento de Adhesión firmado"
            enlace = f"https://drive.google.com/drive/folders/{carpeta_id}" if carpeta_id else ""
        valores_inc.append([
            tipo,
            str(fecha_ref or ""),
            f"ID {pid}",
            str(dni or ""),
            str(nombre or ""),
            str(tel or ""),
            str(mail or ""),
            motivo,
            enlace,
        ])

    for pid, fecha_ref, dni, nombre, tel, mail, val_motivo, carpeta_id in filas_docs_inc:
        valores_inc.append([
            "DOC_REVISAR",
            str(fecha_ref or ""),
            f"ID {pid}",
            str(dni or ""),
            str(nombre or ""),
            str(tel or ""),
            str(mail or ""),
            str(val_motivo or ""),
            f"https://drive.google.com/drive/folders/{carpeta_id}" if carpeta_id else "",
        ])

    for id_err, fecha_err, sub_id, dni, mail, motivo in filas_errores_bd:
        tipo = "ERROR_SUBIDA_FIRMA" if str(sub_id).startswith("FIRMA_") else "ERROR_WEBHOOK"
        valores_inc.append([
            tipo,
            str(fecha_err or ""),
            str(sub_id or f"ERR-{id_err}"),
            str(dni or ""),
            "",
            "",
            str(mail or ""),
            str(motivo or ""),
            "",
        ])

    with _SHEETS_SYNC_LOCK:
        sheets = obtener_servicio_sheets()
        sheets.spreadsheets().values().clear(
            spreadsheetId=target_sheet_id,
            range="Adhesiones!A:Z",
            body={},
        ).execute()
        sheets.spreadsheets().values().update(
            spreadsheetId=target_sheet_id,
            range="Adhesiones!A1",
            valueInputOption="RAW",
            body={"values": valores},
        ).execute()

        _asegurar_pestana_sheets(sheets, target_sheet_id, "Incidencias")
        sheets.spreadsheets().values().clear(
            spreadsheetId=target_sheet_id,
            range="Incidencias!A:Z",
            body={},
        ).execute()
        sheets.spreadsheets().values().update(
            spreadsheetId=target_sheet_id,
            range="Incidencias!A1",
            valueInputOption="RAW",
            body={"values": valores_inc},
        ).execute()
    logger.info(
        "Google Sheet %s sincronizado: %d adhesiones y %d incidencias.",
        target_sheet_id,
        len(filas_bd),
        len(valores_inc) - 1,
    )
    return len(filas_bd)


def obtener_datos_resumen() -> dict[str, Any]:
    conn = None
    cur = None
    try:
        conn = conectar_bd()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM profesional;")
        total_prof = cur.fetchone()[0]

        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE estado_firma = 'FIRMADO') AS firmados_pades,
                COUNT(*) FILTER (WHERE estado_firma = 'FIRMADO_REVISAR') AS firmados_revisar,
                COUNT(*) FILTER (WHERE COALESCE(estado_firma, 'PENDIENTE') NOT IN ('FIRMADO', 'FIRMADO_REVISAR')) AS pendientes
            FROM documentacion_adjunta;
            """
        )
        total_firmados_pades, total_firmados_revisar, total_pendientes = cur.fetchone()

        cur.execute(
            """
            SELECT p.id_profesional, p.nombre_apellidos, p.dni_nie, i.nombre,
                   p.tipo_titulacion::text,
                   TO_CHAR(p.fecha_registro AT TIME ZONE 'Atlantic/Canary', 'YYYY-MM-DD HH24:MI')
            FROM profesional p
            JOIN isla i ON i.id_isla = p.id_isla_residencia
            WHERE p.fecha_registro >= NOW() - INTERVAL '24 hours'
            ORDER BY p.fecha_registro DESC;
            """
        )
        nuevos_24h = cur.fetchall()

        cur.execute(
            """
            SELECT i.nombre, COUNT(p.id_profesional) AS total
            FROM isla i
            LEFT JOIN profesional p ON p.id_isla_residencia = i.id_isla
            GROUP BY i.id_isla, i.nombre
            ORDER BY total DESC, i.id_isla ASC;
            """
        )
        por_isla = cur.fetchall()

        cur.execute(
            """
            SELECT COUNT(*),
                   COUNT(*) FILTER (WHERE fecha_error >= NOW() - INTERVAL '24 hours')
            FROM errores_webhook;
            """
        )
        total_errores, errores_24h = cur.fetchone()

        cur.execute(
            """
            SELECT submission_id, COALESCE(dni_nie, '-'), COALESCE(email, '-'), motivo,
                   TO_CHAR(fecha_error AT TIME ZONE 'Atlantic/Canary', 'YYYY-MM-DD HH24:MI')
            FROM errores_webhook
            WHERE fecha_error >= NOW() - INTERVAL '24 hours'
            ORDER BY fecha_error DESC
            LIMIT 10;
            """
        )
        lista_errores_24h = cur.fetchall()

        cur.execute(
            """
            SELECT p.id_profesional, p.nombre_apellidos, p.dni_nie, p.email, p.telefono,
                   COALESCE(d.adhesion_firmada_ruta_archivo, ''),
                   COALESCE(TO_CHAR(d.fecha_firma_recibida AT TIME ZONE 'Atlantic/Canary', 'YYYY-MM-DD HH24:MI'), '-')
            FROM profesional p
            JOIN documentacion_adjunta d ON d.id_profesional = p.id_profesional
            WHERE d.estado_firma = 'FIRMADO_REVISAR'
            ORDER BY d.fecha_firma_recibida DESC NULLS LAST, p.id_profesional DESC;
            """
        )
        lista_revisar = cur.fetchall()

        return {
            "total_prof": total_prof,
            "total_firmados": total_firmados_pades,
            "total_firmados_revisar": total_firmados_revisar,
            "total_pendientes": total_pendientes,
            "lista_revisar": lista_revisar,
            "nuevos_24h": nuevos_24h,
            "por_isla": por_isla,
            "total_errores": total_errores,
            "errores_24h": errores_24h,
            "lista_errores_24h": lista_errores_24h,
        }
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


def construir_resumen_html(datos: dict[str, Any]) -> str:
    nuevos = datos["nuevos_24h"]
    if nuevos:
        filas_nuevos = "".join(
            f"<tr><td>{r[0]}</td><td>{html.escape(str(r[1]))}</td><td>{html.escape(str(r[2]))}</td>"
            f"<td>{html.escape(str(r[3]))}</td><td>{html.escape(str(r[4]))}</td><td>{r[5]}</td></tr>"
            for r in nuevos
        )
        bloque_nuevos = (
            "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;font-size:13px;'>"
            "<tr style='background:#f2f4f7;'><th>ID</th><th>Nombre</th><th>DNI/NIE</th>"
            "<th>Isla</th><th>Titulación</th><th>Fecha (Canarias)</th></tr>"
            f"{filas_nuevos}</table>"
        )
    else:
        bloque_nuevos = "<p>No se han registrado nuevas adhesiones en las últimas 24 horas.</p>"

    filas_islas = "".join(
        f"<tr><td>{html.escape(str(isla))}</td><td style='text-align:center;'><b>{cnt}</b></td></tr>"
        for isla, cnt in datos["por_isla"]
    )
    bloque_islas = (
        "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;font-size:13px;'>"
        "<tr style='background:#f2f4f7;'><th>Isla de residencia</th><th>Total</th></tr>"
        f"{filas_islas}</table>"
    )

    if datos["lista_errores_24h"]:
        filas_err = "".join(
            f"<tr><td>{html.escape(str(e[0]))}</td><td>{html.escape(str(e[1]))}</td>"
            f"<td>{html.escape(str(e[2]))}</td><td>{html.escape(str(e[3]))}</td><td>{e[4]}</td></tr>"
            for e in datos["lista_errores_24h"]
        )
        bloque_errores = (
            f"<p style='color:#b42318;'><b>Atención:</b> {datos['errores_24h']} incidencia(s) en las últimas 24h "
            f"(acumulado: {datos['total_errores']}).</p>"
            "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;font-size:13px;'>"
            "<tr style='background:#fef3f2;'><th>Envío</th><th>DNI</th><th>Email</th><th>Motivo</th><th>Fecha</th></tr>"
            f"{filas_err}</table>"
        )
    else:
        bloque_errores = (
            f"<p style='color:#067647;'>Sin incidencias en las últimas 24h "
            f"(errores históricos acumulados: {datos['total_errores']}).</p>"
        )

    lista_revisar = datos.get("lista_revisar") or []
    if lista_revisar:
        filas_rev = "".join(
            f"<tr><td>{r[0]}</td><td>{html.escape(str(r[1]))}</td><td>{html.escape(str(r[2]))}</td>"
            f"<td>{html.escape(str(r[3]))}<br><span style='color:#64748b;'>{html.escape(str(r[4]))}</span></td>"
            f"<td>{r[6]}</td>"
            f"<td>{f'<a href=\"{html.escape(str(r[5]))}\">Ver PDF</a>' if r[5] else '-'}</td></tr>"
            for r in lista_revisar
        )
        bloque_revisar = (
            f"<p style='color:#b54708;'><b>Atención:</b> {len(lista_revisar)} documento(s) subido(s) sin firma "
            "electrónica PAdES/AutoFirma (posible firma manuscrita/iOS). Conviene comprobar visualmente que están firmados:</p>"
            "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;font-size:13px;'>"
            "<tr style='background:#fffaeb;'><th>ID</th><th>Nombre</th><th>DNI/NIE</th>"
            "<th>Contacto</th><th>Recibido (Canarias)</th><th>Documento</th></tr>"
            f"{filas_rev}</table>"
        )
    else:
        bloque_revisar = "<p style='color:#067647;'>No hay firmas pendientes de revisión visual.</p>"

    enlace_sheet = ""
    if GOOGLE_SHEET_ID:
        url_sheet = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEET_ID}/edit"
        enlace_sheet = (
            f"<p style='margin-top:16px;'>"
            f"<a href='{url_sheet}' style='background:#1a73e8;color:#ffffff;padding:10px 16px;"
            f"text-decoration:none;border-radius:6px;font-weight:bold;'>"
            f"Abrir listado completo en Google Sheets</a></p>"
        )

    return (
        "<div style='font-family:Arial,sans-serif;color:#1d2939;max-width:720px;'>"
        "<h2>Resumen Diario — Adhesiones CHBC</h2>"
        f"<p><b>Total acumulado:</b> {datos['total_prof']} profesional(es) &nbsp;|&nbsp; "
        f"<b>Nuevas (últimas 24 h):</b> {len(nuevos)}<br>"
        f"<b>Firmados (PAdES / AutoFirma):</b> <span style='color:#067647;'>{datos.get('total_firmados', 0)}</span> &nbsp;|&nbsp; "
        f"<b>Firmados (revisión visual):</b> <span style='color:#b54708;'>{datos.get('total_firmados_revisar', 0)}</span> &nbsp;|&nbsp; "
        f"<b>Pendientes de firma:</b> <span style='color:#b42318;'>{datos.get('total_pendientes', 0)}</span></p>"
        f"{enlace_sheet}"
        "<h3>Firmas pendientes de revisión visual (FIRMADO_REVISAR)</h3>"
        f"{bloque_revisar}"
        "<h3>Nuevas adhesiones (últimas 24 h)</h3>"
        f"{bloque_nuevos}"
        "<h3>Desglose por isla de residencia</h3>"
        f"{bloque_islas}"
        "<h3>Estado del webhook (errores / duplicados)</h3>"
        f"{bloque_errores}"
        "</div>"
    )


def ejecutar_resumen_y_correo() -> dict[str, Any]:
    filas_sheet = 0
    if GOOGLE_SHEET_ID:
        try:
            filas_sheet = sincronizar_google_sheets()
        except Exception:
            logger.exception("Error sincronizando Google Sheets durante el resumen diario.")

    datos = obtener_datos_resumen()
    cuerpo_html = construir_resumen_html(datos)

    destinatarios = [e.strip() for e in RESUMEN_EMAILS.split(",") if e.strip()]
    if not (SMTP_USER and SMTP_APP_PASSWORD and destinatarios):
        raise RuntimeError(
            "Faltan variables de correo (SMTP_USER, SMTP_APP_PASSWORD o RESUMEN_EMAILS)."
        )

    aviso_rev = (
        f" · {datos['total_firmados_revisar']} firma(s) a revisar"
        if datos.get("total_firmados_revisar")
        else ""
    )
    msg = EmailMessage()
    msg["Subject"] = (
        f"[CHBC] Resumen diario adhesiones: {datos['total_prof']} total "
        f"(+{len(datos['nuevos_24h'])} en 24h){aviso_rev}"
    )
    msg["From"] = formataddr(("Comisión Gestora / Promotora CHBC", SMTP_USER))
    msg["To"] = ", ".join(destinatarios)
    msg.set_content(
        f"Resumen diario CHBC: {datos['total_prof']} adhesiones totales "
        f"(+{len(datos['nuevos_24h'])} en las últimas 24h). "
        f"Errores 24h: {datos['errores_24h']}."
    )
    msg.add_alternative(cuerpo_html, subtype="html")

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(SMTP_USER, SMTP_APP_PASSWORD)
        smtp.send_message(msg)

    logger.info("Resumen diario enviado por correo a %s", destinatarios)
    return {
        "estado": "ok",
        "destinatarios": destinatarios,
        "total_profesionales": datos["total_prof"],
        "nuevos_24h": len(datos["nuevos_24h"]),
        "filas_google_sheets": filas_sheet,
    }


@app.post("/enviar-resumen-diario")
async def enviar_resumen_diario(request: Request):
    secret_recibido = (request.headers.get("x-cron-secret") or "").strip()
    if not CRON_SECRET or not hmac.compare_digest(CRON_SECRET, secret_recibido):
        raise HTTPException(status_code=401, detail="X-Cron-Secret inválido.")

    try:
        resultado = await run_in_threadpool(ejecutar_resumen_y_correo)
        return resultado
    except Exception:
        logger.exception("Error ejecutando /enviar-resumen-diario")
        raise HTTPException(status_code=500, detail="Error interno enviando resumen diario.")


# ============================================================================
# SUBIDA AUTOMÁTICA DEL DOCUMENTO FIRMADO (GET / POST /subir-firma/{token})
# ============================================================================
def _render_pagina_subida_firma(titulo: str, cuerpo_html: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{html.escape(titulo)} — CHBC</title>
  <style>
    body {{ font-family: 'Segoe UI', Arial, sans-serif; background: #f1f5f9; color: #1d2939; margin: 0; padding: 24px 16px; }}
    .card {{ max-width: 580px; margin: 24px auto; background: #ffffff; border-radius: 10px; box-shadow: 0 4px 20px rgba(15,23,42,.08); overflow: hidden; }}
    .header {{ background: #1B365D; color: #ffffff; padding: 20px 24px; }}
    .header h1 {{ margin: 0; font-size: 18px; }}
    .header p {{ margin: 6px 0 0; font-size: 12px; opacity: 0.9; }}
    .content {{ padding: 24px; line-height: 1.55; }}
    .btn {{ display: inline-block; width: 100%; background: #1B365D; color: #ffffff; border: none; padding: 13px 18px; border-radius: 6px; font-size: 15px; font-weight: 600; cursor: pointer; margin-top: 14px; }}
    .btn:hover {{ background: #142847; }}
    .file-box {{ border: 2px dashed #cbd5e1; border-radius: 8px; padding: 18px; background: #f8fafc; text-align: center; margin: 14px 0; }}
    .ok {{ background: #ecfdf3; border: 1px solid #abefc6; color: #067647; padding: 14px 16px; border-radius: 8px; }}
    .warn {{ background: #fffaeb; border: 1px solid #fedf89; color: #b54708; padding: 12px 14px; border-radius: 8px; font-size: 13.5px; margin: 14px 0; }}
    .err {{ background: #fef3f2; border: 1px solid #fecdca; color: #b42318; padding: 14px 16px; border-radius: 8px; }}
    .check-row {{ display: flex; align-items: flex-start; gap: 10px; margin: 12px 0 4px; font-size: 14px; }}
    .check-row input {{ margin-top: 3px; }}
    .muted {{ font-size: 13px; color: #64748b; margin-top: 16px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="header">
      <h1>Comisión Gestora / Promotora — CHBC</h1>
      <p>Colegio Profesional de Higienistas Bucodentales de Canarias · Ref. Exp.: 04/2/AGR</p>
    </div>
    <div class="content">
      {cuerpo_html}
      <p class="muted">¿Necesitas ayuda? Escríbenos a <b>higienistascanarias@gmail.com</b>.</p>
    </div>
  </div>
</body>
</html>"""


def _buscar_por_token_firma(token: str) -> dict[str, Any] | None:
    conn = None
    cur = None
    try:
        conn = conectar_bd()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT p.id_profesional, p.dni_nie, p.nombre_apellidos, p.email,
                   d.carpeta_drive_id, d.adhesion_pendiente_drive_id,
                   d.estado_firma, d.adhesion_firmada_ruta_archivo
            FROM documentacion_adjunta d
            JOIN profesional p ON p.id_profesional = d.id_profesional
            WHERE d.token_firma = %s;
            """,
            (token,),
        )
        fila = cur.fetchone()
        if not fila:
            return None
        return {
            "id_profesional": fila[0],
            "dni_nie": fila[1],
            "nombre_apellidos": fila[2],
            "email": fila[3],
            "carpeta_drive_id": fila[4],
            "adhesion_pendiente_drive_id": fila[5],
            "estado_firma": fila[6],
            "adhesion_firmada_ruta_archivo": fila[7],
        }
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


def _html_segura(contenido: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        contenido,
        status_code=status_code,
        headers={
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


_ESTADOS_FIRMADOS = ("FIRMADO", "FIRMADO_REVISAR")
_PDF_SIG_MARKERS = (
    b"/ByteRange",
    b"/Type /Sig",
    b"/Type/Sig",
    b"/adbe.pkcs7.detached",
    b"/adbe.pkcs7.sha1",
    b"/ETSI.CAdES.detached",
    b"/ETSI.RFC3161",
)


def analizar_pdf_firma(
    contenido: bytes, sha256_borrador: str | None = None
) -> tuple[str, str]:
    """Clasifica el PDF subido en FIRMADO (PAdES), RECHAZADO_BORRADOR o FIRMADO_REVISAR."""
    tiene_byterange = b"/ByteRange" in contenido
    tiene_sig = any(m in contenido for m in _PDF_SIG_MARKERS[1:])
    if tiene_byterange and tiene_sig:
        return "FIRMADO", "Firma electrónica PAdES/PKCS#7 detectada"

    if sha256_borrador:
        sha256_subido = hashlib.sha256(contenido).hexdigest().lower()
        if hmac.compare_digest(sha256_subido, sha256_borrador.strip().lower()):
            return "RECHAZADO_BORRADOR", "El archivo coincide exactamente con el borrador sin firmar."

    es_reportlab_intacto = (
        b"ReportLab PDF Library" in contenido
        and len(contenido) < 15_000
        and contenido.count(b"%%EOF") == 1
        and b"/Subtype /Image" not in contenido
        and b"/Subtype/Image" not in contenido
        and b"/Annots" not in contenido
    )
    if es_reportlab_intacto:
        return "RECHAZADO_BORRADOR", "El archivo es el borrador original sin firma ni modificaciones."

    return "FIRMADO_REVISAR", "PDF modificado/escaneado sin firma criptográfica PAdES"


def _obtener_sha256_drive(servicio, file_id: str | None) -> str | None:
    if not file_id:
        return None
    try:
        meta = servicio.files().get(fileId=file_id, fields="sha256Checksum").execute()
        return meta.get("sha256Checksum")
    except Exception:
        logger.warning("No se pudo obtener sha256Checksum del borrador %s en Drive.", file_id)
        return None


@app.get("/subir-firma/{token}", response_class=HTMLResponse)
async def pagina_subir_firma(token: str):
    reg = await run_in_threadpool(_buscar_por_token_firma, token.strip())
    if not reg:
        return _html_segura(
            _render_pagina_subida_firma(
                "Enlace no válido",
                "<div class='err'><b>Enlace no válido o expirado.</b><br>"
                "Comprueba que has copiado el enlace completo del correo recibido.</div>",
            ),
            status_code=404,
        )

    if reg["estado_firma"] in _ESTADOS_FIRMADOS:
        return _html_segura(
            _render_pagina_subida_firma(
                "Documento ya recibido",
                f"<div class='ok'><b>¡Tu documento firmado ya consta registrado!</b><br><br>"
                f"Hola <b>{html.escape(reg['nombre_apellidos'])}</b>, "
                "ya hemos archivado tu Documento de Adhesión firmado en tu expediente. "
                "No necesitas realizar ninguna acción adicional.</div>",
            )
        )

    cuerpo = (
        f"<p>Hola <b>{html.escape(reg['nombre_apellidos'])}</b> "
        f"(DNI/NIE: <code>{html.escape(reg['dni_nie'])}</code>),</p>"
        "<p>Selecciona tu <b>Documento de Adhesión ya firmado en formato PDF</b> "
        "(con AutoFirma / Certificado Digital o escaneado firmado a mano) para archivarlo "
        "automáticamente en tu expediente:</p>"
        "<div class='warn'><b>Importante:</b> asegúrate de seleccionar el archivo <b>ya firmado</b> "
        "(por ejemplo, el terminado en <code>_signed.pdf</code> generado por AutoFirma, o tu documento "
        "escaneado con firma manuscrita), <b>no</b> el borrador original <code>SIN_FIRMAR_...</code> "
        "recibido por correo.</div>"
        f"<form action='/subir-firma/{html.escape(token)}' method='post' enctype='multipart/form-data' "
        "onsubmit=\"const b=this.querySelector('button[type=submit]');b.disabled=true;b.textContent='Validando y subiendo documento...';\">"
        "<div class='file-box'>"
        "<input type='file' name='archivo_firmado' accept='.pdf,application/pdf' required>"
        "<p class='muted' style='margin:8px 0 0;'>Formato admitido: solo PDF (máximo 15 MB)</p>"
        "</div>"
        "<label class='check-row'>"
        "<input type='checkbox' required>"
        "<span>Confirmo que el PDF seleccionado <b>ya contiene mi firma</b>.</span>"
        "</label>"
        "<button type='submit' class='btn'>Enviar Documento Firmado</button>"
        "</form>"
    )
    return _html_segura(_render_pagina_subida_firma("Subir Documento Firmado", cuerpo))


def _procesar_subida_firma(reg: dict[str, Any], contenido_pdf: bytes) -> str:
    servicio_drive = obtener_servicio_drive()
    sha256_borrador = _obtener_sha256_drive(servicio_drive, reg.get("adhesion_pendiente_drive_id"))
    estado_detectado, detalle_firma = analizar_pdf_firma(contenido_pdf, sha256_borrador)

    if estado_detectado == "RECHAZADO_BORRADOR":
        logger.warning(
            "Subida rechazada (borrador sin firmar) -> id_profesional=%s, dni=%s (%s)",
            reg["id_profesional"],
            reg["dni_nie"],
            detalle_firma,
        )
        registrar_error_webhook(
            submission_id=f"FIRMA_ID_{reg['id_profesional']}",
            motivo=f"Intento de subir borrador sin firmar ({detalle_firma})",
            dni_nie=reg["dni_nie"],
            email=reg.get("email"),
        )
        return "RECHAZADO_BORRADOR"

    carpeta_id = reg["carpeta_drive_id"]
    if not carpeta_id:
        carpeta_id = crear_carpeta_persona(
            servicio_drive, reg["nombre_apellidos"], reg["dni_nie"]
        )

    firmado_file_id, enlace_firmado = subir_a_drive_con_id(
        servicio_drive,
        contenido_pdf,
        f"ADHESION_FIRMADA_{reg['dni_nie']}.pdf",
        "application/pdf",
        carpeta_id,
    )

    conn = None
    cur = None
    actualizado = False
    try:
        conn = conectar_bd()
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE documentacion_adjunta
            SET estado_firma = %s,
                adhesion_firmada_ruta_archivo = %s,
                adhesion_pendiente_drive_id = NULL,
                fecha_firma_recibida = NOW()
            WHERE id_profesional = %s
              AND COALESCE(estado_firma, 'PENDIENTE') NOT IN ('FIRMADO', 'FIRMADO_REVISAR');
            """,
            (estado_detectado, enlace_firmado, reg["id_profesional"]),
        )
        actualizado = cur.rowcount > 0
        conn.commit()
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

    if not actualizado:
        eliminar_archivo_drive(servicio_drive, firmado_file_id)
        return "YA_FIRMADO"

    if reg["adhesion_pendiente_drive_id"]:
        eliminar_archivo_drive(servicio_drive, reg["adhesion_pendiente_drive_id"])

    if GOOGLE_SHEET_ID:
        try:
            sincronizar_google_sheets()
        except Exception:
            logger.exception("Error re-sincronizando Google Sheets tras subir documento firmado.")

    logger.info(
        "Documento firmado recibido OK -> id_profesional=%s, dni=%s, estado=%s (%s)",
        reg["id_profesional"],
        reg["dni_nie"],
        estado_detectado,
        detalle_firma,
    )
    return estado_detectado


@app.post("/subir-firma/{token}", response_class=HTMLResponse)
async def recibir_documento_firmado(
    token: str,
    archivo_firmado: Annotated[UploadFile, File()],
):
    reg = await run_in_threadpool(_buscar_por_token_firma, token.strip())
    if not reg:
        return _html_segura(
            _render_pagina_subida_firma(
                "Enlace no válido",
                "<div class='err'><b>Enlace no válido o expirado.</b></div>",
            ),
            status_code=404,
        )

    if reg["estado_firma"] in _ESTADOS_FIRMADOS:
        return _html_segura(
            _render_pagina_subida_firma(
                "Documento ya recibido",
                "<div class='ok'><b>Tu documento firmado ya había sido registrado anteriormente.</b></div>",
            )
        )

    nombre = (archivo_firmado.filename or "").lower()
    contenido = await archivo_firmado.read(MAX_FIRMA_PDF_BYTES + 1)

    if len(contenido) > MAX_FIRMA_PDF_BYTES:
        await run_in_threadpool(
            registrar_error_webhook,
            f"FIRMA_ID_{reg['id_profesional']}",
            f"Archivo de firma rechazado (>15 MB): {archivo_firmado.filename or 'sin_nombre'}",
            None,
            reg["dni_nie"],
            reg.get("email"),
        )
        return _html_segura(
            _render_pagina_subida_firma(
                "Archivo demasiado grande",
                "<div class='err'><b>El archivo supera el límite de 15 MB.</b><br>"
                f"<a href='/subir-firma/{html.escape(token)}'>Volver a intentarlo</a>.</div>",
            ),
            status_code=400,
        )

    if not nombre.endswith(".pdf") or not contenido.startswith(b"%PDF-"):
        await run_in_threadpool(
            registrar_error_webhook,
            f"FIRMA_ID_{reg['id_profesional']}",
            f"Archivo de firma rechazado (no es PDF válido): {archivo_firmado.filename or 'sin_nombre'}",
            None,
            reg["dni_nie"],
            reg.get("email"),
        )
        return _html_segura(
            _render_pagina_subida_firma(
                "Archivo no válido",
                "<div class='err'><b>El archivo seleccionado no es un PDF válido.</b><br>"
                f"Por favor, <a href='/subir-firma/{html.escape(token)}'>vuelve atrás</a> y sube el PDF firmado.</div>",
            ),
            status_code=400,
        )

    try:
        resultado = await run_in_threadpool(_procesar_subida_firma, reg, contenido)
    except Exception:
        logger.exception("Error procesando subida de documento firmado para token %s", token[:8])
        return _html_segura(
            _render_pagina_subida_firma(
                "Error temporal",
                "<div class='err'><b>Hubo un error temporal guardando tu documento.</b><br>"
                f"Por favor, <a href='/subir-firma/{html.escape(token)}'>inténtalo de nuevo</a> en unos segundos.</div>",
            ),
            status_code=500,
        )

    if resultado == "RECHAZADO_BORRADOR":
        return _html_segura(
            _render_pagina_subida_firma(
                "Documento sin firmar detectado",
                "<div class='err'><b>Has subido el borrador original sin firmar.</b><br><br>"
                "El archivo seleccionado es idéntico al documento sin firmar que te enviamos por correo. "
                "Por favor:<br>"
                "1. Fírmalo primero con <b>AutoFirma / Certificado Digital</b> (se guardará un archivo nuevo "
                "terminado en <code>_signed.pdf</code>) o imprímelo, fírmalo a mano y escanéalo.<br>"
                f"2. <a href='/subir-firma/{html.escape(token)}'><b>Pulsa aquí para volver y subir el PDF ya firmado</b></a>.</div>",
            ),
            status_code=400,
        )

    if resultado == "YA_FIRMADO":
        return _html_segura(
            _render_pagina_subida_firma(
                "Documento ya recibido",
                "<div class='ok'><b>Tu documento firmado ya había sido registrado anteriormente.</b></div>",
            )
        )

    nota_revision = ""
    if resultado == "FIRMADO_REVISAR":
        nota_revision = (
            "<br><br><span style='font-size:13px;'><i>Nota: no se ha detectado firma electrónica "
            "AutoFirma/PAdES incrustada, por lo que tu documento ha quedado marcado para verificación visual "
            "de la firma manuscrita por la Comisión Gestora.</i></span>"
        )

    return _html_segura(
        _render_pagina_subida_firma(
            "¡Documento firmado recibido!",
            f"<div class='ok'><b>¡Documento de Adhesión firmado recibido correctamente!</b><br><br>"
            f"Muchas gracias, <b>{html.escape(reg['nombre_apellidos'])}</b>. "
            "Tu documento ya está archivado en tu expediente de adhesión al Colegio Profesional de "
            f"Higienistas Bucodentales de Canarias (Ref. Exp.: 04/2/AGR).{nota_revision} "
            "Ya puedes cerrar esta ventana.</div>",
        )
    )