"""Draft costs with an OpenAI model (AI_PROVIDER=openai). Needs the `openai` package (uv add openai) and
OPENAI_API_KEY; AI_MODEL names the model. Same prompt and output schema as the Claude drafter."""
from django.core.exceptions import ValidationError

from .base import SYSTEM_PROMPT, build_prompt
from .schemas import DraftEstimate


class OpenAIDrafter:
    name = "ChatGPT"

    def __init__(self, api_key, model):
        try:
            import openai
        except ImportError:
            raise ValidationError("AI_PROVIDER is openai but the openai package is not installed (uv add openai).")
        if not model:
            raise ValidationError("Set AI_MODEL to the OpenAI model to use.")
        self.openai, self.model = openai, model
        self.client = openai.OpenAI(api_key=api_key, timeout=120.0)

    def draft(self, brief, price_list, examples):
        try:
            response = self.client.responses.parse(
                model=self.model, instructions=SYSTEM_PROMPT,
                input=build_prompt(brief, price_list, examples), text_format=DraftEstimate)
        except self.openai.OpenAIError as error:
            raise ValidationError(f"The AI service failed ({type(error).__name__}). Try again, or cost it by hand.")
        if response.output_parsed is None:
            raise ValidationError("The AI's answer was unreadable. Try again, or cost it by hand.")
        return response.output_parsed
