import json
import structlog
from google import genai
from google.genai import types as genai_types
from pathlib import Path
from core.config import settings

logger = structlog.get_logger()

_skills_dir = Path(__file__).resolve().parent.parent / "skills"
COPYWRITING_SKILLS = (_skills_dir / "email_copywriting.md").read_text()
MEDICAL_PATTERNS = (_skills_dir / "medical_email_patterns.md").read_text()

# Sequence length rules per trigger type
SEQUENCE_LENGTHS = {
    "new_lead": 5,
    "new_chatbot_lead": 5,
    "new_directory_lead": 5,
    "manual": 3,
    "tag_added": 4,
}

# Standard day spacing: day 0, 2, 5, 8, 14
STEP_DELAYS = [
    {"delay_days": 0,  "delay_hours": 0},
    {"delay_days": 2,  "delay_hours": 0},
    {"delay_days": 5,  "delay_hours": 0},
    {"delay_days": 8,  "delay_hours": 0},
    {"delay_days": 14, "delay_hours": 0},
]

STEP_ANGLES = ["welcome", "educational", "social_proof", "objection_handling", "urgency"]


class SequenceAgent:
    """Uses Gemini 2.0 Flash to design automated email nurture sequences."""

    def __init__(self):
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._model = "gemini-2.0-flash"
        self._system = (
            f"You are an expert email sequence strategist for medical clinics. "
            f"You design automated nurture sequences that convert leads into "
            f"booked appointments. Always respond with valid JSON only. "
            f"No markdown, no code fences, no preamble.\n\n"
            f"{COPYWRITING_SKILLS}\n\n{MEDICAL_PATTERNS}"
        )

    async def propose_sequence(self, context: dict) -> dict:
        """
        Propose a complete email sequence for admin review.
        Returns full sequence structure with all step copy.
        """
        trigger_type = context.get("trigger_type", "new_lead")
        num_steps = SEQUENCE_LENGTHS.get(trigger_type, 5)
        delays = STEP_DELAYS[:num_steps]

        steps_spec = "\n".join(
            f"  Step {i+1}: delay_days={d['delay_days']}, delay_hours={d['delay_hours']}, "
            f"angle={STEP_ANGLES[i] if i < len(STEP_ANGLES) else 'reengagement'}, send_time_hour=9"
            for i, d in enumerate(delays)
        )

        prompt = f"""Design a {num_steps}-step automated email nurture sequence for a medical clinic.

Clinic: {context.get('clinic_name', '')}
Specialty: {context.get('specialty', '')}
City: {context.get('city', '')}
Trigger: {trigger_type}
Goal: {context.get('sequence_goal', 'convert lead to booked appointment')}
Services: {', '.join(context.get('services', []))}
Tone: {context.get('tone', 'friendly')}
CTA URL: {context.get('cta_url', '')}

Required step structure (follow exactly):
{steps_spec}

Return ONLY this JSON (no markdown, no extra text):
{{
  "sequence_name": "string, clear name for admin dashboard",
  "description": "string, 1-2 sentences about this sequence",
  "rationale": "string, why this sequence structure works for this trigger/goal",
  "steps": [
    {{
      "step_number": 1,
      "subject": "string, MAX 50 CHARACTERS",
      "delay_days": 0,
      "delay_hours": 0,
      "send_time_hour": 9,
      "angle": "welcome",
      "headline": "string",
      "body_paragraphs": ["paragraph 1", "paragraph 2"],
      "cta_text": "string",
      "cta_subtext": "string",
      "ps_line": null,
      "condition": null
    }}
  ]
}}

CRITICAL: Every subject must be ≤50 characters. Include exactly {num_steps} steps.
Medical compliance: no specific claims, use 'may help', include compliant language.
"""
        return await self._generate_with_retry(prompt, num_steps)

    async def propose_sequence_for_specialty(
        self, specialty: str, trigger_type: str
    ) -> dict:
        """
        Quick proposal using specialty defaults — no clinic-specific context needed.
        Used for the admin 'generate example' feature.
        """
        specialty_map = {
            "dermatology": {"city": "Austin", "services": ["Botox", "Acne Treatment", "Chemical Peels"]},
            "orthopedics": {"city": "Dallas", "services": ["Joint Replacement", "Sports Medicine", "Physical Therapy"]},
            "dental": {"city": "Houston", "services": ["Teeth Whitening", "Invisalign", "Dental Implants"]},
            "med_spa": {"city": "Miami", "services": ["Laser Treatment", "Fillers", "Body Contouring"]},
        }
        defaults = specialty_map.get(specialty.lower(), {"city": "Austin", "services": []})

        context = {
            "clinic_name": f"Example {specialty.title()} Clinic",
            "specialty": specialty,
            "city": defaults["city"],
            "trigger_type": trigger_type,
            "sequence_goal": "convert lead to booked appointment",
            "services": defaults["services"],
            "tone": "friendly",
            "cta_url": "https://example.com/book",
        }
        return await self.propose_sequence(context)

    async def improve_sequence_step(
        self, step: dict, performance_data: dict, clinic_context: dict
    ) -> dict:
        """
        Given a step with low open/click rates, generate an improved version.
        performance_data: {open_rate, click_rate, sends}
        Returns improved step with same structure.
        """
        prompt = f"""Improve this underperforming email sequence step for a medical clinic.

Current step:
- Subject: "{step.get('subject', '')}"
- Angle: {step.get('angle', '')}
- Step number: {step.get('step_number', 1)}
- Headline: "{step.get('headline', '')}"

Performance (poor):
- Open rate: {performance_data.get('open_rate', 0):.1%}
- Click rate: {performance_data.get('click_rate', 0):.1%}
- Total sends: {performance_data.get('sends', 0)}

Clinic context:
- Name: {clinic_context.get('clinic_name', '')}
- Specialty: {clinic_context.get('specialty', '')}
- City: {clinic_context.get('city', '')}

Return ONLY a JSON object (same structure as the original step) with improved copy.
Keep the same step_number, delay_days, delay_hours, send_time_hour, angle, condition.
Rewrite subject (≤50 chars), headline, body_paragraphs, cta_text, cta_subtext, ps_line.
No markdown, no extra text.
"""
        result = await self._call_gemini(prompt)
        parsed = self._parse_json(result)
        if isinstance(parsed, dict) and "subject" in parsed:
            return self._validate_step(parsed)

        # Retry once
        result2 = await self._call_gemini(prompt)
        parsed2 = self._parse_json(result2)
        if isinstance(parsed2, dict) and "subject" in parsed2:
            return self._validate_step(parsed2)

        # Return original on failure
        logger.warning("improve_step_failed", step_number=step.get("step_number"))
        return step

    # ── Private helpers ──────────────────────────────────────────────

    async def _generate_with_retry(self, prompt: str, expected_steps: int) -> dict:
        """Call Gemini and parse JSON, retry once on failure."""
        result = await self._call_gemini(prompt)
        parsed = self._parse_json(result)
        if self._is_valid_proposal(parsed, expected_steps):
            return self._validate_proposal(parsed)

        logger.warning("sequence_agent_invalid_json_retrying", raw=result[:200])
        result2 = await self._call_gemini(prompt)
        parsed2 = self._parse_json(result2)
        if self._is_valid_proposal(parsed2, expected_steps):
            return self._validate_proposal(parsed2)

        logger.error("sequence_agent_failed_twice", raw=result2[:200])
        raise ValueError("SequenceAgent failed to return valid JSON after 2 attempts")

    async def _call_gemini(self, prompt: str) -> str:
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
        cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = [l for l in cleaned.split("\n") if not l.strip().startswith("```")]
            cleaned = "\n".join(lines).strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _is_valid_proposal(parsed, expected_steps: int) -> bool:
        return (
            isinstance(parsed, dict)
            and "steps" in parsed
            and isinstance(parsed["steps"], list)
            and len(parsed["steps"]) >= 1
        )

    @staticmethod
    def _validate_proposal(proposal: dict) -> dict:
        """Enforce subject length limits across all steps."""
        for step in proposal.get("steps", []):
            SequenceAgent._validate_step(step)
        return proposal

    @staticmethod
    def _validate_step(step: dict) -> dict:
        if step.get("subject") and len(step["subject"]) > 50:
            step["subject"] = step["subject"][:47] + "..."
        paragraphs = step.get("body_paragraphs", [])
        if not isinstance(paragraphs, list):
            step["body_paragraphs"] = [str(paragraphs)]
        elif len(paragraphs) < 2:
            step["body_paragraphs"] = paragraphs + ["Contact us to learn more."]
        elif len(paragraphs) > 4:
            step["body_paragraphs"] = paragraphs[:4]
        return step
