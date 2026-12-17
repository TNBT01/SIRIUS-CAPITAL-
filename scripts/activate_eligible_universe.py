import json

from app.db import SessionLocal
from app.services.universe import activate_eligible_universe


if __name__ == "__main__":
    with SessionLocal() as session:
        print(json.dumps(activate_eligible_universe(session), indent=2))
