"""Draft costs with Claude (the official anthropic SDK). Structured output: the reply is validated into
DraftEstimate by the SDK. Refusals are retried on a fallback model by the API itself (server-side fallback)."""
import anthropic
from django.core.exceptions import ValidationError

from .base import SYSTEM_PROMPT, build_prompt
from .schemas import DraftEstimate


class AnthropicDrafter:
    name = "Claude"

    def __init__(self, api_key, model):
        self.client = anthropic.Anthropic(api_key=api_key, timeout=120.0)
        self.model = model

    def draft(self, brief, price_list, examples):
        try:
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": build_prompt(brief, price_list, examples)}],
                output_format=DraftEstimate,
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError:
            raise ValidationError("The AI key is not valid. Check ANTHROPIC_API_KEY.")
        except anthropic.RateLimitError:
            raise ValidationError("The AI is busy (rate limit). Try again in a minute.")
        except anthropic.APIStatusError as error:
            raise ValidationError(f"The AI service failed ({error.status_code}). Try again, or cost it by hand.")
        except anthropic.APIConnectionError:
            raise ValidationError("Could not reach the AI service. Check the internet connection.")
        if response.stop_reason == "refusal":
            raise ValidationError("The AI declined this description. Cost it by hand.")
        if response.stop_reason == "max_tokens" or response.parsed_output is None:
            raise ValidationError("The AI's answer was cut off or unreadable. Shorten the description and try again.")
        return response.parsed_output
