import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

engine = create_engine(URL.create(
    "postgresql+psycopg",
    host="127.0.0.1",
    port=int(os.getenv("DB_PORT", "5433")),
    database=os.getenv("POSTGRES_DB", "wine_agent"),
    username=os.getenv("POSTGRES_USER", "wine"),
    password=os.getenv("POSTGRES_PASSWORD", "wine_local"),
), pool_pre_ping=True)
