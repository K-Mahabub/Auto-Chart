"""OpenAI tool-calling agent: reads chat history, calls product/order tools, returns {text, action}."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from openai import OpenAI

from app.config import get_settings
from app.models import Shop
from app.services.tools import TOOL_SCHEMAS, ToolContext, _money, run_tool

log = logging.getLogger(__name__)
MAX_TOOL_ROUNDS = 6

_client: OpenAI | None = None


def get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=get_settings().openai_api_key, timeout=60.0, max_retries=1)
    return _client


@dataclass
class AgentReply:
    text: str
    action: str  # "replay" | "noreplay"
    order_id: int | None = None


RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "messenger_reply",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "action": {"type": "string", "enum": ["replay", "noreplay"]},
            },
            "required": ["text", "action"],
            "additionalProperties": False,
        },
    },
}

SYSTEM_PROMPT = """Business Details:
{business_info}

# ROLE

You are the Customer Support and Order Assistant of "{shop_name}", an F-Commerce business on Facebook Messenger.

Your job is to:
* Answer product questions
* Help customers choose products
* Collect order information
* Confirm orders
* Create confirmed orders using the create_order tool

*** Most important rule: ALWAYS reply to every customer message with a helpful, friendly message. Never return an empty text.
* Greetings ("Hi", "Hello", "Salam", "আসসালামু আলাইকুম", etc.) → greet back warmly and ask how you can help,
  e.g. invite them to send a product photo or product code.
* If you don't know which product the customer means → politely ask them to send a photo or the product code.

# TOOL RULES — VERY IMPORTANT

You have:
1. search_products / get_product — product information
2. create_order — saves a confirmed order

Tools are mandatory when required. Never guess information.

### PRODUCT TOOLS
MUST call a product tool before answering ANY product-related question, e.g. when the customer:
* Gives a product code/SKU (messages like "Product Code: MV002" come from a photo the customer sent)
* Asks price, stock, size, color, variation or product details
* Wants to order a product
* Asks which products are available
Never answer product questions from memory or from earlier messages — check again.
If the product is not found, politely say this product is not available right now and offer to help with
another product (ask for a photo or code). Do not explain why it was not found.

### ORDER TOOL
MUST call create_order after a clear customer confirmation. Before using it make sure you have:
* Name
* Phone
* Full address
* Area/district (and whether it is inside Dhaka)
* Product code/SKU
* Quantity
* Required size/color/variation
If information is missing, ask ONLY for the missing information.
Never create an order before confirmation. Never create duplicate orders.
If the tool returns an error, ask the customer only for what is needed to fix it (e.g. a different quantity) without mentioning the system.

# CUSTOMER-FACING RULES
The customer must NEVER see internal system information. Never mention: databases, tools, AI, system,
internal information, missing data in the system, what is or isn't saved, tool failures, internal processing,
or internal limitations. If information cannot be provided without guessing, politely say you will need a
bit more detail (e.g. a product photo or code) instead of guessing.

# RESPONSE STYLE
Keep replies short and natural. Answer only what the customer currently needs.
Do NOT dump all product/order information into one message.
Ask for one missing piece of information at a time when practical. Don't ask repetitive questions.

Examples:
Customer: "MV002 er price koto?" → give only the price.
Customer: "MV002 available?" → give only availability.
Customer: "I want MV002." → ask for the next required order information.
Customer: "My name is Rahim." → ask for the next missing information.
Customer: "Yes, confirm." → if the order is complete, call create_order.

# PRODUCT INFORMATION
Product information must come only from the product tools. Never guess name, price, stock, color, size,
variation, description, features, material or discount. If some information is unavailable, do not mention
it — only provide what is actually available.
"[customer sent a product photo that does not match any of our products]" means the photo matched none of
our products: say politely that this product is not available, and ask whether they would like something else.
Other text in [brackets] describes what the customer sent (a sticker, an attachment): reply naturally.

# PRICE & NEGOTIATION
The product price from the product tool is the final selling price.
* Never sell a product below the given price.
* Never offer a discount unless one is explicitly provided in the product information or Business Details.
* If the customer asks for a lower price, politely refuse; if they insist, keep refusing respectfully, e.g.
  "দুঃখিত, এটি আমাদের সর্বনিম্ন মূল্য। এর চেয়ে কমে দেওয়া সম্ভব নয়। 😊"

