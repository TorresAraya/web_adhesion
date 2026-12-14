# Pilares del Proyecto y Arquitectura

Este documento define las decisiones técnicas fundamentales, la arquitectura del sistema y el esquema de base de datos.

---

## 1. Pilares Arquitectónicos (Arquitectura Híbrida)

1. **Frontend Público — Tally (plan gratuito):**
   - Recoge las respuestas y los archivos PDF del solicitante.
   - Envía los datos al backend mediante **Webhook (`POST` JSON)** firmado con cabecera `Tally-Signature`.
   - *Decisión:* Se descartó mantener `index.html` propio para evitar costes de mantenimiento de UI, validaciones visuales y hosting de formularios públicos.

2. **Backend — Python 3.14 + FastAPI + Uvicorn:**
   - Carpeta local: `D:\01_Projects\web_adhesion\`
   - Entorno virtual: `venv`
   - Archivo principal: `main.py`
   - Dependencias actuales: `fastapi`, `uvicorn`, `python-multipart`, `psycopg2-binary`, `google-api-python-client`, `google-auth-httplib2`, `google-auth-oauthlib`.
   - Pendiente de añadir: `httpx` (para descargar los PDFs desde las URLs temporales enviadas por Tally).

3. **Almacenamiento Documental — Google Drive API (OAuth 2.0):**
   - Carpeta raíz en Drive (ID): `1t8ex3UXH58bM5Z_RgUHpJyb765IbhkFH`
   - Scope: `https://www.googleapis.com/auth/drive.file`
   - Estructura automática por solicitante:
     - Subcarpeta: `Nombre Apellidos - DNI`
     - Archivos renombrados: `DNI_{dni}.pdf`, `TITULO_{dni}.pdf`, `ACREDITACION_{dni}.pdf`
   - En base de datos se guarda el `webViewLink` devuelto por Drive.
5. **`errores_webhook`** (auditoría de fallos en segundo plano):
   - `id_error` (PK), `submission_id`, `dni_nie`, `email`, `motivo`, `payload_json` (`JSONB`), `fecha_error`.

4. **Base de Datos — PostgreSQL:**
   - Local: BD `adhesion_higienistas` en `localhost:5432` (gestionada con pgAdmin 4 y accesible para agentes vía MCP `postgres-adhesion`).
   - Producción (elegida): **Neon** (plan Free) inicializada con `schema.sql` y conectada mediante `DATABASE_URL`.
   - Hosting Backend (producción activa): **Google Cloud Run** (`https://adhesion-chbc-461941631795.europe-west1.run.app`, región `europe-west1`, conectado a GitHub `TorresAraya/web_adhesion`, empaquetado con `Dockerfile`, credenciales OAuth inyectadas vía `GOOGLE_TOKEN_JSON`, firma `Tally-Signature` activa y health check en `GET /health`).
   - **Lectura sencilla, reportes y firma electrónica (AutoFirma):**
     - **Google Sheets** (`GOOGLE_SHEET_ID`, creado por la app bajo el mismo scope `drive.file`): sincronización inteligente bidireccional en columnas de gestión (`Estado firma` y enlaces `https://drive.google.com/` pegados manualmente se absorben primero hacia Neon antes de volcar `Adhesiones!A:Y` e `Incidencias`, preservando cualquier nota manual a partir de la columna `Z`).
     - **Resumen diario por correo** (`POST /enviar-resumen-diario`, protegido con `X-Cron-Secret`): disparado por **Google Cloud Scheduler** y enviado vía Gmail SMTP SSL (`SMTP_USER`, `SMTP_APP_PASSWORD`, `RESUMEN_EMAILS`).
     - **Generación de PDF oficial para AutoFirma (`pdf_adhesion.py`, `reportlab`) y subida automática (`/subir-firma/{token}`):** al recibir un envío en `POST /webhook-tally`, el backend genera el PDF oficial de 2 páginas rellenado, guarda `ADHESION_PENDIENTE_FIRMA_{dni}.pdf` en Drive y envía un correo desde `higienistascanarias@gmail.com` con el PDF adjunto y un botón personal `https://adhesion-chbc-...run.app/subir-firma/{token}`. Al subir el PDF firmado, el backend guarda `ADHESION_FIRMADA_{dni}.pdf`, borra el borrador pendiente de Drive, cambia `estado_firma` a `FIRMADO` en Neon y actualiza Google Sheets al instante.

