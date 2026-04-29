import httpx
import structlog
from core.config import settings

logger = structlog.get_logger()

RESEND_BASE_URL = "https://api.resend.com"

class ResendClient:
    def __init__(self):
        self.api_key = settings.resend_api_key
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def send_email(
        self,
        to: str | list[str],
        subject: str,
        html: str,
        from_email: str = None,
        from_name: str = None,
        plain_text: str = None,
        reply_to: str = None,
        tags: list[dict] = None,
    ) -> dict:
        if not self.api_key:
            logger.warning("resend_api_key_not_configured_using_mock")
            return {"id": f"mock-{hash(subject)}", "status": "mock"}

        from_field = f"{from_name or settings.resend_from_name} <{from_email or f'hello@{settings.resend_from_domain}'}>"

        payload = {
            "from": from_field,
            "to": [to] if isinstance(to, str) else to,
            "subject": subject,
            "html": html,
        }
        if plain_text:
            payload["text"] = plain_text
        if reply_to:
            payload["reply_to"] = reply_to
        if tags:
            payload["tags"] = tags

        async with httpx.AsyncClient() as client:
            res = await client.post(
                f"{RESEND_BASE_URL}/emails",
                json=payload,
                headers=self.headers,
                timeout=15.0,
            )

        if res.status_code not in (200, 201):
            logger.error("resend_send_failed",
                         status=res.status_code, body=res.text)
            raise ResendError(res.status_code, res.text)

        result = res.json()
        logger.info("email_sent", resend_id=result.get("id"), to=to, subject=subject)
        return result

    async def get_email(self, resend_message_id: str) -> dict:
        async with httpx.AsyncClient() as client:
            res = await client.get(
                f"{RESEND_BASE_URL}/emails/{resend_message_id}",
                headers=self.headers,
                timeout=10.0,
            )
        if res.status_code == 200:
            return res.json()
        raise ResendError(res.status_code, res.text)

    async def cancel_email(self, resend_message_id: str) -> bool:
        async with httpx.AsyncClient() as client:
            res = await client.post(
                f"{RESEND_BASE_URL}/emails/{resend_message_id}/cancel",
                headers=self.headers,
                timeout=10.0,
            )
        return res.status_code == 200

    async def create_contact(
        self,
        audience_id: str,
        email: str,
        first_name: str = None,
        last_name: str = None,
        unsubscribed: bool = False,
    ) -> dict:
        async with httpx.AsyncClient() as client:
            res = await client.post(
                f"{RESEND_BASE_URL}/audiences/{audience_id}/contacts",
                json={
                    "email": email,
                    "first_name": first_name,
                    "last_name": last_name,
                    "unsubscribed": unsubscribed,
                },
                headers=self.headers,
                timeout=10.0,
            )
        if res.status_code in (200, 201):
            return res.json()
        raise ResendError(res.status_code, res.text)


class ResendError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(f"Resend API error {status_code}: {message}")
