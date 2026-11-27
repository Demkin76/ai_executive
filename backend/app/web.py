"""Authenticated API with the built UI, for the loopback-only LIVE service."""
from pathlib import Path
from fastapi.staticfiles import StaticFiles
from .main import app

app.mount('/',StaticFiles(directory=Path(__file__).resolve().parents[2]/'frontend/dist',html=True),name='workspace')
