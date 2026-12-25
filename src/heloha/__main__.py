"""Run the server: ``heloha`` or ``python -m heloha``."""

import logging
import os

import uvicorn

from heloha.app import create_app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    uvicorn.run(
        create_app(),
        host=os.environ.get("HELOHA_HOST", "0.0.0.0"),
        port=int(os.environ.get("HELOHA_PORT", "8080")),
        access_log=False,
    )


if __name__ == "__main__":
    main()
