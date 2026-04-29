-- Email Marketing Tables for MEDPLATFORM
-- Migration 013: email_marketing

-- ============================================================
-- 1. email_contacts
-- ============================================================
CREATE TABLE IF NOT EXISTS email_contacts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    clinic_id UUID NOT NULL REFERENCES clinics(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    first_name TEXT,
    last_name TEXT,
    phone TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'unsubscribed', 'bounced', 'complained')),
    source TEXT,                          -- 'lead_form', 'import', 'manual', etc.
    tags TEXT[] DEFAULT '{}',
    custom_fields JSONB DEFAULT '{}',
    resend_contact_id TEXT,              -- Resend audience contact ID (if synced)
    unsubscribed_at TIMESTAMPTZ,
    bounced_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (clinic_id, email)
);

CREATE INDEX IF NOT EXISTS idx_email_contacts_clinic ON email_contacts(clinic_id);
CREATE INDEX IF NOT EXISTS idx_email_contacts_status ON email_contacts(status);
CREATE INDEX IF NOT EXISTS idx_email_contacts_email ON email_contacts(email);

-- ============================================================
-- 2. email_lists
-- ============================================================
CREATE TABLE IF NOT EXISTS email_lists (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    clinic_id UUID NOT NULL REFERENCES clinics(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    resend_audience_id TEXT,             -- Resend audience ID (if synced)
    contact_count INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_email_lists_clinic ON email_lists(clinic_id);

-- ============================================================
-- 3. email_list_memberships
-- ============================================================
CREATE TABLE IF NOT EXISTS email_list_memberships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    list_id UUID NOT NULL REFERENCES email_lists(id) ON DELETE CASCADE,
    contact_id UUID NOT NULL REFERENCES email_contacts(id) ON DELETE CASCADE,
    added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (list_id, contact_id)
);

CREATE INDEX IF NOT EXISTS idx_email_list_memberships_list ON email_list_memberships(list_id);
CREATE INDEX IF NOT EXISTS idx_email_list_memberships_contact ON email_list_memberships(contact_id);

-- ============================================================
-- 4. email_templates
-- ============================================================
CREATE TABLE IF NOT EXISTS email_templates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    clinic_id UUID REFERENCES clinics(id) ON DELETE CASCADE,  -- NULL = global template
    name TEXT NOT NULL,
    category TEXT,                        -- 'welcome', 'follow_up', 'promo', 'newsletter'
    subject TEXT NOT NULL,
    preview_text TEXT,
    html_body TEXT NOT NULL,
    plain_text_body TEXT,
    variables TEXT[] DEFAULT '{}',        -- e.g. ['{{first_name}}', '{{clinic_name}}']
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'archived')),
    ai_generated BOOLEAN NOT NULL DEFAULT false,
    approved_by UUID,                     -- admin user who approved
    approved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_email_templates_clinic ON email_templates(clinic_id);
CREATE INDEX IF NOT EXISTS idx_email_templates_status ON email_templates(status);
CREATE INDEX IF NOT EXISTS idx_email_templates_category ON email_templates(category);

-- ============================================================
-- 5. email_campaigns
-- ============================================================
CREATE TABLE IF NOT EXISTS email_campaigns (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    clinic_id UUID NOT NULL REFERENCES clinics(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    subject TEXT NOT NULL,
    preview_text TEXT,
    template_id UUID REFERENCES email_templates(id),
    html_body TEXT NOT NULL,
    plain_text_body TEXT,
    from_name TEXT,
    from_email TEXT,
    reply_to TEXT,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'scheduled', 'sending', 'sent', 'cancelled', 'failed')),
    -- Targeting
    list_ids UUID[] DEFAULT '{}',         -- which lists to send to
    segment_filters JSONB DEFAULT '{}',   -- additional contact filters
    -- Scheduling
    scheduled_at TIMESTAMPTZ,
    sent_at TIMESTAMPTZ,
    -- Analytics (aggregated)
    total_recipients INT NOT NULL DEFAULT 0,
    total_delivered INT NOT NULL DEFAULT 0,
    total_opened INT NOT NULL DEFAULT 0,
    total_clicked INT NOT NULL DEFAULT 0,
    total_bounced INT NOT NULL DEFAULT 0,
    total_unsubscribed INT NOT NULL DEFAULT 0,
    open_rate NUMERIC(5,4) NOT NULL DEFAULT 0,
    click_rate NUMERIC(5,4) NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_email_campaigns_clinic ON email_campaigns(clinic_id);
CREATE INDEX IF NOT EXISTS idx_email_campaigns_status ON email_campaigns(status);
CREATE INDEX IF NOT EXISTS idx_email_campaigns_scheduled ON email_campaigns(scheduled_at)
    WHERE status = 'scheduled';

