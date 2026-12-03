"""Generador del PDF oficial de 2 páginas del Documento de Adhesión Individualizada (CHBC).

Produce un PDF A4 listo para firmar con Certificado Digital / AutoFirma (o imprimir y firmar a mano),
fiel al diseño institucional del Expediente 04/2/AGR.
"""

from datetime import datetime
import io
from typing import Any
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph

NAVY = colors.HexColor("#1B365D")
LIGHT_BG = colors.HexColor("#EDF2F7")
FIELD_BG = colors.HexColor("#F1F5F9")
BORDER = colors.HexColor("#94A3B8")
TEXT_DARK = colors.HexColor("#111827")
TEXT_MUTED = colors.HexColor("#475569")

MESES_ES = {
    1: "enero",
    2: "febrero",
    3: "marzo",
    4: "abril",
    5: "mayo",
    6: "junio",
    7: "julio",
    8: "agosto",
    9: "septiembre",
    10: "octubre",
    11: "noviembre",
    12: "diciembre",
}


def _dibujar_cabecera(c: canvas.Canvas, pagina: int) -> None:
    w, h = A4
    banner_h = 21 * mm
    c.setFillColor(NAVY)
    c.rect(0, h - banner_h, w, banner_h, fill=1, stroke=0)

    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 11.5)
    c.drawString(16 * mm, h - 9.5 * mm, "ASOCIACIÓN DE HIGIENISTAS DENTALES DE CANARIAS")

    c.setFont("Helvetica", 8)
    c.drawString(
        16 * mm,
        h - 15.5 * mm,
        "Comisión Gestora / Promotora  |  C/ Fayna, n.º 35 – 35018 Las Palmas de Gran Canaria",
    )

    c.setFont("Helvetica", 8.5)
    c.drawRightString(w - 16 * mm, h - 9.5 * mm, "Ref. Exp.: 04/2/AGR")
    c.drawRightString(w - 16 * mm, h - 15.5 * mm, f"Página {pagina} de 2")


