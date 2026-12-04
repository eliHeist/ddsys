"""Which AI drafts estimates. settings.AI_PROVIDER picks it: "anthropic" (default) or "openai"; without a key for
it, `get_drafter()` is None and the "Draft with AI" button is hidden.

A drafter has one method, `draft(brief, price_list, examples) -> DraftEstimate`. It only suggests costs: the
estimate service takes price-list costs from the price list itself, and the pricing rules are applied by the
system, never by the AI."""
from django.conf import settings

SYSTEM_PROMPT = """You estimate the COSTS of jobs for Dakdot Creations, a design, printing and digital agency in \
Kampala, Uganda. Amounts are in Ugandan shillings (UGX).

From the job description, list every cost Dakdot will pay to deliver it: materials and printing, staff time \
(hours of design, development, project management, installation), outsourced work, transport and delivery, \
and recurring fees such as hosting or domains (give the monthly cost and how many months the job includes).

Use the price list whenever an item fits, with its id and its unit cost. When nothing fits, suggest a realistic \
current Kampala cost and set confidence to low or medium; never invent a price-list id. Give costs only, never \
selling prices or profit: Dakdot adds overhead and margin itself. Do not include overhead or profit lines. \
If the description leaves things open (quantities, sizes, finishing, deadlines), make a reasonable assumption, \
state it, and list the question to ask the client."""


def build_prompt(brief, price_list, examples):
    """The user message: the brief, the price list, and costed jobs Dakdot approved before. No client details."""
    items = "\n".join(f"- id {i.pk}: {i.name} | {i.get_category_display()} | costs {i.unit_cost:.0f} per {i.unit}"
                      + (f" | {i.notes}" if i.notes else "") for i in price_list) or "(empty)"
    past = "\n".join(f"- {e}" for e in examples) or "(none yet)"
    return f"<price_list>\n{items}\n</price_list>\n\n<past_jobs>\n{past}\n</past_jobs>\n\n<job>\n{brief.strip()}\n</job>"


def get_drafter():
    provider = (settings.AI_PROVIDER or "anthropic").lower()
    if provider == "openai":
        if not settings.OPENAI_API_KEY:
            return None
        from .openai_drafter import OpenAIDrafter
        return OpenAIDrafter(settings.OPENAI_API_KEY, settings.AI_MODEL or "")
    if not settings.ANTHROPIC_API_KEY:
        return None
    from .anthropic_drafter import AnthropicDrafter
    return AnthropicDrafter(settings.ANTHROPIC_API_KEY, settings.AI_MODEL or "claude-opus-5-5")


def ai_available():
    provider = (settings.AI_PROVIDER or "anthropic").lower()
    return bool(settings.OPENAI_API_KEY if provider == "openai" else settings.ANTHROPIC_API_KEY)
