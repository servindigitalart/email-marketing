from celery import Celery
from celery.schedules import crontab
from .config import settings

celery_app = Celery(
    "email-marketing",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=[
        "tasks.send_campaigns",
        "tasks.run_sequences",
        "tasks.sync_analytics",
    ]
)

celery_app.conf.beat_schedule = {
    # Check for campaigns to send every 15 minutes
    "send_scheduled_campaigns": {
        "task": "send_scheduled_campaigns",
        "schedule": crontab(minute="*/15"),
    },
    # Process sequence steps every 30 minutes
    "process_sequence_steps": {
        "task": "process_sequence_steps",
        "schedule": crontab(minute="*/30"),
    },
    # Aggregate analytics daily at 3am UTC
    "aggregate_daily_analytics": {
        "task": "aggregate_daily_analytics",
        "schedule": crontab(hour=3, minute=0),
    },
}

celery_app.conf.timezone = "UTC"
