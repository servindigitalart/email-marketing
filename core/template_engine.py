from datetime import datetime
from jinja2 import Environment, BaseLoader
from premailer import transform

BASE_EMAIL_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{{ subject }}</title>
<style>
  body { margin: 0; padding: 0; background-color: #f4f4f5; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; }
  .wrapper { max-width: 600px; margin: 0 auto; background: #ffffff; }
  .header { background-color: {{ primary_color }}; padding: 32px 40px; text-align: center; }
  .header-name { color: #ffffff; font-size: 22px; font-weight: 700; letter-spacing: -0.5px; margin: 0; }
  .header-tagline { color: rgba(255,255,255,0.85); font-size: 13px; margin: 4px 0 0; }
  .body-content { padding: 40px 40px 32px; }
  .headline { font-size: 26px; font-weight: 700; color: #111827; line-height: 1.3; margin: 0 0 20px; }
  .paragraph { font-size: 16px; line-height: 1.7; color: #374151; margin: 0 0 16px; }
  .cta-wrapper { text-align: center; margin: 32px 0 24px; }
  .cta-button { display: inline-block; background-color: {{ primary_color }}; color: #ffffff !important; text-decoration: none; padding: 16px 36px; border-radius: 8px; font-size: 16px; font-weight: 600; letter-spacing: 0.2px; }
  .cta-subtext { font-size: 13px; color: #9ca3af; margin: 10px 0 0; }
  .ps { font-size: 14px; color: #6b7280; font-style: italic; margin: 24px 0 0; border-top: 1px solid #f3f4f6; padding-top: 20px; }
  .footer { background-color: #f9fafb; padding: 24px 40px; border-top: 1px solid #e5e7eb; }
  .footer-text { font-size: 12px; color: #9ca3af; text-align: center; line-height: 1.6; }
  .unsubscribe { color: #9ca3af; text-decoration: underline; }
</style>
</head>
<body>
<div class="wrapper">
  <!-- Header -->
  <div class="header">
    {% if clinic_logo_url %}
    <img src="{{ clinic_logo_url }}" alt="{{ clinic_name }}" height="40" style="margin-bottom: 8px; display: block; margin-left: auto; margin-right: auto;">
    {% endif %}
    <p class="header-name">{{ clinic_name }}</p>
    {% if clinic_tagline %}
    <p class="header-tagline">{{ clinic_tagline }}</p>
    {% endif %}
  </div>

  <!-- Body -->
  <div class="body-content">
    <h1 class="headline">{{ headline }}</h1>
    {% for paragraph in body_paragraphs %}
    <p class="paragraph">{{ paragraph }}</p>
    {% endfor %}

    <!-- CTA -->
    <div class="cta-wrapper">
      <a href="{{ cta_url }}" class="cta-button">{{ cta_text }}</a>
      {% if cta_subtext %}
      <p class="cta-subtext">{{ cta_subtext }}</p>
      {% endif %}
    </div>

    {% if ps_line %}
    <p class="ps">P.S. {{ ps_line }}</p>
    {% endif %}
  </div>

  <!-- Footer -->
  <div class="footer">
    <p class="footer-text">
      {{ clinic_name }}<br>
      {% if clinic_address %}{{ clinic_address }}<br>{% endif %}
      <a href="{{ unsubscribe_url }}" class="unsubscribe">Unsubscribe</a>
      &nbsp;&middot;&nbsp;
      &copy; {{ current_year }} {{ clinic_name }}
    </p>
  </div>
</div>
</body>
</html>
"""


class TemplateEngine:
    """Renders branded HTML emails per clinic using Jinja2 + premailer CSS inlining."""

    def __init__(self):
        self._env = Environment(loader=BaseLoader(), autoescape=True)

    def render(
        self,
        content: dict,
        clinic_branding: dict,
        cta_url: str,
        unsubscribe_url: str,
    ) -> tuple[str, str]:
        """
        Renders the HTML email and returns (html, plain_text).

        content: output from ContentAgent.generate_campaign_email()
        clinic_branding: output from get_default_branding()
        """
        template = self._env.from_string(BASE_EMAIL_TEMPLATE)

        html_raw = template.render(
            subject=content.get("subject", ""),
            headline=content.get("headline", ""),
            body_paragraphs=content.get("body_paragraphs", []),
            cta_text=content.get("cta_text", "Learn More"),
            cta_subtext=content.get("cta_subtext"),
            cta_url=cta_url,
            ps_line=content.get("ps_line"),
            unsubscribe_url=unsubscribe_url,
            current_year=datetime.now().year,
            **clinic_branding,
        )

        # Inline CSS for email client compatibility
        html_inlined = transform(html_raw)

        # Generate plain text version
        paragraphs_text = "\n\n".join(content.get("body_paragraphs", []))
        plain_text = (
            f"{content.get('headline', '')}\n\n"
            f"{paragraphs_text}\n\n"
            f"{content.get('cta_text', '')}: {cta_url}\n\n"
            f"---\n"
            f"To unsubscribe: {unsubscribe_url}\n"
        )

        return html_inlined, plain_text

    def get_default_branding(self, clinic: dict) -> dict:
        """
        Build branding dict from clinics table row.
        Falls back to MEDPLATFORM defaults if clinic has no branding.
        """
        specialty_colors = {
            "dermatology": "#8B5CF6",
            "orthopedics": "#2563EB",
            "dental": "#0891B2",
            "med_spa": "#EC4899",
        }
        specialty = (clinic.get("specialty") or "").lower()
        primary_color = specialty_colors.get(specialty, "#007AE6")

        return {
            "clinic_name": clinic.get("name", "Your Clinic"),
            "primary_color": primary_color,
            "secondary_color": "#f9fafb",
            "clinic_logo_url": clinic.get("logo_url"),
            "clinic_tagline": f"{(clinic.get('specialty') or '').title()} · {clinic.get('city', '')}",
            "clinic_address": f"{clinic.get('city', '')}, {clinic.get('state', '')}",
        }
