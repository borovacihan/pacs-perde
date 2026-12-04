"""Receive DICOM on the Compose network and store it through Orthanc REST."""

import base64
import json
import logging
import os
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from pynetdicom import AE, ALL_TRANSFER_SYNTAXES, AllStoragePresentationContexts, _config, evt
from pynetdicom.sop_class import Verification


logger = logging.getLogger(__name__)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


ORTHANC_HTTP = build_opener(ProxyHandler({}), NoRedirect())


def log_rejection(event):
    response = event.assoc.acceptor.primitive
    logger.warning("DICOM association rejected (source %d, reason %d)", response.result_source, response.diagnostic)


def store_instance(event, instances_url, authorization, max_bytes):
    try:
        # pynetdicom spools the encoded Part 10 file to the container's tmpfs.
        # Forward it without decoding or re-encoding the pixels.
        with event.dataset_path.open("rb") as dicom_file:
            length = os.fstat(dicom_file.fileno()).st_size
            if not 0 < length <= max_bytes:
                logger.warning("DICOM instance exceeds the receiver limit")
                return 0xA700
            headers = {
                "Content-Type": "application/dicom",
                "Content-Length": str(length),
            }
            if authorization:
                headers["Authorization"] = authorization
            request = Request(instances_url, data=dicom_file, headers=headers, method="POST")
            with ORTHANC_HTTP.open(request, timeout=20) as response:
                result = json.loads(response.read(64 * 1024))

        if not isinstance(result, dict) or result.get("Status") not in {"Success", "AlreadyStored"} or not result.get("ID"):
            logger.warning("Orthanc did not confirm receipt of a DICOM instance")
            return 0xA700
        logger.info("DICOM C-STORE forwarded to Orthanc (%s)", result["Status"])
        return 0x0000
    except (OSError, ValueError) as exc:
        # HTTP bodies and DICOM identifiers can include patient information.
        logger.warning("DICOM C-STORE forwarding failed (%s)", type(exc).__name__)
        return 0xA700


def healthcheck():
    ae = AE(ae_title=os.environ.get("ORTHANC_DICOM_AET", "ORTHANC"))
    ae.acse_timeout = ae.dimse_timeout = ae.network_timeout = 2
    ae.add_requested_context(Verification)
    association = ae.associate(
        "127.0.0.1", int(os.environ.get("PACS_DICOM_PORT", "11112")),
        ae_title=os.environ.get("PACS_DICOM_AET", "PACS_PERDE"),
    )
    if not association.is_established:
        return False
    try:
        return getattr(association.send_c_echo(), "Status", None) == 0
    finally:
        association.release()


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("pynetdicom").setLevel(logging.WARNING)
    url = os.environ.get("ORTHANC_URL", "http://orthanc:8042").rstrip("/")
    address = urlsplit(url)
    if address.scheme not in {"http", "https"} or not address.hostname or address.username or address.query or address.fragment:
        raise ValueError("ORTHANC_URL must be an HTTP(S) base URL without credentials")

    user = os.getenv("ORTHANC_USER")
    password = os.getenv("ORTHANC_PASSWORD")
    if bool(user) != bool(password):
        raise ValueError("Set ORTHANC_USER and ORTHANC_PASSWORD together")
    authorization = None
    if user and password:
        credentials = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
        authorization = f"Basic {credentials}"

    _config.STORE_RECV_CHUNKED_DATASET = True
    aet = os.environ.get("PACS_DICOM_AET", "PACS_PERDE")
    host = os.environ.get("PACS_DICOM_BIND_HOST", "127.0.0.1")
    port = int(os.environ.get("PACS_DICOM_PORT", "11112"))
    max_bytes = int(os.environ.get("PACS_DICOM_MAX_BYTES", str(128 * 1024 * 1024)))
    ae = AE(ae_title=aet)
    ae.require_called_aet = True
    ae.require_calling_aet = [os.environ.get("ORTHANC_DICOM_AET", "ORTHANC")]
    ae.maximum_associations = 4
    ae.acse_timeout = 10
    ae.dimse_timeout = 30
    ae.network_timeout = 30
    ae.add_supported_context(Verification)
    for context in AllStoragePresentationContexts:
        ae.add_supported_context(context.abstract_syntax, ALL_TRANSFER_SYNTAXES)

    logger.info("DICOM receiver listening as %s on port %d", aet, port)
    ae.start_server(
        (host, port),
        evt_handlers=[
            (evt.EVT_C_STORE, store_instance, [f"{url}/instances", authorization, max_bytes]),
            (evt.EVT_REJECTED, log_rejection),
        ],
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["--healthcheck"]:
        sys.exit(0 if healthcheck() else 1)
    main()
