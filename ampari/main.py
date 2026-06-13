"""Process entrypoint: run the ASGI app under uvicorn with uvloop."""

from __future__ import annotations

from ampari.app import create_app
from ampari.config import get_settings

# Module-level ASGI app for `uvicorn ampari.main:app` and Docker CMD.
app = create_app()


def main() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "ampari.main:app",
        host=settings.host,
        port=settings.port,
        loop="uvloop",
        http="httptools",
        access_log=False,
    )


if __name__ == "__main__":
    main()
