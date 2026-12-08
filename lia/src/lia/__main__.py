"""``python -m lia``: Lia's API on port 8000."""

import logging

import uvicorn

from lia.app import create_app
from lia.config import Settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(create_app(Settings()), host="0.0.0.0", port=8000)  # noqa: S104 (in the stack)


if __name__ == "__main__":
    main()
