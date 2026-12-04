import io
import uuid
import logging
import socket
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import asynccontextmanager
import cv2
from fastapi import FastAPI, HTTPException, BackgroundTasks, status, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from typing import List, Dict, Any

from backend.app.access import DeploymentAccessMiddleware, load_shared_access
from backend.app.config import LOG_LEVEL, EXPORTS_DIR
from backend.app.storage import db
from backend.app.storage.models import JobCreate, BulkStudiesMask, JobResponse, ApproveRequest, DetectionResponse, AuditEventResponse, SendToPacsRequest, ModalityRegister, ManualDetectionRequest
from backend.app.orthanc_client import OrthancClient, failure_category
from backend.app.jobs import (
    OutputIntegrityError, apply_approved_detections, read_validated_instance,
    run_job_background, validated_export_path, write_validated_archive,
)
from backend.app.ocr import preprocess



# Configure logging
logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

def operation_failed(message: str, error: Exception) -> HTTPException:
    logger.error("%s (%s)", message, failure_category(error))
    return HTTPException(status_code=500, detail=message)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    title="PACS Perde API",
    description="OCR-assisted and template-based burned-in metadata masking for Orthanc PACS",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(DeploymentAccessMiddleware, shared=load_shared_access())


@app.exception_handler(RequestValidationError)
async def request_validation_error(_request, error: RequestValidationError):
    details = [{"loc": item["loc"], "type": item["type"]} for item in error.errors()]
    return JSONResponse(status_code=422, content={"detail": details})