-- ============================================================
-- 6. email_sends
-- ============================================================
CREATE TABLE IF NOT EXISTS email_sends (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    campaign_id UUID REFERENCES email_campaigns(id) ON DELETE SET NULL,
    sequence_enrollment_id UUID,          -- FK added after sequences table
    contact_id UUID NOT NULL REFERENCES email_contacts(id) ON DELETE CASCADE,
    resend_message_id TEXT,              -- Resend's message ID
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'sent', 'delivered', 'opened', 'clicked',
                          'bounced', 'complained', 'unsubscribed', 'failed')),
    subject TEXT NOT NULL,
    sent_at TIMESTAMPTZ,
    delivered_at TIMESTAMPTZ,
    opened_at TIMESTAMPTZ,
    clicked_at TIMESTAMPTZ,
    bounced_at TIMESTAMPTZ,
    bounce_type TEXT,                    -- 'hard', 'soft'
    error_message TEXT,
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_email_sends_campaign ON email_sends(campaign_id);
CREATE INDEX IF NOT EXISTS idx_email_sends_contact ON email_sends(contact_id);
CREATE INDEX IF NOT EXISTS idx_email_sends_resend ON email_sends(resend_message_id);
CREATE INDEX IF NOT EXISTS idx_email_sends_status ON email_sends(status);

-- ============================================================
-- 7. email_sequences
-- ============================================================
CREATE TABLE IF NOT EXISTS email_sequences (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    clinic_id UUID NOT NULL REFERENCES clinics(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    trigger_type TEXT NOT NULL,           -- 'new_lead', 'post_consultation', 'reengagement', etc.
    trigger_filters JSONB DEFAULT '{}',   -- filter criteria for auto-enrollment
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'paused', 'archived')),
    ai_generated BOOLEAN NOT NULL DEFAULT false,
    approved_by UUID,
    approved_at TIMESTAMPTZ,
    -- Analytics (aggregated)
    total_enrolled INT NOT NULL DEFAULT 0,
    total_completed INT NOT NULL DEFAULT 0,
    total_unsubscribed INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_email_sequences_clinic ON email_sequences(clinic_id);
CREATE INDEX IF NOT EXISTS idx_email_sequences_status ON email_sequences(status);

-- ============================================================
-- 8. email_sequence_steps
-- ============================================================
CREATE TABLE IF NOT EXISTS email_sequence_steps (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sequence_id UUID NOT NULL REFERENCES email_sequences(id) ON DELETE CASCADE,
    step_number INT NOT NULL,
    name TEXT,
    subject TEXT NOT NULL,
    preview_text TEXT,
    template_id UUID REFERENCES email_templates(id),
    html_body TEXT NOT NULL,
    plain_text_body TEXT,
    delay_days INT NOT NULL DEFAULT 0,
    delay_hours INT NOT NULL DEFAULT 0,
    send_time_hour INT NOT NULL DEFAULT 9,  -- hour of day to send (0-23 UTC)
    from_name TEXT,
    from_email TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (sequence_id, step_number)
);

CREATE INDEX IF NOT EXISTS idx_email_sequence_steps_sequence ON email_sequence_steps(sequence_id);

-- ============================================================
-- 9. email_sequence_enrollments
-- ============================================================
CREATE TABLE IF NOT EXISTS email_sequence_enrollments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sequence_id UUID NOT NULL REFERENCES email_sequences(id) ON DELETE CASCADE,
    contact_id UUID NOT NULL REFERENCES email_contacts(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'completed', 'unsubscribed', 'paused', 'failed')),
    current_step INT NOT NULL DEFAULT 0,
    next_send_at TIMESTAMPTZ,
    enrolled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    metadata JSONB DEFAULT '{}',
    UNIQUE (sequence_id, contact_id)
);

CREATE INDEX IF NOT EXISTS idx_email_sequence_enrollments_sequence ON email_sequence_enrollments(sequence_id);
CREATE INDEX IF NOT EXISTS idx_email_sequence_enrollments_contact ON email_sequence_enrollments(contact_id);
CREATE INDEX IF NOT EXISTS idx_email_sequence_enrollments_next_send ON email_sequence_enrollments(next_send_at)
    WHERE status = 'active';

-- Add FK from email_sends to email_sequence_enrollments (now that the table exists)
ALTER TABLE email_sends
    ADD CONSTRAINT fk_email_sends_enrollment
    FOREIGN KEY (sequence_enrollment_id)
    REFERENCES email_sequence_enrollments(id)
    ON DELETE SET NULL;

-- ============================================================
-- updated_at triggers
-- ============================================================
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ language 'plpgsql';

DO $$
DECLARE
    t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'email_contacts', 'email_lists', 'email_templates',
        'email_campaigns', 'email_sends', 'email_sequences',
        'email_sequence_steps', 'email_sequence_enrollments'
    ]
    LOOP
        EXECUTE format(
            'DROP TRIGGER IF EXISTS set_updated_at ON %I;
             CREATE TRIGGER set_updated_at
             BEFORE UPDATE ON %I
             FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();',
            t, t
        );
    END LOOP;
END $$;
