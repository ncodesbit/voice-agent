"""`python -m scheduling_api`: run the API under uvicorn with structured logging."""

from __future__ import annotations

import uvicorn

from scheduling_api.app import create_app
from scheduling_api.config import Settings
from scheduling_api.observability import configure_logging


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)
    uvicorn.run(
        create_app(settings),
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,  # keep our JSON formatter
        access_log=False,  # RequestContextMiddleware logs requests with timings
    )


if __name__ == "__main__":
    main()