@app.get("/health", tags=["System"])
def get_health():
    """
    Check connectivity with database and Orthanc.
    """
    health_status = {
        "status": "healthy",
        "database": "healthy",
        "orthanc": "unhealthy"
    }
    
    # Check DB
    try:
        conn = db.get_db_connection()
        conn.execute("SELECT 1")
        conn.close()
    except Exception:
        health_status["database"] = "unhealthy"
        health_status["status"] = "degraded"
        
    # Check Orthanc
    try:
        client = OrthancClient()
        system_info = client.get_system_info()
        health_status["orthanc"] = f"healthy (Version: {system_info.get('Version')})"
    except Exception:
        health_status["orthanc"] = "unhealthy"
        health_status["status"] = "degraded"
        
    if health_status["status"] == "degraded":
        return Response(content=None, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
        
    return health_status

@app.post("/pacs-perde/jobs", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
def create_job(payload: JobCreate, background_tasks: BackgroundTasks):
    """
    Starts a masking job for specified Orthanc study, series, or instances.
    """
    job_id = f"{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    logger.info(f"Creating job {job_id} for resourceType={payload.resourceType}")
    
    try:
        db.create_job_record(
            job_id=job_id,
            mode=payload.mode,
            profile=payload.profile,
            resource_type=payload.resourceType,
            resource_ids=payload.resourceIds,
            requested_by="web_ui"
        )
        
        # Add background task
        background_tasks.add_task(run_job_background, job_id)
        
        return {
            "jobId": job_id,
            "status": "queued",
            "resourceCount": len(payload.resourceIds)
        }
    except Exception as error:
        raise operation_failed("Could not create the masking job.", error) from None

@app.post("/pacs-perde/bulk/studies/mask", status_code=status.HTTP_202_ACCEPTED, tags=["Jobs"])
def create_bulk_studies_job(payload: BulkStudiesMask, background_tasks: BackgroundTasks):
    """
    Endpoint designed to receive bulk studies masking requests from Orthanc Explorer 2 custom buttons.
    """
    job_id = f"{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    logger.info(f"Creating bulk studies job {job_id} with {len(payload.orthancIds)} study IDs")
    
    try:
        db.create_job_record(
            job_id=job_id,
            mode=payload.mode,
            profile=payload.profile,
            resource_type="bulk-studies",
            resource_ids=payload.orthancIds,
            requested_by="oe2_bulk_button"
        )
        
        background_tasks.add_task(run_job_background, job_id)
        
        return {
            "jobId": job_id,
            "status": "queued",
            "resourceCount": len(payload.orthancIds)
        }
    except Exception as error:
        raise operation_failed("Could not create the bulk masking job.", error) from None
@app.get("/pacs-perde/jobs", response_model=List[JobResponse], tags=["Jobs"])
def get_jobs():
    """
    Returns the list of all masking jobs in the database.
    """
    jobs = db.get_all_jobs()
    res = []
    for job in jobs:
        res.append(JobResponse(
            jobId=job["id"],
            status=job["status"],
            mode=job["mode"],
            profile=job["profile"],
            createdAt=job["created_at"],
            startedAt=job["started_at"],
            finishedAt=job["finished_at"],
            requestedBy=job["requested_by"],
            resourceType=job["resource_type"],
            resourceIds=job["resource_ids"],
            totalInstances=job["total_instances"],
            processedInstances=job["processed_instances"],
            maskedRegions=job["masked_regions"],
            failedInstances=job["failed_instances"],
            reviewRequired=job["review_required"],
            errorMessage=job["error_message"]
        ))
    return res

@app.delete("/pacs-perde/jobs", tags=["Jobs"])
def clear_jobs():
    """
    Clears the local PACS Perde queue/history tables and deletes all pre-generated export files.
    Orthanc resources themselves are intentionally left untouched.
    """
    try:
        deleted = db.clear_job_history()
        
        # Purge pre-generated export files from exports/ directory
        if EXPORTS_DIR.exists():
            for item in EXPORTS_DIR.iterdir():
                if item.is_file():
                    try:
                        item.unlink()
                        logger.info(f"Deleted export file during queue clear: {item}")
                    except Exception as error:
                        logger.error("Could not delete an export during queue clear (%s)", failure_category(error))
                        
        return {
            "message": "Local masking job queue/history cleared.",
            "deleted": deleted
        }
    except Exception as error:
        raise operation_failed("Could not clear masking history and exports.", error) from None

@app.get("/pacs-perde/jobs/{jobId}/audit", response_model=List[AuditEventResponse], tags=["Jobs"])
def get_job_audit(jobId: str):
    """
    Returns the audit logs for a given job.
    """
    job = db.get_job_record(jobId)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {jobId} not found")
        
    events = db.get_audit_events(jobId)
    res = []
    for e in events:
        res.append(AuditEventResponse(
            id=e["id"],
            jobId=e["job_id"],
            eventType=e["event_type"],
            actor=e["actor"],
            resourceId=e["resource_id"],
            payloadJson=e["payload_json"],
            createdAt=e["created_at"]
        ))
    return res

@app.get("/pacs-perde/jobs/{jobId}", response_model=JobResponse, tags=["Jobs"])
def get_job(jobId: str):
    """
    Returns the summary counters and status of a masking job.
    """
    job = db.get_job_record(jobId)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {jobId} not found")
        
    return JobResponse(
        jobId=job["id"],
        status=job["status"],
        mode=job["mode"],
        profile=job["profile"],
        createdAt=job["created_at"],
        startedAt=job["started_at"],
        finishedAt=job["finished_at"],
        requestedBy=job["requested_by"],
        resourceType=job["resource_type"],
        resourceIds=job["resource_ids"],
        totalInstances=job["total_instances"],
        processedInstances=job["processed_instances"],
        maskedRegions=job["masked_regions"],
        failedInstances=job["failed_instances"],
        reviewRequired=job["review_required"],
        errorMessage=job["error_message"]
    )

@app.get("/pacs-perde/jobs/{jobId}/review", response_model=List[DetectionResponse], tags=["Review"])
def get_job_review(jobId: str):
    """
    Returns all detections that require operator review/approval for a given job.
    """
    job = db.get_job_record(jobId)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {jobId} not found")
        
    detections = db.get_job_detections(jobId)
    
    # Return all detections. In frontend, those with approved=0 are interactive.
    res = []
    for d in detections:
        res.append(DetectionResponse(
            id=d["id"],
            jobId=d["job_id"],
            instanceId=d["instance_id"],
            frameIndex=d["frame_index"],
            imageWidth=d["image_width"],
            imageHeight=d["image_height"],
            originX=d["origin_x"],
            originY=d["origin_y"],
            endX=d["end_x"],
            endY=d["end_y"],
            confidence=d["confidence"],
            reason=d["reason"],
            approved=d["approved"],
            applied=d["applied"]
        ))
    return res

@app.post("/pacs-perde/jobs/{jobId}/approve", tags=["Review"])
def approve_job_regions(jobId: str, payload: ApproveRequest, background_tasks: BackgroundTasks):
    """
    Saves manual operator approvals and triggers the masking modification applying process.
    """
    job = db.get_job_record(jobId)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {jobId} not found")
        
    if job["status"] != "review_required":
        raise HTTPException(status_code=409, detail=f"Job {jobId} status is {job['status']}, cannot approve.")
        
    db.update_job_detection_approvals(
        jobId, [(item.detectionId, item.approved) for item in payload.approvals]
    )
        
    db.log_audit_event(jobId, "approved", "operator", None, {"approvals_count": len(payload.approvals)})
    
    # Change status back to running without finalizing the job; application runs in background.
    db.set_job_status(jobId, status="running")
    background_tasks.add_task(apply_approved_detections, jobId)
    
    return {"message": "Approvals saved. Application process triggered in background."}

@app.post("/pacs-perde/jobs/{jobId}/reject", tags=["Review"])
def reject_job(jobId: str):
    """
    Aborts a job and marks it as rejected.
    """
    job = db.get_job_record(jobId)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {jobId} not found")
        
    db.complete_job_record(jobId, status="failed", error_message="Job rejected by operator.")
    db.log_audit_event(jobId, "rejected", "operator")
    
    return {"message": f"Job {jobId} rejected successfully."}

@app.post("/pacs-perde/jobs/{jobId}/detections/manual", response_model=DetectionResponse, tags=["Review"])
def add_manual_detection(jobId: str, payload: ManualDetectionRequest):
    """
    Registers a manual operator-drawn masking region.
    """
    job = db.get_job_record(jobId)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {jobId} not found")
        
    det_id = db.insert_detection(
        job_id=jobId,
        instance_id=payload.instanceId,
        frame_index=payload.frameIndex,
        image_width=payload.imageWidth,
        image_height=payload.imageHeight,
        origin_x=payload.originX,
        origin_y=payload.originY,
        end_x=payload.endX,
        end_y=payload.endY,
        detected_text=None,
        confidence=1.0,
        reason="manual",
        approved=1,  # Approved by default since operator drew it
        applied=0
    )
    
    db.log_audit_event(jobId, "manual_mask_added", "operator", payload.instanceId, {
        "detection_id": det_id,
        "coords": [payload.originX, payload.originY, payload.endX, payload.endY]
    })
    
    # Fetch and return the newly inserted detection
    d = db.get_detection(det_id)
    if not d:
        raise HTTPException(status_code=500, detail="Failed to retrieve newly created manual detection")
        
    return DetectionResponse(
        id=d["id"],
        jobId=d["job_id"],
        instanceId=d["instance_id"],
        frameIndex=d["frame_index"],
        imageWidth=d["image_width"],
        imageHeight=d["image_height"],
        originX=d["origin_x"],
        originY=d["origin_y"],
        endX=d["end_x"],
        endY=d["end_y"],
        confidence=d["confidence"],
        reason=d["reason"],
        approved=d["approved"],
        applied=d["applied"]
    )

@app.delete("/pacs-perde/jobs/{jobId}/detections/{detectionId}", tags=["Review"])
def delete_manual_detection(jobId: str, detectionId: str):
    """
    Deletes a manual operator-drawn masking region.
    """
    job = db.get_job_record(jobId)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {jobId} not found")
        
    det = db.get_detection(detectionId)
    if not det:
        raise HTTPException(status_code=404, detail=f"Detection {detectionId} not found")
        
    if det["reason"] != "manual":
        raise HTTPException(status_code=400, detail="Only manual operator-drawn masking regions can be deleted.")
        
    success = db.delete_detection_record(detectionId, jobId)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to delete detection from database")
        
    db.log_audit_event(jobId, "manual_mask_deleted", "operator", det["instance_id"], {
        "detection_id": detectionId
    })
    
    return {"message": f"Manual detection {detectionId} deleted successfully."}


@app.get("/pacs-perde/instances/{instanceId}/preview", tags=["System"])
def proxy_instance_preview(instanceId: str):
    """
    Proxies Orthanc instance preview image as PNG. Useful for rendering bounding box overlays in operator UI.
    """
    try:
        client = OrthancClient()
        img_bytes = client.get_instance_preview(instanceId)
        return Response(content=img_bytes, media_type="image/png")
    except Exception as error:
        raise operation_failed("Could not fetch the instance preview.", error) from None

@app.get("/pacs-perde/instances/{instanceId}/preview/masked", tags=["System"])
def proxy_instance_preview_masked(instanceId: str, jobId: str):
    """
    Returns the preview image of an instance with the detected regions blacked out.
    Used for visual comparison in the operator review UI.
    """
    try:
        client = OrthancClient()
        img_bytes = client.get_instance_preview(instanceId)
        
        # Decode image
        img = preprocess.bytes_to_numpy_image(img_bytes)
        preview_h, preview_w = img.shape[:2]
        
        # Get detections for this instance and jobId
        conn = db.get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT origin_x, origin_y, end_x, end_y, image_width, image_height, approved "
            "FROM mask_detections WHERE instance_id = ? AND job_id = ?",
            (instanceId, jobId)
        )
        detections = cursor.fetchall()
        conn.close()
        
        for det in detections:
            origin_x = det["origin_x"]
            origin_y = det["origin_y"]
            end_x = det["end_x"]
            end_y = det["end_y"]
            dicom_w = det["image_width"]
            dicom_h = det["image_height"]
            
            if dicom_w <= 0 or dicom_h <= 0:
                continue
                
            x1 = int(origin_x * (preview_w / dicom_w))
            y1 = int(origin_y * (preview_h / dicom_h))
            x2 = int(end_x * (preview_w / dicom_w))
            y2 = int(end_y * (preview_h / dicom_h))
            
            # Draw black box
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 0), -1)
            
        # Encode back to PNG
        _, encoded_img = cv2.imencode(".png", img)
        return Response(content=encoded_img.tobytes(), media_type="image/png")
    except Exception as error:
        raise operation_failed("Could not generate the masked instance preview.", error) from None

