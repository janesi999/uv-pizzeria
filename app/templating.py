from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.money import format_eur, format_eur_input
from app.timeutil import dmhm, hhmm

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["eur"] = format_eur
templates.env.filters["eur_input"] = format_eur_input
templates.env.filters["hhmm"] = hhmm
templates.env.filters["dmhm"] = dmhm
