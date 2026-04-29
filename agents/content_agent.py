import json
import structlog
from google import genai
from google.genai import types as genai_types
from pathlib import Path
from core.config import settings

logger = structlog.get_logger()

# Load skill files at module level
_skills_dir = Path(__file__).resolve().parent.parent / "skills"
COPYWRITING_SKILLS = (_skills_dir / "email_copywriting.md").read_text()
MEDICAL_PATTERNS = (_skills_dir / "medical_email_patterns.md").read_text()


class ContentAgent:
    """Uses Gemini 2.0 Flash to generate email copy tailored to each clinic."""

    _SYSTEM_INSTRUCTION = None  # set after skills load

    def __init__(self):
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._model = "gemini-2.0-flash"
        self._system = (
            f"You are an expert email copywriter for medical clinics. "
            f"You write persuasive, compliant, personalized emails that convert "
            f"leads into patients. Always respond with valid JSON only. "
            f"No markdown, no code fences, no preamble.\n\n"
            f"{COPYWRITING_SKILLS}\n\n{MEDICAL_PATTERNS}"
        )

    async def generate_campaign_email(self, context: dict) -> dict:
        """
        Generate a complete email for a one-shot campaign.
        Returns dict with: subject, preview_text, headline, body_paragraphs,
        cta_text, cta_subtext, ps_line
        """
        prompt = f"""Generate a marketing email for a medical clinic.

Clinic: {context.get('clinic_name', '')}
Specialty: {context.get('specialty', '')}
City: {context.get('city', '')}
Campaign goal: {context.get('campaign_goal', '')}
Target audience: {context.get('target_audience', '')}
Tone: {context.get('tone', 'professional')}
Special offer: {context.get('special_offer', 'None')}
Services: {', '.join(context.get('services', []))}

Return ONLY this JSON structure (no markdown, no extra text):
{{
  "subject": "string, max 50 characters, compelling subject line",
  "preview_text": "string, max 90 characters, inbox preview text",
  "headline": "string, main headline inside the email body",
  "body_paragraphs": ["paragraph 1", "paragraph 2", "paragraph 3"],
  "cta_text": "string, button text like Book Your Free Consultation",
  "cta_subtext": "string, small text below button like Takes 30 seconds",
  "ps_line": "string or null, optional P.S. line for urgency"
}}

Important: subject must be ≤50 characters. body_paragraphs must have 2-4 items.
Each paragraph should be 2-3 sentences max. Be compliant with medical advertising rules.
"""
        return await self._generate_with_retry(prompt)

    async def generate_sequence_email(
        self,
        context: dict,
        step_number: int,
        sequence_goal: str,
        previous_steps: list[dict],
    ) -> dict:
        """
        Generate one email within a drip sequence.
        Builds on previous_steps to avoid repetition.
        """
        step_angles = {
            1: "warm welcome, set expectations, easy first CTA",
            2: "educational content, build trust and credibility",
            3: "social proof, patient stories, overcome objections",
            4: "urgency, address hesitation, limited availability",
        }
        angle = step_angles.get(step_number, "final nudge or re-engagement with fresh angle")

        prev_subjects = [s.get("subject", "") for s in previous_steps] if previous_steps else []

        prompt = f"""Generate email #{step_number} in a drip sequence for a medical clinic.

Clinic: {context.get('clinic_name', '')}
Specialty: {context.get('specialty', '')}
City: {context.get('city', '')}
Sequence goal: {sequence_goal}
Target audience: {context.get('target_audience', '')}
Tone: {context.get('tone', 'professional')}
Services: {', '.join(context.get('services', []))}

This is step {step_number}. The angle for this step: {angle}

Previous email subjects in this sequence (DO NOT repeat these):
{json.dumps(prev_subjects)}

Return ONLY this JSON structure (no markdown, no extra text):
{{
  "subject": "string, max 50 characters",
  "preview_text": "string, max 90 characters",
  "headline": "string, main headline",
  "body_paragraphs": ["paragraph 1", "paragraph 2", "paragraph 3"],
  "cta_text": "string, button text",
  "cta_subtext": "string, text below button",
  "ps_line": "string or null"
}}

Important: subject ≤50 chars. 2-4 body paragraphs. Vary the angle from previous emails.
"""
        return await self._generate_with_retry(prompt)

    async def improve_subject_line(self, subject: str, clinic_context: dict) -> list[str]:
        """
        Given an existing subject line, return 3 improved alternatives.
        Each alternative is ≤50 characters.
        """
        prompt = f"""Improve this email subject line for a medical clinic.

Current subject: "{subject}"
Clinic: {clinic_context.get('clinic_name', '')}
Specialty: {clinic_context.get('specialty', '')}
City: {clinic_context.get('city', '')}

Return ONLY a JSON array of exactly 3 improved subject line strings.
Each must be ≤50 characters. Example: ["Subject 1", "Subject 2", "Subject 3"]
No markdown, no code fences, no extra text.
"""
        result = await self._call_gemini(prompt)
        parsed = self._parse_json(result)

        if isinstance(parsed, list):
            return [s[:50] for s in parsed[:3]]
        # Retry once
        result2 = await self._call_gemini(prompt)
        parsed2 = self._parse_json(result2)
        if isinstance(parsed2, list):
            return [s[:50] for s in parsed2[:3]]
        return [subject]

    async def generate_template_name(self, context: dict) -> str:
        """Generate a clear internal name: {Specialty} - {Category} - {Goal}"""
        specialty = (context.get("specialty") or "General").title()
        category = (context.get("category") or "Campaign").title()
        goal = (context.get("campaign_goal") or "Outreach").title()
        if len(goal) > 40:
            goal = goal[:37] + "..."
        return f"{specialty} - {category} - {goal}"

    # ── Private helpers ──────────────────────────────────────────────

    async def _generate_with_retry(self, prompt: str) -> dict:
        """Call Gemini and parse JSON response, retry once on failure."""
        result = await self._call_gemini(prompt)
        parsed = self._parse_json(result)
        if isinstance(parsed, dict) and "subject" in parsed:
            return self._validate_content(parsed)

        logger.warning("gemini_invalid_json_retrying", raw=result[:200])
        result2 = await self._call_gemini(prompt)
        parsed2 = self._parse_json(result2)
        if isinstance(parsed2, dict) and "subject" in parsed2:
            return self._validate_content(parsed2)

        logger.error("gemini_failed_twice", raw=result2[:200])
        raise ValueError("Gemini failed to return valid JSON after 2 attempts")

    async def _call_gemini(self, prompt: str) -> str:
        """Call Gemini and return raw text response."""
        response = await self._client.aio.models.generate_content(
            model=self._model,
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                system_instruction=self._system,
                temperature=0.7,
            ),
        )
        return response.text.strip()

    @staticmethod
    def _parse_json(text: str) -> dict | list | None:
        """Parse JSON from Gemini response, stripping markdown fences if present."""
        cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            lines = [l for l in lines if not l.strip().startswith("```")]
            cleaned = "\n".join(lines).strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _validate_content(content: dict) -> dict:
        """Validate and fix content constraints."""
        if content.get("subject") and len(content["subject"]) > 50:
            content["subject"] = content["subject"][:47] + "..."
        if content.get("preview_text") and len(content["preview_text"]) > 90:
            content["preview_text"] = content["preview_text"][:87] + "..."
        paragraphs = content.get("body_paragraphs", [])
        if not isinstance(paragraphs, list):
            content["body_paragraphs"] = [str(paragraphs)]
        elif len(paragraphs) > 4:
            content["body_paragraphs"] = paragraphs[:4]
        elif len(paragraphs) < 2:
            content["body_paragraphs"] = paragraphs + ["Contact us today to learn more."]
        return content
