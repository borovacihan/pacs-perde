import uuid
import logging
import socket
from datetime import datetime
from contextlib import asynccontextmanager
import cv2
from fastapi import FastAPI, HTTPException, BackgroundTasks, status, Response
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from typing import List, Dict, Any

from backend.app.config import LOG_LEVEL, EXPORTS_DIR
from backend.app.storage import db
from backend.app.storage.models import JobCreate, BulkStudiesMask, JobResponse, ApproveRequest, DetectionResponse, AuditEventResponse, SendToPacsRequest, ModalityRegister, ManualDetectionRequest
from backend.app.orthanc_client import OrthancClient
from backend.app.jobs import run_job_background, apply_approved_detections
from backend.app.ocr import preprocess



# Configure logging
logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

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

# Enable CORS for local GUI integration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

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
    except Exception as e:
        health_status["database"] = f"unhealthy: {str(e)}"
        health_status["status"] = "degraded"
        
    # Check Orthanc
    try:
        client = OrthancClient()
        system_info = client.get_system_info()
        health_status["orthanc"] = f"healthy (Version: {system_info.get('Version')})"
    except Exception as e:
        health_status["orthanc"] = f"unhealthy: {str(e)}"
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
    except Exception as e:
        logger.error(f"Failed to create job: {e}")
        raise HTTPException(status_code=500, detail=str(e))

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
    except Exception as e:
        logger.error(f"Failed to create bulk job: {e}")
        raise HTTPException(status_code=500, detail=str(e))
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
                    except Exception as err:
                        logger.error(f"Failed to delete export file {item} during queue clear: {err}")
                        
        return {
            "message": "Local masking job queue/history cleared.",
            "deleted": deleted
        }
    except Exception as e:
        logger.error(f"Failed to clear job history and export files: {e}")
        raise HTTPException(status_code=500, detail=str(e))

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
            detectedText=d["detected_text"], # Should be redacted in production, but okay for local backend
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
        detectedText=d["detected_text"],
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
    except Exception as e:
        logger.error(f"Failed to fetch instance preview for {instanceId}: {e}")
        raise HTTPException(status_code=500, detail=f"Preview fetch error: {str(e)}")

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
    except Exception as e:
        logger.error(f"Failed to fetch masked instance preview for {instanceId}: {e}")
        raise HTTPException(status_code=500, detail=f"Masked preview fetch error: {str(e)}")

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
    except Exception as e:
        logger.error(f"Failed to fetch Orthanc studies: {e}")
        raise HTTPException(status_code=500, detail=str(e))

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
    """
    Downloads all successfully masked outputs of the job as a single ZIP archive.
    Serves pre-generated ZIP files instantly from disk if they exist,
    otherwise falls back to on-the-fly generation.
    Supports format='dicom' (default) or format='jpeg'.
    """
    suffix = "_jpeg.zip" if format.lower() == "jpeg" else "_dicom.zip"
    file_path = EXPORTS_DIR / f"{jobId}{suffix}"
    
    if file_path.exists():
        filename = f"masked_job_{jobId}_jpeg.zip" if format.lower() == "jpeg" else f"masked_job_{jobId}.zip"
        logger.info(f"Serving pre-generated export file instantly: {file_path}")
        return FileResponse(
            path=str(file_path),
            media_type="application/zip",
            filename=filename
        )
        
    logger.info(f"Pre-generated export file {file_path} not found. Falling back to on-the-fly zip generation.")
    
    outputs = db.get_job_outputs(jobId)
    success_outputs = [
        out["output_resource_id"] if out.get("output_resource_id") else out["source_resource_id"]
        for out in outputs
        if out["status"] in ("success", "validation_warning")
    ]
    if not success_outputs:
        raise HTTPException(status_code=404, detail="No successful outputs found for this job.")
        
    if format.lower() == "jpeg":
        import io
        import zipfile
        import numpy as np
        import re
        
        def clean_filename(name: str) -> str:
            if not name:
                return "UNKNOWN"
            cleaned = re.sub(r'[\\/*?:"<>|]', '_', str(name))
            return cleaned.strip()

        try:
            client = OrthancClient()
            all_instances = []
            
            for res_id in success_outputs:
                try:
                    instances = client.get_study_instances(res_id)
                    for inst in instances:
                        all_instances.append(inst["ID"])
                except Exception:
                    try:
                        instances = client.get_series_instances(res_id)
                        for inst in instances:
                            all_instances.append(inst["ID"])
                    except Exception:
                        all_instances.append(res_id)
            
            if not all_instances:
                raise HTTPException(status_code=404, detail="No DICOM instances resolved from job outputs.")
                
            zip_io = io.BytesIO()
            with zipfile.ZipFile(zip_io, "w", zipfile.ZIP_DEFLATED) as zip_file:
                for inst_id in all_instances:
                    try:
                        preview_bytes = client.get_instance_preview(inst_id)
                        tags = {}
                        try:
                            tags = client.get_instance_tags(inst_id)
                        except Exception:
                            pass
                            
                        pat_id = clean_filename(tags.get("PatientID", "UNKNOWN_PATIENT"))
                        pat_name = clean_filename(tags.get("PatientName", "UNKNOWN_NAME"))
                        study_date = clean_filename(tags.get("StudyDate", "00000000"))
                        study_desc = clean_filename(tags.get("StudyDescription", "UNKNOWN_STUDY"))
                        series_num = clean_filename(tags.get("SeriesNumber", "0"))
                        modality = clean_filename(tags.get("Modality", "UNKNOWN_MODALITY"))
                        inst_num = clean_filename(tags.get("InstanceNumber", f"inst_{inst_id[:8]}"))
                        
                        img = cv2.imdecode(np.frombuffer(preview_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
                        if img is not None:
                            _, jpeg_bytes = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
                            jpeg_data = jpeg_bytes.tobytes()
                        else:
                            jpeg_data = preview_bytes
                            
                        folder_path = f"{pat_id}_{pat_name}/{study_date}_{study_desc}/{series_num}_{modality}"
                        file_path = f"{folder_path}/{inst_num}.jpg"
                        
                        zip_file.writestr(file_path, jpeg_data)
                    except Exception as e:
                        logger.error(f"Failed to convert instance {inst_id} to JPEG: {e}")
                        
            zip_io.seek(0)
            return StreamingResponse(
                zip_io,
                media_type="application/zip",
                headers={"Content-Disposition": f"attachment; filename=masked_job_{jobId}_jpeg.zip"}
            )
        except Exception as e:
            logger.error(f"Failed to generate JPEG ZIP export: {e}")
            raise HTTPException(status_code=500, detail=str(e))
            
    try:
        client = OrthancClient()
        zip_bytes = client.create_archive(success_outputs)
        import io
        return StreamingResponse(
            io.BytesIO(zip_bytes),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename=masked_job_{jobId}.zip"}
        )
    except Exception as e:
        logger.error(f"Failed to create ZIP archive: {e}")
        raise HTTPException(status_code=500, detail=str(e))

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
    except Exception as e:
        logger.error(f"Failed to fetch Orthanc system info: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/pacs-perde/modalities", tags=["System"])
def get_modalities():
    """
    Returns registered modalities in Orthanc.
    """
    try:
        client = OrthancClient()
        return client.get_modalities_expand()
    except Exception as e:
        logger.error(f"Failed to fetch modalities: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/pacs-perde/modalities/{name}", tags=["System"])
def register_modality(name: str, payload: ModalityRegister):
    """
    Registers a modality dynamically in Orthanc.
    """
    try:
        client = OrthancClient()
        client.register_modality(name, payload.aet, payload.host, payload.port)
        return {"message": f"Modality '{name}' registered successfully."}
    except Exception as e:
        logger.error(f"Failed to register modality: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/pacs-perde/modalities/{name}", tags=["System"])
def delete_modality(name: str):
    """
    Deletes/deregisters a modality in Orthanc.
    """
    try:
        client = OrthancClient()
        client.delete_modality(name)
        return {"message": f"Modality '{name}' deleted successfully."}
    except Exception as e:
        logger.error(f"Failed to delete modality: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/pacs-perde/jobs/{jobId}/send-to-pacs", tags=["Jobs"])
def send_job_outputs_to_pacs(jobId: str, payload: SendToPacsRequest):
    """
    Sends all successfully masked outputs of the job to a PACS modality (registered or on-the-fly).
    """
    outputs = db.get_job_outputs(jobId)
    success_outputs = [
        out["output_resource_id"] if out.get("output_resource_id") else out["source_resource_id"]
        for out in outputs
        if out["status"] in ("success", "validation_warning")
    ]
    if not success_outputs:
        raise HTTPException(status_code=400, detail="No successful output resources to send.")
        
    try:
        client = OrthancClient()
        modality_name = payload.modalityName
        
        if not modality_name:
            if not payload.aet or not payload.host or not payload.port:
                raise HTTPException(status_code=400, detail="Must provide either modalityName or aet, host, and port.")
            
            # Dynamic registration
            modality_name = f"temp_{payload.aet.lower()}"
            client.register_modality(modality_name, payload.aet, payload.host, payload.port)
            
        # Send to modality (C-STORE)
        result = client.store_to_modality(modality_name, success_outputs)
        
        db.log_audit_event(jobId, "sent_to_pacs", "operator", None, {
            "modality": modality_name,
            "outputs_sent": len(success_outputs),
            "orthanc_job_id": result.get("ParentJob") if isinstance(result, dict) else str(result)
        })
        
        return {
            "message": f"Successfully triggered C-STORE transmission of {len(success_outputs)} resources to modality '{modality_name}'.",
            "orthanc_result": result
        }
    except Exception as e:
        logger.error(f"Failed to send outputs to PACS: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# Serve static files for the dashboard
import os
static_dir = os.path.join(os.path.dirname(__file__), "static")
if not os.path.exists(static_dir):
    os.makedirs(static_dir)

app.mount("/dashboard", StaticFiles(directory=static_dir, html=True), name="static")
