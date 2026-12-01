# Reglas del Proyecto — Sistema de Adhesión (CHBC)

## 1. Lectura Obligatoria Antes de Trabajar
**OBLIGATORIO:** Antes de responder, proponer cambios, editar código o ejecutar consultas sobre la base de datos en cualquier nueva conversación o cuando falte contexto, **debes leer estos tres documentos** en orden:
1. `docs/OBJETIVOS.md` — Propósito, alcance funcional y criterios de éxito.
2. `docs/PILARES_Y_ARQUITECTURA.md` — Arquitectura, esquema de PostgreSQL y decisiones técnicas (ADR).
3. `docs/PROGRESO.md` — Estado actual, tareas pendientes y bitácora de sesiones.

No asumas decisiones ya tomadas ni reinventes componentes que ya están definidos en esos documentos.

---

## 2. Mantenimiento Continuo de la Documentación
- Al finalizar cualquier tarea relevante, cambio de arquitectura, modificación de esquema SQL o hito completado, **actualiza `docs/PROGRESO.md`** (marcando checkboxes y añadiendo una entrada breve en la Bitácora de Sesiones).
- Si cambia alguna decisión técnica, tabla, ENUM o integración, **actualiza también `docs/PILARES_Y_ARQUITECTURA.md`**.

---

## 3. Reglas Técnicas y de Seguridad
- **Python 3.14 + FastAPI (Pydantic v2):** Usar siempre `Annotated[tipo, Form()/File()]` para parámetros de formulario y archivos.
- **Validaciones antes de efectos externos:** Comprobar duplicados (`dni_nie`, `email`) y formato `.pdf` antes de subir archivos a Google Drive.
- **Base de datos:** Usar el servidor MCP `postgres-adhesion` (`execute_sql`, `search_objects`) para inspeccionar esquema y verificar datos en local. Nunca borrar o alterar registros reales sin confirmación explícita del usuario.
- **Secretos y credenciales:** Nunca subir ni exponer `credentials.json`, `token.json`, `.env`, `TALLY_SIGNING_SECRET` ni contraseñas en código de producción o repositorios.
- **Idioma:** Comunicarse y documentar en español.