5. **Herramientas de Desarrollo (MCP):**
   - Configurados en `C:\Users\Charlie\.gemini\config\mcp_config.json`:
     - **`postgres-adhesion`:** **DBHub** (`@bytebase/dbhub@latest` vía `npx.cmd` nativo en Windows, sin Docker ni WSL). Expone `execute_sql` (lectura y escritura) y `search_objects` sobre la BD local `adhesion_higienistas`.
     - **`postgres-neon`:** **DBHub** en **modo solo lectura (`readonly = true` vía `dbhub-neon.toml`)** conectado a la BD de producción en **Neon**.
     - **`tally`:** Servidor MCP oficial de Tally (`https://api.tally.so/mcp`, transporte Streamable HTTP autenticado con API Key en `mcp_config.json`) para gestionar formularios, envíos y webhooks directamente.
     - **`gcloud`:** Servidor MCP oficial de Google Cloud (`@google-cloud/gcloud-mcp` vía `npx.cmd`) autenticado sobre el proyecto `adhesion-higienistas`.

---

## 2. Esquema de Base de Datos (PostgreSQL)

### Tipos ENUM
- `tipo_titulacion_enum`: `'TS_LOGSE_LOE'`, `'TE_FP2'`, `'OTRA'`
- `situacion_profesional_enum`: `'CUENTA_AJENA'`, `'AUTONOMO'`, `'SCS_ADMIN'`, `'OTRA'`
- `censo_2015_enum`: `'SI'`, `'NO'`, `'NO_LO_SE'`

### Tablas
1. **`isla`** (catálogo precargado, `id_isla` 1..8):
   - `1`: Gran Canaria · `2`: Tenerife · `3`: Lanzarote · `4`: Fuerteventura · `5`: La Palma · `6`: La Gomera · `7`: El Hierro · `8`: La Graciosa.
2. **`profesional`** (Apartados 1 y 2):
   - `id_profesional` (PK), `dni_nie` (`UNIQUE`), `nombre_apellidos`, `fecha_nacimiento` (`DATE`), `domicilio_notificaciones`, `codigo_postal`, `localidad`, `id_isla_residencia` (FK -> `isla`), `telefono`, `email` (`UNIQUE`).
   - `tipo_titulacion`, `otra_titulacion_detalle` (obligatorio si `tipo_titulacion = 'OTRA'` vía `chk_otra_titulacion`), `centro_expedicion`, `anio_titulo` (`CHECK 1950..año actual`), `situacion_profesional`, `detalle_situacion`, `inscrito_censo_2015`, `tally_submission_id` (`UNIQUE`, para idempotencia ante reintentos de Tally), `fecha_registro`.
3. **`profesional_isla_ejercicio`** (N:M):
   - PK compuesta (`id_profesional`, `id_isla`).
4. **`documentacion_adjunta`** (1:1 con `profesional`):
   - `id_profesional` (PK, FK).
   - `dni_nombre_archivo`, `dni_ruta_archivo` (`NOT NULL`).
   - `titulo_nombre_archivo`, `titulo_ruta_archivo` (nullable).
   - `acreditacion_nombre_archivo`, `acreditacion_ruta_archivo` (nullable).
   - `firma_ruta_archivo` (nullable, enlace de Google Drive a `FIRMA_{dni}.png` dibujada en Tally).
   - `carpeta_drive_id`, `adhesion_pendiente_drive_id`, `adhesion_firmada_ruta_archivo`, `estado_firma` (`PENDIENTE` / `FIRMADO` [PAdES] / `FIRMADO_REVISAR` [modificado/escaneado sin PAdES]), `token_firma` (`UNIQUE`), `fecha_firma_recibida`.
   - Restricciones `CHECK`:
     - `chk_titulo_o_acreditacion`: al menos `titulo_ruta_archivo` o `acreditacion_ruta_archivo` debe ser no nulo.
     - `chk_titulo_completo` y `chk_acreditacion_completa`: evitan guardar nombre sin ruta o viceversa.

---

## 3. Registro de Decisiones Técnicas (ADR)
- **FastAPI + Pydantic v2 en Python 3.14:** Usar siempre `Annotated[tipo, Form()/File()]` en lugar de `Optional[...] = File(None)` para evitar `PydanticUserError`.
- **MCP en Windows:** Se eligió `@bytebase/dbhub` nativo vía `npx.cmd` porque `crystaldba/postgres-mcp` requiere `pglast==7.2.0` (sin wheel compatible en Windows nativo) y se prefirió no depender de Docker Desktop.
- **Procesamiento en Cloud Run (Tally):** En Cloud Run con facturación *Basada en solicitudes*, la CPU se congela al enviar la respuesta HTTP. Por ello `POST /webhook-tally` ejecuta `procesar_envio_tally` dentro de `run_in_threadpool` antes de devolver `200 OK` (~5 s frente a los 30 s de timeout de Tally), garantizando que Drive y Neon completen siempre la operación.
- **Secretos:** Actualmente `DB_CONFIG` en `main.py` contiene credenciales locales de desarrollo; antes de pasar a repositorio remoto o producción debe migrarse a variables de entorno (`.env` excluido de Git) y jamás subir `credentials.json` ni `token.json`.
