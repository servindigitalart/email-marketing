# email-marketing

Standalone email marketing engine for MEDPLATFORM.
Part of the 5-repo stack: b2b_prospector | seo-intelligence | ux-analyzer | ads-intelligence | email-marketing

## What it does
- Creates branded HTML email templates per clinic (Jinja2 + premailer CSS inlining)
- Generates email copy with Gemini 2.0 Flash (ContentAgent)
- Proposes full nurture sequences with AI (SequenceAgent) — admin approves
- Sends one-shot campaigns and automated sequences via Resend ESP
- Auto-enrolls new leads from chatbot and directory into sequences
- Processes Resend webhooks for real-time open/click/bounce tracking
- Calculates campaign and sequence analytics

## Stack
- FastAPI (port 8004) + Celery + Redis
- Resend (email delivery)
- Gemini 2.0 Flash via google.genai SDK (copy + sequence generation)
- Jinja2 + premailer (HTML template rendering with inlined CSS)
- Supabase (PostgreSQL — 8 tables)
- Railway (deployment)

## Quick start
```bash
python3.11 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # fill in SUPABASE_SERVICE_KEY + GEMINI_API_KEY
uvicorn api.main:app --port 8004 --reload
```

## Key endpoints
```
POST /api/contacts           — create/upsert contact (auto-triggers sequences)
POST /api/contacts/bulk      — bulk import up to 500 contacts
POST /api/campaigns          — create campaign (AI generates copy if no template)
POST /api/campaigns/{id}/send — send campaign immediately
POST /api/sequences          — create sequence (AI proposes full flow)
POST /api/sequences/{id}/activate — activate sequence
GET  /api/analytics/overview — aggregate metrics for clinic
POST /api/webhooks/resend    — Resend webhook receiver
```

## Trigger system
- New contact with `source='chatbot'` → auto-enrolled in sequences with `trigger='new_chatbot_lead'` or `'new_lead'`
- New contact with `source='directory'` → auto-enrolled in sequences with `trigger='new_directory_lead'` or `'new_lead'`
- Tag added to contact → auto-enrolled in sequences with `trigger='tag_added'` matching that tag

## Deploy
Railway: see `railway.toml` — 3 services (web + celery worker + celery beat)
Apply migration: `supabase/migrations/013_email_marketing.sql`
