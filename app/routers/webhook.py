"""Facebook Messenger webhook – one URL for every connected page."""
import json
import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app.config import get_settings
from app.security import verify_fb_signature
from app.services.pipeline import process_payload

router = APIRouter(prefix="/webhook", tags=["webhook"])
log = logging.getLogger(__name__)


@router.get("/messenger", response_class=PlainTextResponse)
def verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == get_settings().fb_verify_token:
        return q.get("hub.challenge", "")
    raise HTTPException(status_code=403, detail="Verification failed")


@router.post("/messenger")
async def receive(request: Request, background: BackgroundTasks):
    body = await request.body()
    s = get_settings()
    if s.verify_signature and not verify_fb_signature(
            body, request.headers.get("X-Hub-Signature-256"), s.fb_app_secret):
        raise HTTPException(status_code=403, detail="Bad signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    # Answer Facebook immediately; the AI work happens after the response is sent.
    background.add_task(process_payload, payload)
    return {"status": "ok"}