@app.get("/pacs-perde/orthanc/studies", tags=["System"])
def get_orthanc_studies():
    """
    Fetches all studies from Orthanc and maps them for the dashboard.
    """
    try:
        client = OrthancClient()
        studies = client.get_studies_expand()
        res = []
        for s in studies:
            main_tags = s.get("MainDicomTags", {})
            pat_tags = s.get("PatientMainDicomTags", {})
            res.append({
                "studyId": s.get("ID"),
                "patientId": pat_tags.get("PatientID", ""),
                "patientName": pat_tags.get("PatientName", ""),
                "patientBirthDate": pat_tags.get("PatientBirthDate", ""),
                "patientSex": pat_tags.get("PatientSex", ""),
                "studyDate": main_tags.get("StudyDate", ""),
                "studyDescription": main_tags.get("StudyDescription", ""),
                "studyInstanceUid": main_tags.get("StudyInstanceUID", ""),
                "seriesCount": len(s.get("Series", []))
            })
        return res
    except Exception as error:
        raise operation_failed("Could not list Orthanc studies.", error) from None

@app.get("/pacs-perde/profiles", tags=["System"])
def get_profiles():
    """
    Returns the list of YAML masking profiles.
    """
    from backend.app.config import PROFILES_DIR
    import os
    if not os.path.exists(PROFILES_DIR):
        return []
    profiles = []
    for f in os.listdir(PROFILES_DIR):
        if f.endswith(".yaml") or f.endswith(".yml"):
            profiles.append(os.path.splitext(f)[0])
    return profiles

