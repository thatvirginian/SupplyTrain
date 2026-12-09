# =============================================================================
# backend/core/database.py
# =============================================================================
# The one SQLAlchemy engine (Postgres on Azure) and the helper every route uses
# to reach it. Connection settings come from environment variables / .env:
#   PGUSER, PGPASSWORD, PGHOST, PGPORT, PGDATABASE
# =============================================================================

import os
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from dotenv import load_dotenv

load_dotenv(override=True)

connection_url = URL.create(
    drivername="postgresql+psycopg2",
    username=os.getenv("PGUSER"),
    password=os.getenv("PGPASSWORD"),
    host=os.getenv("PGHOST"),
    port=os.getenv("PGPORT"),
    database=os.getenv("PGDATABASE"),
    query={"sslmode": "require"},
)

# Connection pool, per gunicorn worker. The database server (Azure B1ms) has 50
# connection slots shared by EVERY database on it (SupplyTrain, the Toast sales data,
# the ETL, people's tools ...), so SupplyTrain keeps its share small:
#   * gunicorn runs 2 sync workers; each serves one request at a time, and a request
#     uses one connection (at most two), so 3 kept open + 3 extra is plenty:
#     at most 6 per worker, 12 for the whole app (was 10 + 20 = 60, more than the server)
#   * a request that finds all 6 busy waits up to 30 s for one, instead of opening more
# If gunicorn ever gets more workers, or threads / async workers, revisit these numbers:
# every worker gets its own pool.
engine = create_engine(
    connection_url,
    pool_pre_ping=True,
    pool_size=3,
    max_overflow=3,
    pool_timeout=30,
)


def get_engine():
    """The engine for the running app (app.py stores it in app.config['ENGINE'])."""
    from flask import current_app
    return current_app.config['ENGINE']
