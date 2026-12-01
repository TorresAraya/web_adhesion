# Objetivos y Alcance del Proyecto

## 1. Propósito
Automatizar la recogida de datos personales, acreditación profesional y documentación en PDF del **Documento de Adhesión Individualizada** para la creación del **Colegio Profesional de Higienistas Bucodentales de Canarias** (Ref. Exp.: `04/2/AGR`).

El objetivo es sustituir el proceso manual por un flujo fiable, trazable y sin fricción para las personas solicitantes, almacenando:
- Los datos estructurados en **PostgreSQL** (con integridad referencial y validaciones).
- Los documentos PDF organizados automáticamente por solicitante en **Google Drive**.

---

## 2. Alcance Funcional (Qué se recoge)
Del formulario oficial de adhesión se almacenan exclusivamente los **Apartados 1, 2 y 4**:

1. **Apartado 1 — Datos de identificación:**
   - DNI/NIE (único), nombre y apellidos, fecha de nacimiento, domicilio a efectos de notificaciones, código postal, localidad, isla de residencia, teléfono y correo electrónico (único).
2. **Apartado 2 — Acreditación profesional y ejercicio en Canarias:**
   - Titulación habilitante (`TS_LOGSE_LOE`, `TE_FP2`, `OTRA` + detalle obligatorio si es `OTRA`), centro de expedición, año del título, situación profesional (`CUENTA_AJENA`, `AUTONOMO`, `SCS_ADMIN`, `OTRA` + detalle), inscripción en el Censo 2015 (`SI`, `NO`, `NO_LO_SE`) e isla(s) donde ejerce habitualmente (relación N:M).
3. **Apartado 4 — Documentación adjunta (solo PDF):**
   - **Obligatorio:** DNI/NIE (`DNI_{dni}.pdf`).
   - **Al menos uno obligatorio:** Título Oficial (`TITULO_{dni}.pdf`) o Documento Acreditativo del ejercicio profesional (`ACREDITACION_{dni}.pdf`).

### Fuera de alcance
- No se mantiene un frontend HTML propio en producción (`index.html` queda solo como prototipo inicial; el formulario público se gestiona en **Tally**).
- No se implementa autenticación de usuarios ni panel de administración web en esta fase (la consulta y gestión se realiza directamente sobre PostgreSQL y Google Drive).

---

## 3. Criterios de Éxito por Fase
- **Fase 1 (Base local — Completada):** Base de datos PostgreSQL operativa con restricciones verificadas, subida automática a Google Drive funcional y MCP de PostgreSQL conectado.
- **Fase 2 (Integración Tally):** Formulario publicado en Tally con lógica condicional y endpoint `POST /webhook-tally` recibiendo envíos de forma segura (`Tally-Signature`) y asíncrona (`BackgroundTasks`).
- **Fase 3 (Validación End-to-End):** Envío real desde Tally a través de túnel temporal (`cloudflared`) que cree la carpeta en Drive y guarde los registros en PostgreSQL sin errores.
- **Fase 4 (Producción 24/7):** Backend desplegado en la nube, PostgreSQL gestionado con `DATABASE_URL`, Google OAuth en modo Producción (sin caducidad de token a los 7 días) y registro persistente de errores de webhook.
