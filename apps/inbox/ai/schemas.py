from typing import Literal

from pydantic import BaseModel, Field

Intent = Literal["greeting", "hours_location", "thanks", "balance", "document_request", "order_status",
                 "price_question", "negotiation", "payment", "complaint", "new_work", "other"]


class ReplyDraft(BaseModel):
    reply: str = Field(description="The WhatsApp reply to send, as Dakdot staff. Plain text, short.")
    intent: Intent = Field(description="What the client's latest message is about")
    sensitive: bool = Field(description="True when a person at Dakdot should check this reply before it is sent")
    reason: str = Field(description="One short line: why it is sensitive, or why it is routine")
    attach: str | None = Field(None, description="Number of ONE of this client's documents listed in the context to "
                                                 "send as a PDF with the reply (e.g. INV261000111), or null")
    confidence: Literal["low", "medium", "high"] = Field(description="How sure you are the reply is right and complete")
