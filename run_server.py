import uvicorn
import logging
import sys
from backend.app.config import BIND_HOST, PORT, LOG_LEVEL
from backend.app.main import app

# Enable logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("pacs_perde_entrypoint")

if __name__ == "__main__":
    logger.info("Starting PACS Perde on %s:%s", BIND_HOST, PORT)
    try:
        uvicorn.run(
            app,
            host=BIND_HOST,
            port=PORT,
            log_level=LOG_LEVEL.lower(),
            reload=False,
            workers=1
        )
    except Exception as e:
        logger.error(f"Uvicorn server crashed: {e}")
        sys.exit(1)
