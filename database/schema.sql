-- =============================================================================
-- ShifaFlow AI - database schema (MASTER ENGINEERING CONTRACT v1.0, section 7)
-- Target: Supabase PostgreSQL (also runs on any PostgreSQL 13+).
-- Idempotent: safe to run more than once. Contains no data and no credentials.
-- Run in the Supabase SQL editor, or via:  python -m database.seed --schema
-- =============================================================================

-- 7.1 users ------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    name          TEXT        NOT NULL,
    email         TEXT        NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    role          TEXT        NOT NULL CHECK (role IN ('PATIENT', 'RECEPTION')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT users_email_lowercase CHECK (email = lower(email))
);

-- 7.2 doctors ----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS doctors (
    id         UUID    PRIMARY KEY DEFAULT gen_random_uuid(),
    name       TEXT    NOT NULL,
    speciality TEXT    NOT NULL,
    active     BOOLEAN NOT NULL DEFAULT TRUE
);

-- 7.3 doctor_schedules (weekday: Monday = 0 ... Sunday = 6) -------------------
CREATE TABLE IF NOT EXISTS doctor_schedules (
    id         UUID    PRIMARY KEY DEFAULT gen_random_uuid(),
    doctor_id  UUID    NOT NULL REFERENCES doctors (id) ON DELETE CASCADE,
    weekday    INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time TIME    NOT NULL,
    end_time   TIME    NOT NULL,
    CONSTRAINT doctor_schedules_time_order CHECK (end_time > start_time)
);
CREATE INDEX IF NOT EXISTS idx_doctor_schedules_doctor ON doctor_schedules (doctor_id, weekday);

-- 7.4 appointments -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS appointments (
    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    patient_id UUID        NOT NULL REFERENCES users (id),
    doctor_id  UUID        NOT NULL REFERENCES doctors (id),
    start_time TIMESTAMPTZ NOT NULL,
    status     TEXT        NOT NULL DEFAULT 'BOOKED' CHECK (status IN ('BOOKED', 'CANCELLED')),
    reason     TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_appointments_patient ON appointments (patient_id, start_time);
CREATE INDEX IF NOT EXISTS idx_appointments_start   ON appointments (start_time);

-- Required double-booking protection: at most one BOOKED appointment per doctor
-- and start time. Cancelled appointments do not block a slot.
CREATE UNIQUE INDEX IF NOT EXISTS unique_active_doctor_slot
    ON appointments (doctor_id, start_time)
    WHERE status = 'BOOKED';

-- Keep updated_at accurate even if application code forgets to set it.
CREATE OR REPLACE FUNCTION set_appointments_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_appointments_updated_at ON appointments;
CREATE TRIGGER trg_appointments_updated_at
    BEFORE UPDATE ON appointments
    FOR EACH ROW EXECUTE FUNCTION set_appointments_updated_at();

-- 7.5 chat_messages ----------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_messages (
    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    patient_id UUID        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role       TEXT        NOT NULL CHECK (role IN ('USER', 'ASSISTANT')),
    message    TEXT        NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_patient ON chat_messages (patient_id, created_at);

-- 7.6 pending_proposals ------------------------------------------------------
-- doctor_id and reason are approved additions to the contract (needed so a BOOK
-- proposal survives a Streamlit rerun; both are NULL for RESCHEDULE / CANCEL).
CREATE TABLE IF NOT EXISTS pending_proposals (
    id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    patient_id     UUID        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    appointment_id UUID        REFERENCES appointments (id) ON DELETE CASCADE,
    action         TEXT        NOT NULL CHECK (action IN ('BOOK', 'RESCHEDULE', 'CANCEL')),
    old_start      TIMESTAMPTZ,
    new_start      TIMESTAMPTZ,
    status         TEXT        NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING', 'CONFIRMED', 'REJECTED', 'EXPIRED')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    doctor_id      UUID        REFERENCES doctors (id),
    reason         TEXT
);
CREATE INDEX IF NOT EXISTS idx_pending_proposals_patient ON pending_proposals (patient_id, status);

-- 7.7 change_logs ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS change_logs (
    id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    appointment_id UUID        NOT NULL REFERENCES appointments (id),
    action         TEXT        NOT NULL CHECK (action IN ('BOOKED', 'RESCHEDULED', 'CANCELLED')),
    old_start      TIMESTAMPTZ,
    new_start      TIMESTAMPTZ,
    changed_by     UUID        NOT NULL REFERENCES users (id),
    changed_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_change_logs_appointment ON change_logs (appointment_id);
CREATE INDEX IF NOT EXISTS idx_change_logs_changed_at  ON change_logs (changed_at DESC);

-- Security: Supabase exposes public-schema tables through its REST API using a
-- public anon key. Enabling Row Level Security with NO policies blocks that API
-- completely. The app connects directly as the database owner (postgres), which
-- bypasses RLS, so application queries are unaffected.
ALTER TABLE users             ENABLE ROW LEVEL SECURITY;
ALTER TABLE doctors           ENABLE ROW LEVEL SECURITY;
ALTER TABLE doctor_schedules  ENABLE ROW LEVEL SECURITY;
ALTER TABLE appointments      ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_messages     ENABLE ROW LEVEL SECURITY;
ALTER TABLE pending_proposals ENABLE ROW LEVEL SECURITY;
ALTER TABLE change_logs       ENABLE ROW LEVEL SECURITY;
