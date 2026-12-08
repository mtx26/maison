"""Import a person's history into Lia's memory, once, at the switch from Tempo's agent.

Reads JSON lines ``{"role", "content", "created_at"}`` on standard input (Tempo's
``conversation_turn``, exported with ``psql``) and adds them to the memory of the Home Assistant
user given; messages past the retention or already imported are skipped.

    python -m lia.import_history <home-assistant-user-id> < history.jsonl
"""

import json
import sys

from lia.config import Settings
from lia.store import Store, user_scope


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    store = Store(Settings().data_dir / "lia.sqlite3")
    rows = [json.loads(line) for line in sys.stdin if line.strip()]
    added = store.import_messages(user_scope(sys.argv[1]), rows)
    print(f"{added} of {len(rows)} messages imported")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
