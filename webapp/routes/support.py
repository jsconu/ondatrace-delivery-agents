"""Public help without account, database or model dependencies."""
from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates
from pmo_agents.config import settings
from pmo_agents.support import product_help

router = APIRouter()
# Public help deliberately avoids database-backed navigation/context processors.
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


@router.get("/support")
def support_view(request: Request, q: str = ""):
    content = product_help(q, email=settings.support_email, portal_url=settings.support_portal_url)
    return templates.TemplateResponse(request, "support.html", content)