def _dibujar_barra_seccion(c: canvas.Canvas, y: float, titulo: str) -> float:
    w, _ = A4
    bar_h = 7 * mm
    c.setFillColor(NAVY)
    c.rect(16 * mm, y - bar_h, w - 32 * mm, bar_h, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(19 * mm, y - 5 * mm, titulo)
    return y - bar_h - 4 * mm


def _dibujar_campo(
    c: canvas.Canvas,
    x: float,
    y: float,
    label: str,
    valor: str,
    ancho_total: float,
    ancho_label: float,
    alto: float = 6 * mm,
) -> None:
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(x, y - 4.3 * mm, label)

    box_x = x + ancho_label
    box_w = max(10 * mm, ancho_total - ancho_label)
    c.setFillColor(FIELD_BG)
    c.setStrokeColor(BORDER)
    c.setLineWidth(0.6)
    c.rect(box_x, y - alto, box_w, alto, fill=1, stroke=1)

    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica", 8.5)
    texto = (valor or "").strip()
    max_chars = max(8, int(box_w / (1.85 * mm)))
    if len(texto) > max_chars:
        texto = texto[: max_chars - 1] + "…"
    c.drawString(box_x + 2 * mm, y - 4.3 * mm, texto)


def _dibujar_checkbox(
    c: canvas.Canvas,
    x: float,
    y: float,
    marcado: bool,
    texto: str,
    font: str = "Helvetica",
    size: float = 8.3,
) -> None:
    box = 3.8 * mm
    c.setStrokeColor(NAVY)
    c.setLineWidth(0.9)
    c.setFillColor(colors.white)
    c.rect(x, y - box, box, box, fill=1, stroke=1)
    if marcado:
        c.setFillColor(NAVY)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawCentredString(x + box / 2, y - box + 0.7 * mm, "X")

    c.setFillColor(TEXT_DARK)
    c.setFont(font, size)
    c.drawString(x + box + 2.2 * mm, y - box + 0.8 * mm, texto)


def _dibujar_parrafo(
    c: canvas.Canvas, x: float, y_top: float, ancho: float, texto_html: str, size: float = 8.2, leading: float = 11.2
) -> float:
    style = ParagraphStyle(
        "body",
        fontName="Helvetica",
        fontSize=size,
        leading=leading,
        textColor=TEXT_DARK,
    )
    p = Paragraph(texto_html, style)
    _, h = p.wrap(ancho, 200 * mm)
    p.drawOn(c, x, y_top - h)
    return y_top - h


def _parsear_fecha_firma(fecha_str: str | None) -> tuple[str, str, str]:
    dt = None
    if fecha_str:
        for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
            try:
                dt = datetime.strptime(fecha_str.strip()[:10], fmt)
                break
            except ValueError:
                pass
    if dt is None:
        dt = datetime.now(ZoneInfo("Atlantic/Canary"))
    return str(dt.day), MESES_ES[dt.month], str(dt.year)


def generar_pdf_adhesion(datos: dict[str, Any]) -> bytes:
    """Genera el PDF de 2 páginas del Documento de Adhesión Individualizada relleno y listo para firmar."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    margen = 16 * mm
    ancho_util = w - 2 * margen

    # =========================================================================
    # PÁGINA 1
    # =========================================================================
    _dibujar_cabecera(c, pagina=1)

    # Caja de título oficial
    y = h - 26 * mm
    titulo_h = 20 * mm
    c.setFillColor(LIGHT_BG)
    c.setStrokeColor(BORDER)
    c.setLineWidth(0.7)
    c.roundRect(margen, y - titulo_h, ancho_util, titulo_h, 2 * mm, fill=1, stroke=1)

    c.setFillColor(NAVY)
    c.setFont("Helvetica-Bold", 10.2)
    c.drawCentredString(w / 2, y - 6 * mm, "DOCUMENTO DE ADHESIÓN INDIVIDUALIZADA A LA INICIATIVA DE CREACIÓN DEL")
    c.drawCentredString(w / 2, y - 10.8 * mm, "COLEGIO PROFESIONAL DE HIGIENISTAS BUCODENTALES DE CANARIAS")

    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.3)
    c.drawCentredString(
        w / 2,
        y - 15 * mm,
        "Expediente de tramitación del Anteproyecto de Ley de creación del Colegio Profesional de Higienistas Bucodentales de Canarias",
    )
    c.drawCentredString(
        w / 2,
        y - 18.4 * mm,
        "Dirección General de Transparencia y Participación Ciudadana del Gobierno de Canarias (Ref.: 04/2/AGR | Salida N.º General: 850471/2026)",
    )

    # --- SECCIÓN 1 ---
    y = y - titulo_h - 5 * mm
    y = _dibujar_barra_seccion(c, y, "1. DATOS DE IDENTIFICACIÓN DEL/DE LA PROFESIONAL")

    _dibujar_campo(c, margen, y, "Nombre y Apellidos:", datos.get("nombre_apellidos", ""), ancho_util, 35 * mm)
    y -= 8.2 * mm

    _dibujar_campo(c, margen, y, "DNI / NIE:", datos.get("dni_nie", ""), 82 * mm, 19 * mm)
    _dibujar_campo(c, margen + 86 * mm, y, "Fecha de nacimiento:", datos.get("fecha_nacimiento", ""), ancho_util - 86 * mm, 35 * mm)
    y -= 8.2 * mm

    _dibujar_campo(c, margen, y, "Domicilio (notificaciones):", datos.get("domicilio_notificaciones", ""), ancho_util, 43 * mm)
    y -= 8.2 * mm

    _dibujar_campo(c, margen, y, "Código Postal:", datos.get("codigo_postal", ""), 48 * mm, 24 * mm)
    _dibujar_campo(c, margen + 51 * mm, y, "Localidad:", datos.get("localidad", ""), 70 * mm, 18 * mm)
    _dibujar_campo(c, margen + 124 * mm, y, "Isla:", datos.get("isla_residencia", ""), ancho_util - 124 * mm, 10 * mm)
    y -= 8.2 * mm

    _dibujar_campo(c, margen, y, "Teléfono de contacto:", datos.get("telefono", ""), 76 * mm, 35 * mm)
    _dibujar_campo(c, margen + 80 * mm, y, "Correo electrónico:", datos.get("email", ""), ancho_util - 80 * mm, 32 * mm)
    y -= 10 * mm

    # --- SECCIÓN 2 ---
    y = _dibujar_barra_seccion(c, y, "2. ACREDITACIÓN PROFESIONAL Y EJERCICIO EN CANARIAS")

    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.4)
    c.drawString(margen, y - 3 * mm, "Titulación habilitante (opción seleccionada):")
    y -= 5.8 * mm

    tipo_tit = datos.get("tipo_titulacion", "")
    _dibujar_checkbox(c, margen + 2 * mm, y, tipo_tit == "TS_LOGSE_LOE", "Técnico Superior en Higiene Bucodental (LOGSE / LOE)")
    y -= 5.5 * mm
    _dibujar_checkbox(c, margen + 2 * mm, y, tipo_tit == "TE_FP2", "Técnico Especialista en Higiene Bucodental (FP II)")
    y -= 5.5 * mm
    _dibujar_checkbox(c, margen + 2 * mm, y, tipo_tit == "OTRA", "Otra titulación oficial equivalente / homologada:")
    if tipo_tit == "OTRA":
        _dibujar_campo(
            c,
            margen + 77 * mm,
            y + 1.2 * mm,
            "",
            datos.get("otra_titulacion_detalle") or "",
            ancho_util - 77 * mm,
            0,
            alto=5.4 * mm,
        )
    else:
        _dibujar_campo(c, margen + 77 * mm, y + 1.2 * mm, "", "", ancho_util - 77 * mm, 0, alto=5.4 * mm)
    y -= 7.5 * mm

    centro_anio = f"{datos.get('centro_expedicion', '')} ({datos.get('anio_titulo', '')})"
    _dibujar_campo(c, margen, y, "Centro de expedición y año del título:", centro_anio, ancho_util, 60 * mm)
    y -= 9 * mm

    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.4)
    c.drawString(margen, y - 3 * mm, "Situación profesional actual en la Comunidad Autónoma de Canarias:")
    y -= 5.8 * mm

    sit = datos.get("situacion_profesional", "")
    det_sit = datos.get("detalle_situacion") or ""
    _dibujar_checkbox(c, margen + 2 * mm, y, sit == "CUENTA_AJENA", "Ejerciente por cuenta ajena (Clínica / Centro):")
    _dibujar_campo(
        c,
        margen + 72 * mm,
        y + 1.2 * mm,
        "",
        det_sit if sit == "CUENTA_AJENA" else "",
        ancho_util - 72 * mm,
        0,
        alto=5.4 * mm,
    )
    y -= 5.6 * mm
    _dibujar_checkbox(c, margen + 2 * mm, y, sit == "AUTONOMO", "Ejerciente por cuenta propia / Autónomo/a")
    y -= 5.5 * mm
    _dibujar_checkbox(c, margen + 2 * mm, y, sit == "SCS_ADMIN", "Ejerciente en el Servicio Canario de la Salud / Administración Pública")
    y -= 5.6 * mm
    _dibujar_checkbox(c, margen + 2 * mm, y, sit == "OTRA", "Otra situación vinculada al ejercicio en Canarias:")
    _dibujar_campo(
        c,
        margen + 77 * mm,
        y + 1.2 * mm,
        "",
        det_sit if sit == "OTRA" else "",
        ancho_util - 77 * mm,
        0,
        alto=5.4 * mm,
    )
    y -= 7.8 * mm

    _dibujar_campo(c, margen, y, "Isla(s) donde ejerce habitualmente:", datos.get("islas_ejercicio", ""), ancho_util, 58 * mm)
    y -= 8.5 * mm

    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 7.8)
    c.drawString(margen, y - 3.2 * mm, "¿Constaba inscrito/a en el Censo Definitivo publicado en el BOC n.º 217, de 9 de noviembre de 2015?")
    censo = datos.get("inscrito_censo_2015", "")
    _dibujar_checkbox(c, margen + 141 * mm, y, censo == "SI", "Sí")
    _dibujar_checkbox(c, margen + 152.5 * mm, y, censo == "NO", "No")
    _dibujar_checkbox(c, margen + 164 * mm, y, censo == "NO_LO_SE", "No lo sé")
    y -= 9.5 * mm

    # --- SECCIÓN 3 ---
    y = _dibujar_barra_seccion(c, y, "3. MANIFESTACIÓN EXPRESA DE ADHESIÓN Y APOYO")

    texto_s3 = (
        "<b>El/La abajo firmante DECLARA BAJO SU RESPONSABILIDAD:</b><br/><br/>"
        "<b>PRIMERO.</b> Que reúne los requisitos legales y de titulación exigidos para el ejercicio de la profesión de "
        "Higienista Bucodental en el ámbito territorial de la Comunidad Autónoma de Canarias.<br/><br/>"
        "<b>SEGUNDO.</b> Que conoce la iniciativa impulsada por la Asociación de Higienistas Dentales de Canarias "
        "(como comisión gestora/promotora) para la creación del Colegio Profesional de Higienistas Bucodentales de Canarias, "
        "tramitada ante la Consejería de Presidencia, Administraciones Públicas, Justicia y Seguridad del Gobierno de Canarias "
        "(Ref.: 04/2/AGR).<br/><br/>"
        "<b>TERCERO.</b> Que, a los efectos previstos en el artículo 6.2 de la Ley 10/1990, de 23 de mayo, de Colegios "
        "Profesionales de Canarias, y en el artículo 2 del Decreto 277/1990, de 27 de diciembre, MANIFIESTA SU ADHESIÓN "
        "EXPRESA, LIBRE E INDIVIDUALIZADA y ratifica su pleno apoyo a la creación del Colegio Profesional de Higienistas "
        "Bucodentales de Canarias, solicitando su inclusión en la relación actualizada de profesionales que respaldan dicha iniciativa."
    )
    _dibujar_parrafo(c, margen, y, ancho_util, texto_s3, size=8.1, leading=11.0)

    c.showPage()

    # =========================================================================
    # PÁGINA 2
    # =========================================================================
    _dibujar_cabecera(c, pagina=2)

    y = h - 27 * mm

    # --- SECCIÓN 4 ---
    y = _dibujar_barra_seccion(c, y, "4. DOCUMENTACIÓN QUE SE ADJUNTA")

    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.4)
    c.drawString(margen, y - 3 * mm, "Documentos acreditativos que acompañan a la presente hoja de adhesión:")
    y -= 6.5 * mm

    _dibujar_checkbox(c, margen + 2 * mm, y, True, "Copia del DNI / NIE en vigor.")
    y -= 6.2 * mm
    _dibujar_checkbox(
        c,
        margen + 2 * mm,
        y,
        bool(datos.get("tiene_titulo")),
        "Copia del Título Oficial de Higienista Bucodental (o resguardo de abono de tasas / credencial de homologación).",
    )
    y -= 6.2 * mm
    _dibujar_checkbox(
        c,
        margen + 2 * mm,
        y,
        bool(datos.get("tiene_acreditacion")),
        "Documento acreditativo del ejercicio profesional o vinculación laboral en Canarias (opcional, si procede).",
    )
    y -= 10 * mm

    # --- SECCIÓN 5 ---
    y = _dibujar_barra_seccion(c, y, "5. CLÁUSULA INFORMATIVA SOBRE PROTECCIÓN DE DATOS (RGPD / LOPDGDD)")

    texto_rgpd = (
        "• <b>Responsable del tratamiento:</b> Asociación de Higienistas Dentales de Canarias "
        "(C/ Fayna, n.º 35, 35018 Las Palmas de Gran Canaria).<br/><br/>"
        "• <b>Finalidad:</b> Gestionar el censo y la relación actualizada de adhesiones expresas para acreditar el respaldo "
        "mayoritario exigido legalmente en el expediente de creación del Colegio Profesional de Higienistas Bucodentales de Canarias.<br/><br/>"
        "• <b>Legitimación:</b> Consentimiento expreso del/de la interesado/a (art. 6.1.a RGPD) y cumplimiento de obligación "
        "legal e interés público en la tramitación colegial (Ley 10/1990, de 23 de mayo, de Colegios Profesionales de Canarias).<br/><br/>"
        "• <b>Destinatarios:</b> Consejería de Presidencia, Administraciones Públicas, Justicia y Seguridad del Gobierno de "
        "Canarias (Dirección General de Transparencia y Participación Ciudadana) a los exclusivos efectos de comprobación "
        "censal y tramitación del Anteproyecto de Ley.<br/><br/>"
        "• <b>Derechos:</b> Puede ejercer sus derechos de acceso, rectificación, supresión, oposición, limitación y "
        "portabilidad dirigiendo escrito a la Asociación de Higienistas Dentales de Canarias en la dirección postal indicada."
    )
    y = _dibujar_parrafo(c, margen, y, ancho_util, texto_rgpd, size=8.1, leading=11.0)
    y -= 5 * mm

    _dibujar_checkbox(
        c,
        margen + 1 * mm,
        y,
        True,
        "He leído y acepto la información sobre protección de datos y autorizo el traslado de mi adhesión al Gobierno de Canarias.",
        font="Helvetica-Bold",
        size=8.2,
    )
    y -= 11 * mm

    # --- SECCIÓN 6 ---
    y = _dibujar_barra_seccion(c, y, "6. LUGAR, FECHA Y FIRMA")

    lugar = (datos.get("lugar_firma") or datos.get("localidad") or "").strip()
    dia, mes, anio = _parsear_fecha_firma(datos.get("fecha_firma"))

    _dibujar_campo(c, margen, y, "En", lugar, 74 * mm, 7 * mm)
    _dibujar_campo(c, margen + 76 * mm, y, ", a", dia, 24 * mm, 7 * mm)
    _dibujar_campo(c, margen + 102 * mm, y, "de", mes, 46 * mm, 7 * mm)
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(margen + 150 * mm, y - 4.3 * mm, f"de {anio}.")
    y -= 11 * mm

    # Caja amplia de firma (lista para AutoFirma / Certificado Digital)
    firma_h = 46 * mm
    c.setFillColor(colors.white)
    c.setStrokeColor(BORDER)
    c.setLineWidth(0.8)
    c.roundRect(margen, y - firma_h, ancho_util, firma_h, 2 * mm, fill=1, stroke=1)

    c.setFillColor(NAVY)
    c.setFont("Helvetica-Bold", 9)
    c.drawCentredString(w / 2, y - 6 * mm, "FIRMA DEL/DE LA PROFESIONAL INTERESADO/A")
    c.setFillColor(TEXT_MUTED)
    c.setFont("Helvetica", 7.8)
    c.drawCentredString(
        w / 2,
        y - 10.5 * mm,
        "(Puede firmar electrónicamente con certificado digital / Autofirma o imprimir y firmar de forma manuscrita)",
    )

    pie_y = y - firma_h + 9 * mm
    _dibujar_campo(c, margen + 4 * mm, pie_y, "Fdo.:", datos.get("nombre_apellidos", ""), 104 * mm, 11 * mm, alto=5.8 * mm)
    _dibujar_campo(c, margen + 114 * mm, pie_y, "DNI / NIE:", datos.get("dni_nie", ""), ancho_util - 118 * mm, 18 * mm, alto=5.8 * mm)

    y = y - firma_h - 10 * mm

    # Caja de instrucciones de envío
    inst_h = 28 * mm
    c.setFillColor(LIGHT_BG)
    c.setStrokeColor(BORDER)
    c.setLineWidth(0.7)
    c.roundRect(margen, y - inst_h, ancho_util, inst_h, 2 * mm, fill=1, stroke=1)

    c.setFillColor(NAVY)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(margen + 4 * mm, y - 6 * mm, "INSTRUCCIONES DE FIRMA Y PRESENTACIÓN:")
    c.setFillColor(TEXT_DARK)
    c.setFont("Helvetica", 8)
    c.drawString(margen + 4 * mm, y - 11.5 * mm, "1. Compruebe que todos sus datos reflejados en este documento son correctos.")
    c.drawString(
        margen + 4 * mm,
        y - 16.5 * mm,
        "2. Fírmelo digitalmente con Certificado Digital / AutoFirma (o imprímalo, fírmelo a mano y escanéelo en PDF).",
    )
    c.drawString(
        margen + 4 * mm,
        y - 21.5 * mm,
        "3. Envíelo firmado a la Comisión Gestora de la Asociación de Higienistas Dentales de Canarias: higienistascanarias@gmail.com",
    )

    c.save()
    return buf.getvalue()