@app.get("/pacs-perde/jobs/{jobId}/export", tags=["Jobs"])
def export_job_outputs(jobId: str, format: str = "dicom"):
    """Download the job's validated derived instances as DICOM or JPEG."""
    instances = db.get_validated_output_instances(jobId)
    if not instances:
        raise HTTPException(status_code=404, detail="No validated derived outputs found for this job.")

    archive_format = "jpeg" if format.lower() == "jpeg" else "dicom"
    filename = f"masked_job_{jobId}_jpeg.zip" if archive_format == "jpeg" else f"masked_job_{jobId}.zip"
    file_path = validated_export_path(EXPORTS_DIR, jobId, archive_format, instances)
    if file_path.is_file():
        return FileResponse(path=str(file_path), media_type="application/zip", filename=filename)

    try:
        client = OrthancClient()
        archive = io.BytesIO()
        write_validated_archive(client, instances, archive_format, archive)
        archive.seek(0)
        return StreamingResponse(
            archive,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    except OutputIntegrityError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except Exception as error:
        logger.error("Could not create ZIP archive for job %s (%s)", jobId, type(error).__name__)
        raise HTTPException(status_code=500, detail="Could not create a ZIP of validated derived outputs.")


@app.get("/pacs-perde/orthanc/local-info", tags=["System"])
def get_orthanc_local_info():
    """
    Returns Orthanc's DICOM connection parameters along with local network hostnames and IPs.
    This helps the operator configure remote PACS nodes to permit incoming associations from this node.
    """
    try:
        client = OrthancClient()
        system_info = client.get_system_info()
        
        hostname = socket.gethostname()
        ips = []
        try:
            _, _, ip_list = socket.gethostbyname_ex(hostname)
            for ip in ip_list:
                if not ip.startswith("127."):
                    ips.append(ip)
            if not ips:
                ips = [socket.gethostbyname(hostname)]
        except Exception:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                ips = [s.getsockname()[0]]
                s.close()
            except Exception:
                ips = ["127.0.0.1"]
                
        return {
            "aet": system_info.get("DicomAet", "ORTHANC"),
            "port": system_info.get("DicomPort", 4242),
            "hostname": hostname,
            "ips": ips
        }
    except Exception as error:
        raise operation_failed("Could not read Orthanc connection settings.", error) from None

@app.get("/pacs-perde/modalities", tags=["System"])
def get_modalities():
    """
    Returns registered modalities in Orthanc.
    """
    try:
        client = OrthancClient()
        return client.get_modalities_expand()
    except Exception as error:
        raise operation_failed("Could not list configured destinations.", error) from None

@app.put("/pacs-perde/modalities/{name}", tags=["System"])
def register_modality(name: str, payload: ModalityRegister):
    """
    Registers a modality dynamically in Orthanc.
    """
    try:
        client = OrthancClient()
        client.register_modality(name, payload.aet, payload.host, payload.port)
        return {"message": f"Modality '{name}' registered successfully."}
    except Exception as error:
        raise operation_failed("Could not register the PACS destination.", error) from None

@app.delete("/pacs-perde/modalities/{name}", tags=["System"])
def delete_modality(name: str):
    """
    Deletes/deregisters a modality in Orthanc.
    """
    try:
        client = OrthancClient()
        client.delete_modality(name)
        return {"message": f"Modality '{name}' deleted successfully."}
    except Exception as error:
        raise operation_failed("Could not delete the PACS destination.", error) from None


@app.post("/pacs-perde/jobs/{jobId}/send-to-pacs", tags=["Jobs"])
def send_job_outputs_to_pacs(jobId: str, payload: SendToPacsRequest):
    """Send the exact validated DICOM bytes to the selected PACS modality."""
    instances = db.get_validated_output_instances(jobId)
    if not instances:
        raise HTTPException(status_code=400, detail="No validated derived outputs to send.")
    if not payload.modalityName and (not payload.aet or not payload.host or not payload.port):
        raise HTTPException(status_code=400, detail="Must provide either modalityName or aet, host, and port.")

    client = OrthancClient()
    modality_name = payload.modalityName
    temporary_modality = None
    confirmed = 0
    try:
        # Seal the entire selection before making any C-STORE request. Reading
        # from the staged files avoids having Orthanc resolve mutable IDs again.
        with TemporaryDirectory(prefix="pacs-perde-store-") as directory:
            staged = []
            for index, (instance_id, digest) in enumerate(instances.items()):
                path = Path(directory) / f"{index}.dcm"
                path.write_bytes(read_validated_instance(client, instance_id, digest))
                staged.append(path)

            if not modality_name:
                modality_name = f"temp_{uuid.uuid4().hex}"
                client.register_modality(modality_name, payload.aet, payload.host, payload.port)
                temporary_modality = modality_name

            for path in staged:
                try:
                    client.store_instance_to_modality(modality_name, path.read_bytes())
                except Exception as error:
                    logger.error("PACS transfer stopped for job %s (%s)", jobId, failure_category(error))
                    raise HTTPException(
                        status_code=502,
                        detail=f"Confirmed {confirmed} of {len(staged)} validated DICOM transfers before the error.",
                    ) from None
                confirmed += 1

        db.log_audit_event(jobId, "sent_to_pacs", "operator", None, {"outputs_sent": confirmed})
        return {
            "message": f"Sent {confirmed} validated DICOM instances to the selected PACS destination.",
            "orthanc_result": {"InstancesSent": confirmed},
        }
    except OutputIntegrityError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except HTTPException:
        raise
    except Exception as error:
        raise operation_failed("Could not send validated DICOM instances to PACS.", error) from None
    finally:
        if temporary_modality:
            try:
                client.delete_modality(temporary_modality)
            except Exception as error:
                logger.warning("Could not remove a temporary PACS destination (%s)", failure_category(error))


# Serve static files for the dashboard
import os
static_dir = os.path.join(os.path.dirname(__file__), "static")
if not os.path.exists(static_dir):
    os.makedirs(static_dir)

app.mount("/dashboard", StaticFiles(directory=static_dir, html=True), name="static")
