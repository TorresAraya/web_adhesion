import base64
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
import smtplib
from typing import Annotated, Any, List
import httpx
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
import psycopg2
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from pdf_adhesion import generar_pdf_adhesion

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("adhesion")

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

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


def obtener_servicio_drive():
    return build("drive", "v3", credentials=obtener_credenciales_google())


def obtener_servicio_sheets():
    return build("sheets", "v4", credentials=obtener_credenciales_google())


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


def subir_a_drive(
    servicio, contenido: bytes, nombre_archivo: str, mime_type: str, carpeta_destino_id: str
) -> str:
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
    return archivo_subido.get("webViewLink")


# ============================================================================
# RUTAS DE LA APLICACIÓN
# ============================================================================
@app.get("/health")
async def health_check():
    return {"estado": "ok"}


@app.get("/")
async def mostrar_formulario():
    return FileResponse("index.html")


@app.post("/enviar-adhesion")
async def recibir_formulario(
    # Apartado 1: Datos de identificación
    dni_nie: Annotated[str, Form()],
    nombre_apellidos: Annotated[str, Form()],
    fecha_nacimiento: Annotated[str, Form()],
    domicilio_notificaciones: Annotated[str, Form()],
    codigo_postal: Annotated[str, Form()],
    localidad: Annotated[str, Form()],
    id_isla_residencia: Annotated[int, Form()],
    telefono: Annotated[str, Form()],
    email: Annotated[str, Form()],
    # Apartado 2: Acreditación y ejercicio
    tipo_titulacion: Annotated[str, Form()],
    centro_expedicion: Annotated[str, Form()],
    anio_titulo: Annotated[int, Form()],
    situacion_profesional: Annotated[str, Form()],
    inscrito_censo_2015: Annotated[str, Form()],
    islas_ejercicio: Annotated[List[int], Form()],
    # Apartado 4: Documentación adjunta
    archivo_dni: Annotated[UploadFile, File()],
    # Opcionales
    otra_titulacion_detalle: Annotated[str | None, Form()] = None,
    detalle_situacion: Annotated[str | None, Form()] = None,
    archivo_titulo: Annotated[UploadFile | None, File()] = None,
    archivo_acreditacion: Annotated[UploadFile | None, File()] = None,
):
    tiene_titulo = bool(archivo_titulo and archivo_titulo.filename)
    tiene_acreditacion = bool(archivo_acreditacion and archivo_acreditacion.filename)

    if not tiene_titulo and not tiene_acreditacion:
        raise HTTPException(
            status_code=400,
            detail="Debes adjuntar el Título Oficial o el Documento Acreditativo del ejercicio.",
        )

    # Validar que los archivos subidos sean PDF
    for archivo in (archivo_dni, archivo_titulo, archivo_acreditacion):
        if archivo and archivo.filename and not archivo.filename.lower().endswith(".pdf"):
            raise HTTPException(
                status_code=400,
                detail=f"El archivo '{archivo.filename}' debe estar en formato PDF.",
            )

    dni_limpio = dni_nie.strip().upper()
    nombre_limpio = nombre_apellidos.strip()
    email_limpio = email.strip().lower()

    # 1. Comprobar antes de subir a Drive que el DNI o email no estén ya registrados
    conn = None
    try:
        conn = conectar_bd()
        cur = conn.cursor()
        cur.execute(
            "SELECT 1 FROM profesional WHERE dni_nie = %s OR email = %s;",
            (dni_limpio, email_limpio),
        )
        if cur.fetchone():
            raise HTTPException(
                status_code=400,
                detail="Ya existe una adhesión registrada con ese DNI/NIE o correo electrónico.",
            )

        # 2. Crear subcarpeta individual en Drive y subir los PDFs dentro
        try:
            servicio_drive = obtener_servicio_drive()
            subcarpeta_id = crear_carpeta_persona(servicio_drive, nombre_limpio, dni_limpio)

            dni_bytes = await archivo_dni.read()
            dni_ruta = subir_a_drive(
                servicio_drive,
                dni_bytes,
                f"DNI_{dni_limpio}.pdf",
                "application/pdf",
                subcarpeta_id,
            )

            titulo_nombre, titulo_ruta = None, None
            if tiene_titulo:
                titulo_bytes = await archivo_titulo.read()
                titulo_nombre = archivo_titulo.filename
                titulo_ruta = subir_a_drive(
                    servicio_drive,
                    titulo_bytes,
                    f"TITULO_{dni_limpio}.pdf",
                    "application/pdf",
                    subcarpeta_id,
                )

            acred_nombre, acred_ruta = None, None
            if tiene_acreditacion:
                acred_bytes = await archivo_acreditacion.read()
                acred_nombre = archivo_acreditacion.filename
                acred_ruta = subir_a_drive(
                    servicio_drive,
                    acred_bytes,
                    f"ACREDITACION_{dni_limpio}.pdf",
                    "application/pdf",
                    subcarpeta_id,
                )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Error subiendo archivos a Drive: {e}")

        # 3. Guardar datos y enlaces en PostgreSQL
        cur.execute(
            """
            INSERT INTO profesional (
                dni_nie, nombre_apellidos, fecha_nacimiento, domicilio_notificaciones,
                codigo_postal, localidad, id_isla_residencia, telefono, email,
                tipo_titulacion, otra_titulacion_detalle, centro_expedicion, anio_titulo,
                situacion_profesional, detalle_situacion, inscrito_censo_2015
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id_profesional;
            """,
            (
                dni_limpio,
                nombre_limpio,
                fecha_nacimiento,
                domicilio_notificaciones.strip(),
                codigo_postal.strip(),
                localidad.strip(),
                id_isla_residencia,
                telefono.strip(),
                email_limpio,
                tipo_titulacion,
                otra_titulacion_detalle.strip()
                if otra_titulacion_detalle and otra_titulacion_detalle.strip()
                else None,
                centro_expedicion.strip(),
                anio_titulo,
                situacion_profesional,
                detalle_situacion.strip()
                if detalle_situacion and detalle_situacion.strip()
                else None,
                inscrito_censo_2015,
            ),
        )
        id_prof = cur.fetchone()[0]

        for id_isla in set(islas_ejercicio):
            cur.execute(
                "INSERT INTO profesional_isla_ejercicio (id_profesional, id_isla) VALUES (%s, %s);",
                (id_prof, id_isla),
            )

        cur.execute(
            """
            INSERT INTO documentacion_adjunta (
                id_profesional, dni_nombre_archivo, dni_ruta_archivo,
                titulo_nombre_archivo, titulo_ruta_archivo,
                acreditacion_nombre_archivo, acreditacion_ruta_archivo
            ) VALUES (%s, %s, %s, %s, %s, %s, %s);
            """,
            (
                id_prof,
                archivo_dni.filename,
                dni_ruta,
                titulo_nombre,
                titulo_ruta,
                acred_nombre,
                acred_ruta,
            ),
        )

        conn.commit()
        return {
            "estado": "ok",
            "mensaje": "Adhesión registrada correctamente.",
            "id_profesional": id_prof,
            "carpeta_creada": f"{nombre_limpio} - {dni_limpio}",
        }

    except HTTPException:
        if conn:
            conn.rollback()
        raise
    except Exception as e:
        if conn:
            conn.rollback()
        raise HTTPException(status_code=500, detail=f"Error en base de datos: {e}")
    finally:
        if conn:
            cur.close()
            conn.close()


