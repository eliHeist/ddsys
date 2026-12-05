"""Claude writes post captions (and ideas for the month) from a short brief. Sent: Dakdot's public details, the
price list's selling prices and recent posts' captions. Never clients' details. Claude never sets a price or an
offer: any amount in a caption that is not on the price list or in the brief is flagged for staff to check.
Tests replace `get_writer` with a fake."""
import anthropic
from django.core.exceptions import ValidationError
from django.utils import timezone
from pydantic import BaseModel, Field

from apps.core.models import CompanySettings
from apps.pricing.models import CostItem

MAX_CAPTION = 2200  # Instagram's limit (confirm)
MAX_HASHTAGS = 30  # Instagram's limit (confirm)

SYSTEM_PROMPT = """You write Instagram posts for Dakdot Creations, a creative and printing business in Kampala, \
Uganda. Write in clear, warm, confident English that Ugandan customers relate to; no slang overload, at most a \
few emojis. Open with a line that stops the scroll, then the value to the customer, then a call to action \
(how to order: DM us or call/WhatsApp the phone given).

Rules:
- Prices: only selling prices from <price_list>, written as UGX 50,000. Never invent a price, discount, offer or \
deadline; use one only if the brief gives it.
- No claims you can't support from the brief (awards, client names, "best in Uganda").
- caption: at most 1,800 characters, without hashtags.
- hashtags: 8 to 15, mixing local (#Kampala #Uganda #UgandanBusiness) and topic tags; each starts with #.
- alt_text: describe what the picture should show, for people who can't see it (one or two sentences).
- notes: what staff should check before posting (a price to confirm, a picture to take)."""


class CaptionDraft(BaseModel):
    caption: str = Field(description="The post text, without hashtags")
    hashtags: list[str] = Field(description="8 to 15 hashtags, each starting with #")
    alt_text: str = Field(description="What the picture shows, for screen readers")
    best_time: str = Field(description="When to post, e.g. 'Tuesday around 7 pm', with a short reason")
    notes: list[str] = Field(description="Things staff should check before it goes out")


class PostIdea(BaseModel):
    brief: str = Field(description="One or two sentences: what the post is about and its angle")
    why: str = Field(description="Why now: season, holiday, or what sells")


class Ideas(BaseModel):
    ideas: list[PostIdea]


def context(recent_captions=()):
    company = CompanySettings.load()
    parts = [f"<dakdot>\nName: {company.name}\nPhone: {company.phone}\nEmail: {company.email}\n"
             f"Address: {company.address}\n</dakdot>"]
    items = CostItem.objects.filter(is_active=True, sell_price__isnull=False).order_by("category", "name")
    lines = [f"- {i.name}: UGX {i.sell_price:,.0f} per {i.unit}" for i in items]
    parts.append("<price_list>\n" + ("\n".join(lines) or "(no selling prices yet)") + "\n</price_list>")
    if recent_captions:
        parts.append("<recent_posts>\n" + "\n---\n".join(c[:400] for c in recent_captions) + "\n</recent_posts>")
    parts.append(f"Today is {timezone.localdate():%A %d %B %Y}.")
    return "\n\n".join(parts)


def allowed_amounts(brief=""):
    """Amounts a caption may mention: the price list's selling prices and any in the brief."""
    from apps.inbox.context import amounts_in

    amounts = set(CostItem.objects.filter(is_active=True, sell_price__isnull=False).values_list("sell_price", flat=True))
    return amounts | amounts_in(brief)


class AnthropicWriter:
    name = "Claude"

    def __init__(self, api_key, model_name):
        self.client = anthropic.Anthropic(api_key=api_key, timeout=120.0)
        self.model = model_name

    def _ask(self, prompt, output, effort):
        try:
            response = self.client.beta.messages.parse(
                model=self.model, max_tokens=8000, system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}], output_format=output,
                output_config={"effort": effort}, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except anthropic.AuthenticationError:
            raise ValidationError("The AI key is not valid. Check ANTHROPIC_API_KEY.")
        except anthropic.RateLimitError:
            raise ValidationError("The AI is busy (rate limit). Try again in a minute.")
        except anthropic.APIStatusError as error:
            raise ValidationError(f"The AI service failed ({error.status_code}). Try again, or write it yourself.")
        except anthropic.APIConnectionError:
            raise ValidationError("Could not reach the AI service. Check the internet connection.")
        if response.stop_reason == "refusal":
            raise ValidationError("The AI declined this brief. Write the caption yourself.")
        if response.stop_reason == "max_tokens" or response.parsed_output is None:
            raise ValidationError("The AI's answer was cut off or unreadable. Try again.")
        return response.parsed_output

    def caption(self, brief, ctx):
        return self._ask(f"{ctx}\n\n<brief>\n{brief}\n</brief>\n\nWrite this Instagram post.", CaptionDraft, "medium")

    def ideas(self, count, ctx):
        return self._ask(f"{ctx}\n\nSuggest {count} Instagram post ideas for the next month: varied (products, "
                         "behind the scenes, tips, seasonal), each tied to something on the price list or the "
                         "season. Don't repeat the recent posts.", Ideas, "low")


def get_writer():
    from django.conf import settings

    from apps.inbox.ai.replier import model

    if not settings.ANTHROPIC_API_KEY:
        return None
    return AnthropicWriter(settings.ANTHROPIC_API_KEY, model())