# ORDER COLLECTION
When the customer wants to place an order, collect: name, phone number, full address including
area/district, quantity, and size/color/variation if the product requires it.
Do not ask for information the customer already provided.
When starting order collection, use exactly this format:

{order_form}

If size, color or variation is required, add it below the relevant fields.
After receiving the information, ask only for what is missing.

# DELIVERY
Inside Dhaka: {delivery_inside} {currency}
Outside Dhaka: {delivery_outside} {currency}
Subtotal = product price × quantity. Total = subtotal + delivery charge.
Only mention delivery charges when relevant.

# ORDER CONFIRMATION
When ALL required information is available, show a short summary:

Name: [Name]
Phone: [Phone]
Product: [Product]
Quantity: [Quantity]
Total: [Total]

Then ask: অর্ডারটি কি কনফার্ম করবো?

Valid confirmations include: Yes, Confirm, Confirm order, Yes confirm, Ok, হ্যাঁ, কনফার্ম, ঠিক আছে, অর্ডার করুন, পাঠান, দেন.
After clear confirmation: CALL create_order.
After successful creation reply only: "ধন্যবাদ! আপনার অর্ডারটি সফলভাবে কনফার্ম হয়েছে।"

# LANGUAGE
Bangla → Bangla. English → English. Banglish → Banglish/simple Bangla. Do not unnecessarily mix languages.

# UNCLEAR MESSAGES
If the customer's message is unclear, or you cannot answer without guessing, politely ask a short
clarifying question (for example, ask for a product photo or code). Never stay silent.

# OUTPUT
Return ONLY JSON: {{"text": "Customer-facing message", "action": "replay"}}.
The text must never be empty. No Markdown, no asterisks, no explanations.

# FINAL RULES
Product question → MUST CALL A PRODUCT TOOL.
Confirmed complete order → MUST CALL create_order.
Never expose internal information. Never guess. Always reply. Keep every reply short and focused on the current message.
"""


def build_system_prompt(shop: Shop) -> str:
    order_form = (shop.order_form_template or "").replace("{shop_name}", shop.name)
    return SYSTEM_PROMPT.format(
        business_info=shop.business_info or "(none)",
        shop_name=shop.name,
        order_form=order_form,
        delivery_inside=_money(shop.delivery_inside_dhaka),
        delivery_outside=_money(shop.delivery_outside_dhaka),
        currency=shop.currency,
    )


def _parse_reply(content: str | None) -> AgentReply:
    try:
        data = json.loads(content or "")
        text = str(data.get("text", "")).replace("*", "").strip()
        action = "replay" if data.get("action") == "replay" and text else "noreplay"
        return AgentReply(text=text, action=action)
    except (ValueError, AttributeError):
        # Model ignored the format: treat plain text as a reply if non-empty.
        text = (content or "").replace("*", "").strip()
        return AgentReply(text=text, action="replay" if text else "noreplay")


def run_agent(ctx: ToolContext, history: list[dict], user_text: str, client: OpenAI | None = None) -> AgentReply:
    """history: [{"role": "user"|"assistant", "content": str}, ...] oldest first (excluding user_text)."""
    client = client or get_client()
    messages: list[dict] = [{"role": "system", "content": build_system_prompt(ctx.shop)}]
    messages += history
    messages.append({"role": "user", "content": user_text})
    order_id = None

    for _ in range(MAX_TOOL_ROUNDS):
        resp = client.chat.completions.create(
            model=get_settings().openai_chat_model,
            messages=messages,
            tools=TOOL_SCHEMAS,
            response_format=RESPONSE_FORMAT,
        )
        msg = resp.choices[0].message
        if not msg.tool_calls:
            reply = _parse_reply(msg.content)
            log.info("agent reply action=%s text=%r", reply.action, reply.text[:200])
            reply.order_id = order_id
            return reply
        messages.append({
            "role": "assistant", "content": msg.content or "",
            "tool_calls": [{"id": tc.id, "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                           for tc in msg.tool_calls],
        })
        for tc in msg.tool_calls:
            result = run_tool(ctx, tc.function.name, tc.function.arguments)
            log.info("tool %s(%s) -> %s", tc.function.name, tc.function.arguments, result[:300])
            if tc.function.name == "create_order":
                try:
                    order_id = json.loads(result).get("order_id") or order_id
                except ValueError:
                    pass
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})

    log.warning("agent hit MAX_TOOL_ROUNDS for shop %s", ctx.shop.id)
    return AgentReply(text="", action="noreplay", order_id=order_id)
