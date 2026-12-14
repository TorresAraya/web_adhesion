-- ============================================================================
-- Esquema PostgreSQL — Sistema de Adhesión (CHBC)
-- Ejecutar completo en el SQL Editor de Neon para inicializar la BD en producción.
-- ============================================================================

-- 1. Tipos ENUM
DO $$ BEGIN
    CREATE TYPE tipo_titulacion_enum AS ENUM ('TS_LOGSE_LOE', 'TE_FP2', 'OTRA');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE situacion_profesional_enum AS ENUM ('CUENTA_AJENA', 'AUTONOMO', 'SCS_ADMIN', 'OTRA');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE censo_2015_enum AS ENUM ('SI', 'NO', 'NO_LO_SE');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- 2. Catálogo de islas
CREATE TABLE IF NOT EXISTS isla (
    id_isla INTEGER PRIMARY KEY,
    nombre VARCHAR(50) NOT NULL UNIQUE
);

INSERT INTO isla (id_isla, nombre) VALUES
    (1, 'Gran Canaria'),
    (2, 'Tenerife'),
    (3, 'Lanzarote'),
    (4, 'Fuerteventura'),
    (5, 'La Palma'),
    (6, 'La Gomera'),
    (7, 'El Hierro'),
    (8, 'La Graciosa')
ON CONFLICT (id_isla) DO NOTHING;

-- 3. Tabla principal de profesionales (Apartados 1 y 2)
CREATE TABLE IF NOT EXISTS profesional (
    id_profesional SERIAL PRIMARY KEY,
    dni_nie VARCHAR(15) NOT NULL UNIQUE,
    nombre_apellidos VARCHAR(150) NOT NULL,
    fecha_nacimiento DATE NOT NULL,
    domicilio_notificaciones VARCHAR(255) NOT NULL,
    codigo_postal VARCHAR(10) NOT NULL,
    localidad VARCHAR(100) NOT NULL,
    id_isla_residencia INTEGER NOT NULL REFERENCES isla(id_isla),
    telefono VARCHAR(20) NOT NULL,
    email VARCHAR(150) NOT NULL UNIQUE,
    tipo_titulacion tipo_titulacion_enum NOT NULL,
    otra_titulacion_detalle VARCHAR(255),
    centro_expedicion VARCHAR(200) NOT NULL,
    anio_titulo SMALLINT NOT NULL CHECK (anio_titulo >= 1950 AND anio_titulo <= EXTRACT(YEAR FROM CURRENT_DATE)),
    situacion_profesional situacion_profesional_enum NOT NULL,
    detalle_situacion VARCHAR(255),
    inscrito_censo_2015 censo_2015_enum NOT NULL,
    tally_submission_id VARCHAR(100) UNIQUE,
    fecha_registro TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_otra_titulacion CHECK (
        tipo_titulacion <> 'OTRA'
        OR (otra_titulacion_detalle IS NOT NULL AND length(trim(otra_titulacion_detalle)) > 0)
    )
);

-- 4. Relación N:M de islas donde ejerce habitualmente
CREATE TABLE IF NOT EXISTS profesional_isla_ejercicio (
    id_profesional INTEGER NOT NULL REFERENCES profesional(id_profesional) ON DELETE CASCADE,
    id_isla INTEGER NOT NULL REFERENCES isla(id_isla),
    PRIMARY KEY (id_profesional, id_isla)
);

-- 5. Documentación adjunta en Google Drive (Apartado 4)
CREATE TABLE IF NOT EXISTS documentacion_adjunta (
    id_profesional INTEGER PRIMARY KEY REFERENCES profesional(id_profesional) ON DELETE CASCADE,
    dni_nombre_archivo VARCHAR(255) NOT NULL,
    dni_ruta_archivo TEXT NOT NULL,
    titulo_nombre_archivo VARCHAR(255),
    titulo_ruta_archivo TEXT,
    acreditacion_nombre_archivo VARCHAR(255),
    acreditacion_ruta_archivo TEXT,
    firma_ruta_archivo TEXT,
    carpeta_drive_id VARCHAR(120),
    adhesion_pendiente_drive_id VARCHAR(120),
    adhesion_firmada_ruta_archivo TEXT,
    estado_firma VARCHAR(20) NOT NULL DEFAULT 'PENDIENTE',
    token_firma VARCHAR(100) UNIQUE,
    fecha_firma_recibida TIMESTAMPTZ,
    validacion_docs TEXT,
    fecha_subida TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_titulo_o_acreditacion CHECK (
        titulo_ruta_archivo IS NOT NULL OR acreditacion_ruta_archivo IS NOT NULL
    ),
    CONSTRAINT chk_titulo_completo CHECK (
        (titulo_nombre_archivo IS NULL AND titulo_ruta_archivo IS NULL)
        OR (titulo_nombre_archivo IS NOT NULL AND titulo_ruta_archivo IS NOT NULL)
    ),
    CONSTRAINT chk_acreditacion_completa CHECK (
        (acreditacion_nombre_archivo IS NULL AND acreditacion_ruta_archivo IS NULL)
        OR (acreditacion_nombre_archivo IS NOT NULL AND acreditacion_ruta_archivo IS NOT NULL)
    )
);

-- 6. Registro de errores en segundo plano del webhook de Tally
CREATE TABLE IF NOT EXISTS errores_webhook (
    id_error SERIAL PRIMARY KEY,
    submission_id VARCHAR(100),
    dni_nie VARCHAR(20),
    email VARCHAR(150),
    motivo TEXT NOT NULL,
    payload_json JSONB,
    fecha_error TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
