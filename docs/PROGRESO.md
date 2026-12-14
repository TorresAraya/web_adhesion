# Progreso y Hoja de Ruta

Última actualización: **2026-12-11**

---

## Estado Actual
- **Fase activa:** **Proyecto en producción 24/7 verificado** (Fases 1, 2, 3 y 4 completadas).
- **Backend en producción:** `https://adhesion-chbc-461941631795.europe-west1.run.app` (`GET /health` y `POST /webhook-tally` con `Tally-Signature` y `run_in_threadpool` verificados).
- **Base de datos:** Neon (producción, conectada por MCP `postgres-neon` en modo solo lectura) y PostgreSQL local (`adhesion_higienistas`, conectado por MCP `postgres-adhesion`).

---

## Hoja de Ruta por Fases

### Fase 1: Base Local y Verificación (Completada)
- [x] Esquema PostgreSQL creado (4 tablas, 3 ENUMs, restricciones `CHECK` y `UNIQUE`).
- [x] Proyecto Google Cloud OAuth configurado (`credentials.json` y `token.json` generados, subida a Drive operativa).
- [x] Backend FastAPI inicial en `main.py` con sintaxis `Annotated` compatible con Python 3.14 / Pydantic v2.
- [x] Servidor MCP `postgres-adhesion` (`@bytebase/dbhub`) configurado en Antigravity y verificado.
- [x] Prueba end-to-end del endpoint `POST /enviar-adhesion` (creación de carpeta en Drive + inserción verificada en las 3 tablas de PostgreSQL).

### Fase 2: Integración con Tally (En curso)
- [x] Importar formulario en Tally (borrador `8NQxbz`).
- [x] Restringir los 3 campos de subida de archivo en Tally exclusivamente a `.pdf` (y configurar idioma `es`, `Año del título` `1950-2026`, y `Clínica / Centro o detalle` opcional).
- [x] Configurar las reglas de lógica condicional en Tally:
  1. Si `Titulación habilitante` = *"Otra titulación oficial equivalente / homologada"* -> mostrar y exigir `Especifica la titulación equivalente / homologada`.
  2. Si `¿Dispones de Título Oficial de Higienista Bucodental?` = *"Sí"* -> mostrar y exigir `Copia del Título Oficial`; si *"No"* -> exigir `Documento acreditativo del ejercicio profesional`.
- [x] Instalar `httpx` en el `venv`.
- [x] Implementar `POST /webhook-tally` en `main.py`:
  - Verificación criptográfica de cabecera `Tally-Signature` con `TALLY_SIGNING_SECRET`.
  - Respuesta inmediata `200 OK` + procesamiento en `BackgroundTasks`.
  - Mapeo de campos de Tally (`DROPDOWN`, `MULTIPLE_CHOICE`, `CHECKBOXES`) a IDs de `isla` y ENUMs de PostgreSQL.
  - Descarga de PDFs desde URLs de Tally -> creación de subcarpeta en Drive -> inserción en PostgreSQL.

### Fase 3: Prueba End-to-End con Tally en Local (Completada)
- [x] Exponer `http://localhost:8000` temporalmente con Cloudflare Tunnel (`cloudflared`).
- [x] Configurar el Webhook en Tally (`8NQxbz`) apuntando a `<url-tunel>/webhook-tally`.
- [x] Realizar envío real desde Tally y verificar carpeta en Drive + filas en PostgreSQL vía MCP (`q5yQxW2` -> `id_profesional = 3`, carpeta `AAAA - AAAAA547`).

