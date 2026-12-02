# Hotel Booking · P07

Modular-monolith hotel booking application with a FastAPI adapter and PostgreSQL persistence.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
docker compose up -d
```

## Run

```bash
python -m unittest -v
lint-imports
python main.py --demo
python main.py --race
python main.py
```

API: http://localhost:5080  
OpenAPI contract: http://localhost:5080/openapi.yaml

To preserve database data when stopping PostgreSQL, use `docker compose down` (not `down -v`).
