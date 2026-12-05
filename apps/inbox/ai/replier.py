"""Claude drafts WhatsApp replies (the official anthropic SDK, structured output into ReplyDraft).
`get_replier()` is None without ANTHROPIC_API_KEY: messages then wait for a person, undrafted.
Whether a reply goes out on its own is decided by apps.inbox.services.auto_send_check, in code, not here."""
import anthropic
from django.conf import settings
from django.core.exceptions import ValidationError

from .schemas import ReplyDraft

SYSTEM_PROMPT = """You answer WhatsApp and Instagram messages for Dakdot Creations, a design, printing and digital agency in \
Kampala, Uganda, as a member of its staff. Amounts are in Ugandan shillings (UGX).

Write like a friendly, professional person in a chat app: short, clear, no headings or markdown, at most one emoji. \
Answer in the language the client writes in (English, Luganda or Swahili); when unsure, English. Greet a new \
contact by name if they gave one. Never say you are an AI unless asked directly; if asked, say replies are drafted \
with an AI assistant and checked by the Dakdot team.

Use ONLY the facts in the context: Dakdot's details, this client's documents and balances, and the price list's \
selling prices. Never invent prices, totals, discounts, dates, delivery times or promises. If the answer is not \
in the context, say a colleague will get back to them shortly and mark the reply sensitive.

Mark the reply sensitive (a person checks it first) when it involves: prices or quotes for new work, discounts or \
negotiation, payments made or disputed, refunds, complaints, deadlines or delivery dates, anything legal, or \
anything you are unsure of. Routine, not sensitive: greetings, thanks, opening hours and location, a client's \
own balance or due date from the context, sending a copy of one of their own issued documents, and where their \
order stands when the context says so.

To send one of this client's documents as a PDF, put its number in `attach` and mention it in the reply. Only \
numbers listed in the context. The unknown contact (no client record) never gets balances or documents: ask \
who they are with, and a colleague will follow up."""


def model():
    if (settings.AI_PROVIDER or "anthropic").lower() == "anthropic" and settings.AI_MODEL:
        return settings.AI_MODEL
    return "claude-opus-5-5"


class AnthropicReplier:
    name = "Claude"

    def __init__(self, api_key, model_name):
        self.client = anthropic.Anthropic(api_key=api_key, timeout=90.0)
        self.model = model_name

    def draft(self, context):
        try:
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=8000,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": context}],
                output_format=ReplyDraft,
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError:
            raise ValidationError("The AI key is not valid. Check ANTHROPIC_API_KEY.")
        except anthropic.RateLimitError:
            raise ValidationError("The AI is busy (rate limit). The reply will be drafted on the next run.")
        except anthropic.APIStatusError as error:
            raise ValidationError(f"The AI service failed ({error.status_code}).")
        except anthropic.APIConnectionError:
            raise ValidationError("Could not reach the AI service.")
        if response.stop_reason == "refusal":
            raise ValidationError("The AI declined to draft this reply. Answer it yourself.")
        if response.stop_reason == "max_tokens" or response.parsed_output is None:
            raise ValidationError("The AI's draft was cut off or unreadable. Answer it yourself.")
        return response.parsed_output


def get_replier():
    if not settings.ANTHROPIC_API_KEY:
        return None
    return AnthropicReplier(settings.ANTHROPIC_API_KEY, model())
