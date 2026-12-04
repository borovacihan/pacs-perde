import logging
import sys

# Enable logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("pacs_perde_entrypoint")

def main() -> None:
    if sys.argv[1:2] == ["--provision-windows-cuda"]:
        from pathlib import Path
        from backend.app.windows_cuda import setup_cuda

        if len(sys.argv) != 5:
            sys.exit("Expected a manifest, runtime directory, and data directory")
        sys.exit(setup_cuda(*(Path(value) for value in sys.argv[2:])))

    import uvicorn
    from backend.app.config import BIND_HOST, PORT, LOG_LEVEL
    from backend.app.main import app

    logger.info("Starting PACS Perde on %s:%s", BIND_HOST, PORT)
    try:
        uvicorn.run(
            app,
            host=BIND_HOST,
            port=PORT,
            log_level=LOG_LEVEL.lower(),
            access_log=False,
            proxy_headers=False,
            reload=False,
            workers=1
        )
    except Exception as error:
        logger.error("Uvicorn server stopped (%s)", type(error).__name__)
        sys.exit(1)


if __name__ == "__main__":
    main()
