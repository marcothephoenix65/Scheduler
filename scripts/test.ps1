$ErrorActionPreference = "Stop"

$env:DATABASE_URL = "postgresql+psycopg://app:app@localhost:5433/scheduler_test"

python -m alembic upgrade head
python -m pytest

Remove-Item Env:\DATABASE_URL
