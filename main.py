import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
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


def conectar_bd():
    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL no está configurada. Defínela en el entorno o en el archivo local .env."
        )
    return psycopg2.connect(DATABASE_URL)


# ============================================================================
# FUNCIONES DE GOOGLE DRIVE
# ============================================================================
def obtener_servicio_drive():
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

    return build("drive", "v3", credentials=creds)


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
                acreditacion_nombre_archivo, acreditacion_ruta_archivo
            ) VALUES (%s, %s, %s, %s, %s, %s, %s);
            """,
            (
                id_prof,
                archivo_dni.get("name") or f"DNI_{dni_limpio}.pdf",
                dni_ruta,
                titulo_nombre,
                titulo_ruta,
                acred_nombre,
                acred_ruta,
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