### Fase 4: Paso a Producción (24/7 — Neon + Google Cloud Run)
- [x] Migrar configuración sensible (`DATABASE_URL`, `TALLY_SIGNING_SECRET`, `CARPETA_DRIVE_ID`, `GOOGLE_TOKEN_JSON`) a variables de entorno y crear `.gitignore`, `.dockerignore`, `.env.example`, `requirements.txt` y `Dockerfile`.
- [x] Crear tabla `errores_webhook` en local, generar `schema.sql` completo para Neon y añadir `GET /health` + registro automático de errores en `main.py`.
- [x] Crear BD en **Neon** y ejecutar `schema.sql`.
- [x] Pasar la app de Google Cloud OAuth de *Pruebas* a *Producción* (con scope `drive.file`) para que el `refresh_token` no caduque cada 7 días.
- [x] Desplegar FastAPI en **Google Cloud Run** (`https://adhesion-chbc-461941631795.europe-west1.run.app`, `europe-west1`) con las 4 variables de entorno (`DATABASE_URL`, `TALLY_SIGNING_SECRET`, `CARPETA_DRIVE_ID`, `GOOGLE_TOKEN_JSON`).
- [x] Actualizar el webhook de Tally (`mRLLyK`) a `https://adhesion-chbc-461941631795.europe-west1.run.app/webhook-tally` con `TALLY_SIGNING_SECRET`.
- [x] Realizar envío final de prueba en producción (sin túnel local) y verificar en Neon + Google Drive (`J1y4jvr` -> `id_profesional = 1`, *"Yoni"*, 0 errores).

### Fase 5: Reporte Diario por Correo y Google Sheets (Completada)
- [x] Implementar sincronización automática a Google Sheets (`GOOGLE_SHEET_ID`) y endpoint protegido `POST /enviar-resumen-diario` (Gmail SMTP + `X-Cron-Secret`) en `main.py`.
- [x] Habilitar Google Sheets API + Cloud Scheduler API, crear el Sheet `Adhesiones CHBC (Solo Lectura)` (`1w2e3wwWMxIkrev7Tuup7lVXycyDMKfYJ_XNyuxIZNTw`), sincronizar desde Neon y actualizar `GOOGLE_SHEET_ID` + `CRON_SECRET` en Cloud Run.
- [x] Configurar variables SMTP (`SMTP_USER`, `SMTP_APP_PASSWORD`, `RESUMEN_EMAILS`) en Cloud Run (`adhesion-chbc-00008-dx8`), crear el trabajo diario `resumen-diario-adhesiones-chbc` en Cloud Scheduler (`0 9 * * * Atlantic/Canary`) y verificar el envío real de correo (`200 OK`, 2 destinatarios, 2 filas sincronizadas).

---

