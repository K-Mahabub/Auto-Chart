import json

from app.models import Order
from app.services.agent import build_system_prompt, run_agent
from app.services.tools import ToolContext
from tests.fakes import FakeOpenAI, calls, reply, tool_call


def test_product_lookup_then_reply(db, shop):
    fake = FakeOpenAI([calls(tool_call("get_product", {"sku": "MV002"})), reply("MV002 এর দাম ১২৫০ টাকা।")])
    r = run_agent(ToolContext(db=db, shop=shop), [], "MV002 er price koto?", client=fake)
    assert r.action == "replay" and "১২৫০" in r.text
    tool_msg = fake.requests[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and json.loads(tool_msg["content"])["product"]["price"] == "1250"


def test_confirmed_order_creates_one_row(db, shop):
    args = {"customer_name": "Rahim", "phone": "01711000000", "address": "Mirpur 10", "area": "Dhaka",
            "inside_dhaka": True, "items": [{"sku": "MV002", "quantity": 1, "variation": "Black"}],
            "payment_method": "Cash on Delivery", "notes": ""}
    fake = FakeOpenAI([calls(tool_call("create_order", args)),
                       reply("ধন্যবাদ! আপনার অর্ডারটি সফলভাবে কনফার্ম হয়েছে।")])
    history = [{"role": "user", "content": "I want MV002"}, {"role": "assistant", "content": "Name?"}]
    r = run_agent(ToolContext(db=db, shop=shop), history, "হ্যাঁ", client=fake)
    assert r.order_id and db.query(Order).count() == 1
    assert db.get(Order, r.order_id).total == 1330


def test_noreplay_and_asterisks(db, shop):
    r = run_agent(ToolContext(db=db, shop=shop), [], "??", client=FakeOpenAI([reply("", "noreplay")]))
    assert r.action == "noreplay"
    r = run_agent(ToolContext(db=db, shop=shop), [], "hi", client=FakeOpenAI([reply("**Hello**")]))
    assert r.text == "Hello"


def test_system_prompt_uses_shop_settings(shop):
    shop.business_info = "We sell {bags} in Dhaka"
    p = build_system_prompt(shop)
    assert "Marvelle" in p and "80 ৳" in p and "130 ৳" in p and "{bags}" in p
