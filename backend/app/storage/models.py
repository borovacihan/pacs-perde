from pydantic import BaseModel, Field
from typing import List, Optional

class JobCreate(BaseModel):
    resourceType: str = Field(..., description="study, series, or instance")
    resourceIds: List[str] = Field(..., description="List of Orthanc resource UUIDs")
    mode: str = Field("auto", description="auto or review")
    profile: str = Field("research-deid-v1", description="masking profile name")
    dryRun: bool = Field(False, description="dry run flag to skip final modification")

class BulkStudiesMask(BaseModel):
    resourceType: str = Field("bulk-studies", description="Should be bulk-studies")
    orthancIds: List[str] = Field(..., description="List of Orthanc study UUIDs")
    mode: str = Field("auto", description="auto or review")
    profile: str = Field("research-deid-v1", description="masking profile name")

class JobResponse(BaseModel):
    jobId: str
    status: str
    mode: str
    profile: str
    createdAt: str
    startedAt: Optional[str] = None
    finishedAt: Optional[str] = None
    requestedBy: Optional[str] = None
    resourceType: str
    resourceIds: List[str]
    totalInstances: int
    processedInstances: int
    maskedRegions: int
    failedInstances: int
    reviewRequired: int
    errorMessage: Optional[str] = None

class DetectionResponse(BaseModel):
    id: str
    jobId: str
    instanceId: str
    frameIndex: int
    imageWidth: int
    imageHeight: int
    originX: int
    originY: int
    endX: int
    endY: int
    detectedText: Optional[str] = None
    confidence: Optional[float] = None
    reason: str
    approved: int
    applied: int

class OutputResponse(BaseModel):
    id: str
    jobId: str
    sourceResourceId: str
    outputResourceId: Optional[str] = None
    outputPath: Optional[str] = None
    status: str
    errorMessage: Optional[str] = None

class AuditEventResponse(BaseModel):
    id: str
    jobId: str
    eventType: str
    actor: Optional[str] = None
    resourceId: Optional[str] = None
    payloadJson: Optional[str] = None
    createdAt: str

class RegionApproval(BaseModel):
    detectionId: str
    approved: bool

class ApproveRequest(BaseModel):
    approvals: List[RegionApproval]

class SendToPacsRequest(BaseModel):
    modalityName: Optional[str] = None
    aet: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None

class ModalityRegister(BaseModel):
    aet: str = Field(..., description="Application Entity Title")
    host: str = Field(..., description="IP Address or Hostname of the PACS target")
    port: int = Field(..., description="Port of the PACS target")

class ManualDetectionRequest(BaseModel):
    instanceId: str
    frameIndex: int = 0
    originX: int
    originY: int
    endX: int
    endY: int
    imageWidth: int
    imageHeight: int