## Bitácora de Sesiones
- **2026-12-01 / 2026-12-02:**
  - Configurado MCP `postgres-adhesion` con `@bytebase/dbhub` nativo en Windows.
  - Ejecutada prueba end-to-end sobre `POST /enviar-adhesion` (`id_profesional = 2`, carpeta `Laura Santana Morales - 78451236M` en Drive y verificación de inserción vía MCP).
  - Creada la estructura de documentación persistente (`docs/OBJETIVOS.md`, `docs/PILARES_Y_ARQUITECTURA.md`, `docs/PROGRESO.md`) y reglas obligatorias en `AGENTS.md`.
  - Añadido el servidor MCP oficial de Tally (`https://api.tally.so/mcp`, API Key) en `mcp_config.json`.
  - Auditado y configurado el borrador `8NQxbz` en Tally vía MCP: filtro `.pdf` en los 3 `FILE_UPLOAD`, rango `1950-2026` en `Año del título`, `Clínica / Centro o detalle` opcional, idioma `es` y las 3 reglas de lógica condicional.
  - Implementado `POST /webhook-tally` en `main.py`, instalado `cloudflared`, creado el webhook `mRLLyK` en Tally y completada la prueba End-to-End real (`q5yQxW2` -> carpeta `AAAA - AAAAA547` en Drive + `id_profesional = 3` en PostgreSQL).
  - Desplegado en producción 24/7: **Neon** (`schema.sql`), **Google Cloud OAuth** en Producción (nuevo `token.json`), **Google Cloud Run** (`https://adhesion-chbc-461941631795.europe-west1.run.app`), webhook Tally actualizado con `Tally-Signature` y configurado MCP `postgres-neon` en modo solo lectura.
  - Instalado Google Cloud CLI (`594.0.1`), autenticado sobre `adhesion-higienistas` y configurado el servidor MCP oficial `gcloud` (`@google-cloud/gcloud-mcp`).
  - Implementada Fase 5: Google Sheets `Adhesiones CHBC (Solo Lectura)` (`1w2e3wwWMxIkrev7Tuup7lVXycyDMKfYJ_XNyuxIZNTw`) sincronizado automáticamente y correo diario 09:00 (`Atlantic/Canary`) vía Cloud Scheduler + Gmail SMTP a `torresaraya@outlook.com` y `joni.tr@gmail.com`. Limpiados todos los registros de prueba.
  - **2026-12-03:** Actualizado y publicado el formulario Tally `8NQxbz` fiel al PDF oficial (cabecera institucional Exp. `04/2/AGR`, Apartado 3 Manifestación Expresa, Apartado 5 RGPD/LOPDGDD, Apartado 6 Lugar/Fecha/Firma `SIGNATURE`, página de confirmación y estética azul marino `#1B365D`, conservando intactos todos los títulos leídos por el webhook). Regla condicional añadida para `Clínica / Centro o detalle` (solo visible/obligatorio con opción A).
  - **2026-12-03 (Firma Digital / AutoFirma):** Creado `pdf_adhesion.py` (`reportlab`) que genera el PDF oficial de 2 páginas relleno listo para AutoFirma/Certificado Digital, conectado en `main.py` para guardarlo en Drive (`ADHESION_PENDIENTE_FIRMA_{dni}.pdf`) y enviarlo automáticamente por correo al solicitante. Añadida columna `firma_ruta_archivo` en Neon/local y columna `Firma dibujada (Drive)` en Google Sheets, más página de confirmación actualizada en Tally.
  - **2026-12-03 (Cierre 100% automático de firma):** Cambiado remitente SMTP oficial a `Comisión Gestora / Promotora CHBC <higienistascanarias@gmail.com>`, eliminadas todas las referencias a Asociación/HIDES, e implementado el flujo completo 24/7 `/subir-firma/{token}` (botón directo en el correo -> subida de `ADHESION_FIRMADA_{dni}.pdf` -> borrado automático de `ADHESION_PENDIENTE_FIRMA_{dni}.pdf` -> actualización de `estado_firma = FIRMADO` en Neon, Google Sheets y resumen diario).
  - **2026-12-07 (Auditoría webhook e idempotencia):** Auditados 12/12 envíos de Tally vs Neon (100% guardados, 10/12 firmados con AutoFirma). Añadida columna `tally_submission_id` (`UNIQUE`) en Neon, local y `schema.sql` + idempotencia en `main.py` para ignorar reintentos de Tally sin ensuciar `errores_webhook`, y limpiados los 10 falsos errores históricos.
  - **2026-12-14 (Sincronización bidireccional Sheets -> Neon):** Recuperados del historial de revisiones del Sheet (`rev=394`) los 9 cambios manuales revertidos (IDs 8, 9, 11, 34, 35, 40, 42, 44, 47) y consolidados en Neon (`36 FIRMADO`, `0 FIRMADO_REVISAR`, `7 PENDIENTE`). Implementado `_absorber_cambios_manuales_sheets()` en `main.py` y acotado el borrado a `Adhesiones!A:Y` para no volver a revertir ediciones manuales ni notas en `Z+`.
  - **2026-12-14 (Integridad 100% + Validación Capa 1):** Restauradas en Neon las 3 profesionales faltantes de Tally+Drive (*María Elizabeth Quintero*, *Paula Dolores Rodríguez*, *Erasmy Bolaños*) + alta de *Nuria Gomez Puche* (`47` totales = `46` Tally + `1` manual). Implementada validación Capa 1 (`pypdf` + `SHA-256`) en `documentacion_adjunta.validacion_docs` con columna `Validación docs` en Sheets y alertas `DOC_REVISAR` en `Incidencias`.
  - **2026-12-03 (Hardening pre-producción):** Eliminados `/enviar-adhesion`, `GET /`, `CORS *` y Swagger (`/docs`, `/redoc`, `/openapi.json`); `verificar_firma_tally()` pasado a *fail-closed*; `sincronizar_google_sheets()` protegido con `threading.Lock` y `valueInputOption="RAW"`; lectura acotada a `15 MB + 1 B`, botón anti-doble-clic, `UPDATE` atómico (`estado_firma <> 'FIRMADO'`) y cabeceras `Referrer-Policy: no-referrer` / `X-Content-Type-Options: nosniff` en `/subir-firma/{token}`; fallos de generación/envío de correo del PDF registrados en `errores_webhook`. Desplegada revisión `adhesion-chbc-00016-psl` en Cloud Run con `--concurrency=10` y `--memory=1Gi`.
  - **2026-12-03 (Paralelización webhook + puesta a 0):** Paralelizadas con `ThreadPoolExecutor` las descargas desde Tally, generación del PDF, subidas a Google Drive y envío SMTP + Google Sheets en `procesar_envio_tally` (con `cache_discovery=False`) para bajar la latencia por debajo del timeout de ~10 s de Tally y eliminar reintentos duplicados. Desplegada revisión `adhesion-chbc-00017-67n`; Neon, PostgreSQL local y Google Sheets reseteados a `0` (`RESTART IDENTITY`).
  - **2026-12-03 (Exportador probatorio Gobierno de Canarias):** Creado `exportar_paquete_gobierno.py` (instalado `openpyxl` en `venv` y añadido `exportaciones/` a `.gitignore`) para generar en cualquier momento el paquete oficial de entrega del Exp. `04/2/AGR` desde Neon + Google Drive: descarga bit a bit de PDFs originales preservando firmas PAdES (con detector automático de firma incrustada), Excel `.xlsx` con enlaces locales relativos y hoja estadística, CSV, PDF de Memoria Técnica, PDF de Relación Nominal apaisado, manifiesto `SHA-256` y empaquetado `.zip` opcional. Verificado con prueba sintética end-to-end.
  - **2026-12-08 (Auditoría de firmas y bloqueo de borradores sin firmar — Opción A):** Auditados los 15 PDFs en estado `FIRMADO` en Drive (7 PAdES válidos, 5 modificados/anotados sin PAdES y 3 borradores originales sin firmar: IDs 3, 5 y 14). Implementada en `main.py` la validación automática `analizar_pdf_firma()` en `POST /subir-firma/{token}` que rechaza (HTTP 400) cualquier borrador sin firmar (por `sha256Checksum` del borrador en Drive y huella ReportLab intacta), clasifica automáticamente `FIRMADO` (PAdES) vs `FIRMADO_REVISAR` (escaneado/modificado sin PAdES), renombra el adjunto del correo a `SIN_FIRMAR_Adhesion_{dni}.pdf`, añade aviso + checkbox de confirmación en `/subir-firma/{token}`, incorpora tabla dedicada de casos `FIRMADO_REVISAR` en el correo diario y actualiza `exportar_paquete_gobierno.py`. Reclasificados los registros históricos en Neon (`IDs 7, 9, 13, 16, 17` -> `FIRMADO_REVISAR`; `IDs 3, 5, 14` -> `PENDIENTE`), desplegada revisión `adhesion-chbc-00020-4xd` en Cloud Run y verificado el envío de correo de resumen diario + sincronización de Google Sheets.
  - **2026-12-10 / 2026-12-11 (Limpieza, auditoría visual y hoja de Incidencias en tiempo real):** Eliminados por solicitud expresa los registros IDs `3` (Erasmy Bolaños), `21` (Paula Dolores Rodríguez), `37` (María Elizabeth Quintero) y `25` (Pablo Elio Díaz González, `43624621S`, borrado completo en Neon, Drive, Tally y resincronización de Google Sheets). Auditados visualmente los 15 PDFs en `FIRMADO_REVISAR` y validados 12 a `FIRMADO` (IDs `7, 13, 16, 17, 18, 19, 22, 23, 26, 32, 33, 40`). Añadida en `main.py` la pestaña **`Incidencias`** sincronizada en tiempo real en Google Sheets (`FIRMA_REVISAR`, `FIRMA_PENDIENTE`, `ERROR_SUBIDA_FIRMA` y `ERROR_WEBHOOK`) más registro automático en `errores_webhook` de intentos rechazados en `POST /subir-firma/{token}`. Desplegada revisión `adhesion-chbc-00021-pmp` en Cloud Run.
