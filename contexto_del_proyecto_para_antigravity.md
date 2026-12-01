# Contexto del Proyecto: Sistema de Adhesión - Colegio de Higienistas Bucodentales de Canarias

Este documento resume el estado actual del proyecto para continuar el desarrollo en **Antigravity**.

## 1. Objetivo del Proyecto
Automatizar la recogida de datos y documentación PDF del **Documento de Adhesión Individualizada** para la creación del Colegio Profesional de Higienistas Bucodentales de Canarias (Ref. Exp.: `04/2/AGR`).

Del formulario oficial solo se almacenan los datos de los **Apartados 1, 2 y 4**:
- **Apartado 1:** Datos de identificación del profesional.
- **Apartado 2:** Acreditación profesional y ejercicio en Canarias.
- **Apartado 4:** Documentación adjunta en formato PDF (DNI/NIE obligatorio + Título Oficial o Documento Acreditativo del ejercicio).

---

## 2. Arquitectura Elegida (Híbrida)
Se descartó mantener un `index.html` propio y se optó por **Tally** como frontend conectado a nuestro backend propio:

1. **Formulario Público (Frontend):** **Tally** (plan gratuito). Envía los datos mediante **Webhook (POST JSON)** al backend.
2. **Backend:** **Python 3.14** + **FastAPI** + **Uvicorn**.
   - Carpeta local del proyecto: `D:\01_Projects\web_adhesion\`
   - Entorno virtual: `venv`
   - Archivo principal: `main.py`
   - Librerías instaladas: `fastapi`, `uvicorn`, `python-multipart`, `psycopg2-binary`, `google-api-python-client`, `google-auth-httplib2`, `google-auth-oauthlib`. *(Pendiente instalar: `httpx` para descargar los PDFs desde las URLs que envía Tally).*
3. **Almacenamiento en la Nube:** **Google Drive** personal mediante Google Drive API (OAuth 2.0).
   - Carpeta raíz de Drive ID: `1t8ex3UXH58bM5Z_RgUHpJyb765IbhkFH`
   - Comportamiento requerido: Crear automáticamente una subcarpeta por cada solicitante con el formato `Nombre Apellidos - DNI` y guardar dentro los PDFs renombrados (`DNI_{dni}.pdf`, `TITULO_{dni}.pdf`, `ACREDITACION_{dni}.pdf`).
4. **Base de Datos:** **PostgreSQL** local (gestionada con pgAdmin 4, BD `adhesion_higienistas`, puerto `5432`).

---

## 3. Esquema de Base de Datos (PostgreSQL)
La base de datos ya está creada y probada en local con **4 tablas** y **3 tipos ENUM**:

### Tipos ENUM
- `tipo_titulacion_enum`: `'TS_LOGSE_LOE'`, `'TE_FP2'`, `'OTRA'`
- `situacion_profesional_enum`: `'CUENTA_AJENA'`, `'AUTONOMO'`, `'SCS_ADMIN'`, `'OTRA'`
- `censo_2015_enum`: `'SI'`, `'NO'`, `'NO_LO_SE'`

### Tablas
1. **`isla`**: Catálogo precargado (`id_isla` 1 al 8):
   `1: Gran Canaria`, `2: Tenerife`, `3: Lanzarote`, `4: Fuerteventura`, `5: La Palma`, `6: La Gomera`, `7: El Hierro`, `8: La Graciosa`.
2. **`profesional`** (Apartados 1 y 2):
   - `id_profesional` (PK), `dni_nie` (UNIQUE), `nombre_apellidos`, `fecha_nacimiento` (DATE), `domicilio_notificaciones`, `codigo_postal`, `localidad`, `id_isla_residencia` (FK -> `isla`), `telefono`, `email` (UNIQUE).
   - `tipo_titulacion`, `otra_titulacion_detalle` (obligatorio si `tipo_titulacion = 'OTRA'` vía `chk_otra_titulacion`), `centro_expedicion`, `anio_titulo` (CHECK `1950..año actual`), `situacion_profesional`, `detalle_situacion`, `inscrito_censo_2015`, `fecha_registro`.
3. **`profesional_isla_ejercicio`** (Relación N:M):
   - PK compuesta (`id_profesional`, `id_isla`) para registrar una o varias islas donde ejerce habitualmente.
4. **`documentacion_adjunta`** (Relación 1:1 con `profesional`):
   - `id_profesional` (PK, FK).
   - `dni_nombre_archivo`, `dni_ruta_archivo` (`NOT NULL`, siempre obligatorio).
   - `titulo_nombre_archivo`, `titulo_ruta_archivo` (Nullable).
   - `acreditacion_nombre_archivo`, `acreditacion_ruta_archivo` (Nullable).
   - **Reglas clave (`CHECK`):**
     - `chk_titulo_o_acreditacion`: Exige que al menos `titulo_ruta_archivo` o `acreditacion_ruta_archivo` no sea `NULL`.
     - `chk_titulo_completo` y `chk_acreditacion_completa`: Evitan guardar nombre sin ruta o viceversa.
   - En `*_ruta_archivo` se guarda el `webViewLink` devuelto por Google Drive.

---

## 4. Hitos Ya Completados y Notas Técnicas
- **PostgreSQL:** Tablas creadas y restricciones verificadas con inserciones de prueba en pgAdmin 4.
- **Google Drive API:** Proyecto creado en Google Cloud, API habilitada, pantalla de consentimiento OAuth configurada (modo Pruebas con usuario añadido), `credentials.json` descargado y `token.json` generado. La subida de archivos a Drive desde Python ya funciona.
- **Python 3.14 + FastAPI:** Se detectó un error de Pydantic v2 (`PydanticUserError`) al usar la sintaxis antigua `Optional[...] = File(None)`. Se solucionó usando `Annotated` (de `typing`).
- **Archivo para Tally:** Ya se generó `formulario_adhesion_tally.md` con las preguntas y opciones exactas para importar en Tally.

---

## 5. Próximos Pasos (Pendiente de Implementar)
1. **Configurar Tally:**
   - Importar `formulario_adhesion_tally.md` en Tally.
   - Restringir los 3 campos de subida de archivo únicamente a `.pdf`.
   - Configurar las 2 reglas de lógica condicional:
     1. Si `Titulación habilitante` = *"Otra titulación..."* -> mostrar y exigir `Especifica la titulación equivalente / homologada`.
     2. Si `¿Dispones de Título Oficial de Higienista Bucodental?` = *"No"* -> ocultar Título y hacer obligatorio `Documento acreditativo del ejercicio profesional`.
2. **Adaptar `main.py` para recibir el Webhook de Tally:**
   - Instalar `httpx` en el `venv`.
   - Implementar el endpoint `POST /webhook-tally` con:
     - Verificación criptográfica de la cabecera `Tally-Signature` usando `TALLY_SIGNING_SECRET`.
     - Respuesta inmediata `200 OK` y procesamiento en segundo plano con `BackgroundTasks` (para evitar timeouts de Tally mientras se suben archivos a Drive).
     - Mapeo de las respuestas de Tally (`DROPDOWN`, `MULTIPLE_CHOICE`, `CHECKBOXES`) a los IDs de `isla` y valores `ENUM` de PostgreSQL.
     - Descarga de los PDFs desde las URLs del JSON de Tally, creación de la subcarpeta `Nombre Apellidos - DNI` en Drive, subida de los archivos e inserción en PostgreSQL.
3. **Prueba End-to-End en Local:**
   - Exponer `http://localhost:8000` temporalmente con Cloudflare Tunnel (`cloudflared tunnel --url http://localhost:8000`).
   - Configurar la URL del túnel + `/webhook-tally` en Tally > *Integrations* > *Webhooks* y hacer un envío real de prueba.
4. **Paso a Producción (24/7):**
   - Migrar PostgreSQL a un servicio gestionado (Neon o Supabase) usando `DATABASE_URL` por variables de entorno.
   - Desplegar FastAPI (Render, Koyeb o Cloud Run) sin subir `credentials.json`, `token.json` ni contraseñas al repositorio.
   - Pasar la app de Google Cloud OAuth de *Pruebas* a *Producción* (con scope `drive.file`) para que el `refresh_token` no caduque cada 7 días.
   - Añadir manejo/registro de errores en segundo plano (por ejemplo, una tabla `errores_webhook` si alguien envía un DNI o email duplicado desde Tally).