# ============================================================================
# WEBHOOK DE TALLY (POST /webhook-tally)
# ============================================================================
def verificar_firma_tally(raw_body: bytes, firma_recibida: str | None) -> bool:
    if not TALLY_SIGNING_SECRET:
        logger.warning("TALLY_SIGNING_SECRET no configurado; omitiendo verificación de firma.")
        return True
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


def registrar_error_webhook(
    submission_id: str,
    motivo: str,
    payload: dict[str, Any] | None = None,
    dni_nie: str | None = None,
    email: str | None = None,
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

        # 3. Comprobar duplicados en PostgreSQL ANTES de subir a Drive
        conn = conectar_bd()
        cur = conn.cursor()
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

        # 4. Descargar PDFs desde Tally y subir a Google Drive
        servicio_drive = obtener_servicio_drive()
        subcarpeta_id = crear_carpeta_persona(servicio_drive, nombre_limpio, dni_limpio)

        dni_bytes = descargar_pdf_tally(archivo_dni["url"])
        dni_ruta = subir_a_drive(
            servicio_drive,
            dni_bytes,
            f"DNI_{dni_limpio}.pdf",
            "application/pdf",
            subcarpeta_id,
        )

        titulo_nombre, titulo_ruta = None, None
        if archivo_titulo:
            titulo_bytes = descargar_pdf_tally(archivo_titulo["url"])
            titulo_nombre = archivo_titulo.get("name") or f"TITULO_{dni_limpio}.pdf"
            titulo_ruta = subir_a_drive(
                servicio_drive,
                titulo_bytes,
                f"TITULO_{dni_limpio}.pdf",
                "application/pdf",
                subcarpeta_id,
            )

        acred_nombre, acred_ruta = None, None
        if archivo_acreditacion:
            acred_bytes = descargar_pdf_tally(archivo_acreditacion["url"])
            acred_nombre = archivo_acreditacion.get("name") or f"ACREDITACION_{dni_limpio}.pdf"
            acred_ruta = subir_a_drive(
                servicio_drive,
                acred_bytes,
                f"ACREDITACION_{dni_limpio}.pdf",
                "application/pdf",
                subcarpeta_id,
            )

        firma_ruta = None
        archivo_firma = extraer_archivo_tally(
            por_etiqueta.get("Firma del/de la profesional interesado/a")
        )
        if archivo_firma and archivo_firma.get("url"):
            try:
                firma_bytes = descargar_pdf_tally(archivo_firma["url"])
                firma_mime = archivo_firma.get("mimeType") or "image/png"
                firma_ruta = subir_a_drive(
                    servicio_drive,
                    firma_bytes,
                    f"FIRMA_{dni_limpio}.png",
                    firma_mime,
                    subcarpeta_id,
                )
            except Exception:
                logger.exception("No se pudo subir la firma dibujada del envío %s", submission_id)

        # 5. Insertar en PostgreSQL
        cur.execute(
            """
            INSERT INTO profesional (
                dni_nie, nombre_apellidos, fecha_nacimiento, domicilio_notificaciones,
                codigo_postal, localidad, id_isla_residencia, telefono, email,
                tipo_titulacion, otra_titulacion_detalle, centro_expedicion, anio_titulo,
                situacion_profesional, detalle_situacion, inscrito_censo_2015
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
            ),
        )
        id_prof = cur.fetchone()[0]

        for id_isla in sorted(islas_ejercicio_ids):
            cur.execute(
                "INSERT INTO profesional_isla_ejercicio (id_profesional, id_isla) VALUES (%s, %s);",
                (id_prof, id_isla),
            )

        cur.execute(
            """
            INSERT INTO documentacion_adjunta (
                id_profesional, dni_nombre_archivo, dni_ruta_archivo,
                titulo_nombre_archivo, titulo_ruta_archivo,
                acreditacion_nombre_archivo, acreditacion_ruta_archivo,
                firma_ruta_archivo
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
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

        # 6. Generar PDF oficial de 2 páginas relleno, guardarlo en Drive y enviarlo al solicitante para firma con AutoFirma
        try:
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
            pdf_adhesion_bytes = generar_pdf_adhesion(datos_pdf)
            subir_a_drive(
                servicio_drive,
                pdf_adhesion_bytes,
                f"ADHESION_PENDIENTE_FIRMA_{dni_limpio}.pdf",
                "application/pdf",
                subcarpeta_id,
            )
            enviar_correo_pdf_solicitante(
                email_destino=email_limpio,
                nombre_apellidos=nombre_limpio,
                dni_nie=dni_limpio,
                pdf_bytes=pdf_adhesion_bytes,
            )
        except Exception:
            logger.exception(
                "Error generando/enviando el PDF de adhesión para firma del envío %s", submission_id
            )

        if GOOGLE_SHEET_ID:
            try:
                sincronizar_google_sheets()
            except Exception:
                logger.exception("No se pudo sincronizar Google Sheets tras el envío %s", submission_id)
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
    email_destino: str, nombre_apellidos: str, dni_nie: str, pdf_bytes: bytes
) -> None:
    """Envía al solicitante su Documento de Adhesión ya relleno en PDF para firmar con AutoFirma."""
    if not (SMTP_USER and SMTP_APP_PASSWORD):
        logger.warning(
            "SMTP_USER / SMTP_APP_PASSWORD no configurados; no se envió el PDF a %s.",
            email_destino,
        )
        return

    nombre_archivo = f"Documento_Adhesion_{dni_nie}.pdf"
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
        "(<a href='https://firmaelectronica.gob.es/Home/Descargas.html'>descargar AutoFirma oficial</a>) "
        "o, si no dispones de certificado digital, imprímelo, fírmalo a mano y escanéalo en PDF.</li>"
        "<li>Envía el PDF ya firmado a <b>higienistascanarias@gmail.com</b> "
        "(indicando en el asunto <i>Adhesión firmada - "
        f"{html.escape(dni_nie)}</i>).</li>"
        "</ol>"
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
        "y envíalo a higienistascanarias@gmail.com.\n\n"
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
def sincronizar_google_sheets(sheet_id: str | None = None) -> int:
    """Vuelca el listado completo de adhesiones desde PostgreSQL a la pestaña 'Adhesiones'."""
    target_sheet_id = (sheet_id or GOOGLE_SHEET_ID).strip()
    if not target_sheet_id:
        logger.warning("GOOGLE_SHEET_ID no configurado; omitiendo sincronización de Sheets.")
        return 0

    conn = None
    cur = None
    try:
        conn = conectar_bd()
        cur = conn.cursor()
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
                COALESCE(d.firma_ruta_archivo, '')
            FROM profesional p
            JOIN isla ir ON ir.id_isla = p.id_isla_residencia
            LEFT JOIN documentacion_adjunta d ON d.id_profesional = p.id_profesional
            ORDER BY p.id_profesional ASC;
            """
        )
        filas_bd = cur.fetchall()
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
    ]
    valores = [cabecera] + [[str(c) if c is not None else "" for c in fila] for fila in filas_bd]

    sheets = obtener_servicio_sheets()
    sheets.spreadsheets().values().clear(
        spreadsheetId=target_sheet_id,
        range="Adhesiones!A:Z",
        body={},
    ).execute()
    sheets.spreadsheets().values().update(
        spreadsheetId=target_sheet_id,
        range="Adhesiones!A1",
        valueInputOption="USER_ENTERED",
        body={"values": valores},
    ).execute()
    logger.info("Google Sheet %s sincronizado con %d adhesiones.", target_sheet_id, len(filas_bd))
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

        return {
            "total_prof": total_prof,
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
        f"<b>Nuevas (últimas 24 h):</b> {len(nuevos)}</p>"
        f"{enlace_sheet}"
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

    msg = EmailMessage()
    msg["Subject"] = (
        f"[CHBC] Resumen diario adhesiones: {datos['total_prof']} total "
        f"(+{len(datos['nuevos_24h'])} en 24h)"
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
    except Exception as e:
        logger.exception("Error ejecutando /enviar-resumen-diario")
        raise HTTPException(status_code=500, detail=f"Error enviando resumen diario: {e}")