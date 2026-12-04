import json
import urllib.request
import urllib.error
import base64
from typing import Dict, Any, List, Optional
from backend.app.config import ORTHANC_URL, ORTHANC_USER, ORTHANC_PASSWORD

class OrthancClient:
    def __init__(self):
        self.base_url = ORTHANC_URL.rstrip('/')
        self.headers = {}
        if ORTHANC_USER and ORTHANC_PASSWORD:
            auth_str = f"{ORTHANC_USER}:{ORTHANC_PASSWORD}"
            auth_b64 = base64.b64encode(auth_str.encode('utf-8')).decode('utf-8')
            self.headers["Authorization"] = f"Basic {auth_b64}"

    def _request(self, method: str, path: str, data: Optional[Any] = None, is_binary_response: bool = False) -> Any:
        url = f"{self.base_url}{path}"
        req_headers = dict(self.headers)
        
        req_data = None
        if data is not None:
            if isinstance(data, (dict, list)):
                req_data = json.dumps(data).encode('utf-8')
                req_headers["Content-Type"] = "application/json"
            else:
                req_data = data
                req_headers["Content-Type"] = "application/octet-stream"

        req = urllib.request.Request(url, data=req_data, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30.0) as response:
                content_type = response.headers.get('Content-Type', '')
                body = response.read()
                if is_binary_response:
                    return body
                if 'json' in content_type.lower():
                    return json.loads(body.decode('utf-8'))
                try:
                    return json.loads(body.decode('utf-8'))
                except Exception:
                    return body.decode('utf-8')
        except urllib.error.HTTPError as e:
            err_body = e.read().decode('utf-8') if e.fp else str(e)
            raise RuntimeError(f"Orthanc API error {e.code} on {method} {path}: {err_body}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"Orthanc connection error on {method} {path}: {e.reason}")

    def get_system_info(self) -> Dict[str, Any]:
        return self._request("GET", "/system")

    def get_plugins(self) -> List[str]:
        return self._request("GET", "/plugins")

    def get_study(self, study_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/studies/{study_id}")

    def get_series(self, series_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/series/{series_id}")

    def get_instance(self, instance_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/instances/{instance_id}")

    def get_instance_tags(self, instance_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/instances/{instance_id}/simplified-tags")

    def get_instance_raw_tags(self, instance_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/instances/{instance_id}/tags")

    def get_instance_preview(self, instance_id: str, frame: int = 0) -> bytes:
        # Check if frame endpoint is needed
        path = f"/instances/{instance_id}/frames/{frame}/preview"
        try:
            return self._request("GET", path, is_binary_response=True)
        except Exception:
            # Fallback to single frame preview
            return self._request("GET", f"/instances/{instance_id}/preview", is_binary_response=True)

    def get_study_instances(self, study_id: str) -> List[Dict[str, Any]]:
        return self._request("GET", f"/studies/{study_id}/instances")

    def get_series_instances(self, series_id: str) -> List[Dict[str, Any]]:
        return self._request("GET", f"/series/{series_id}/instances")

    def modify_study(self, study_id: str, payload: dict, anonymize: bool = False) -> Dict[str, Any]:
        route = "anonymize" if anonymize else "modify"
        path = f"/plugins/pixels-masker/studies/{study_id}/{route}"
        return self._request("POST", path, data=payload)

    def modify_series(self, series_id: str, payload: dict, anonymize: bool = False) -> Dict[str, Any]:
        route = "anonymize" if anonymize else "modify"
        path = f"/plugins/pixels-masker/series/{series_id}/{route}"
        return self._request("POST", path, data=payload)

    def modify_instance(self, instance_id: str, payload: dict, anonymize: bool = False) -> bytes:
        route = "anonymize" if anonymize else "modify"
        path = f"/plugins/pixels-masker/instances/{instance_id}/{route}"
        return self._request("POST", path, data=payload, is_binary_response=True)

    def upload_dicom(self, dicom_bytes: bytes) -> Dict[str, Any]:
        return self._request("POST", "/instances", data=dicom_bytes)

    def get_studies_expand(self) -> List[Dict[str, Any]]:
        return self._request("GET", "/studies?expand")

    def create_archive(self, resource_ids: List[str]) -> bytes:
        return self._request("POST", "/tools/create-archive", data={"Resources": resource_ids}, is_binary_response=True)

    def get_modalities_expand(self) -> Dict[str, Any]:
        return self._request("GET", "/modalities?expand")

    def register_modality(self, name: str, aet: str, host: str, port: int) -> Any:
        payload = {
            "AET": aet,
            "Host": host,
            "Port": port,
            "Manufacturer": "Generic"
        }
        return self._request("PUT", f"/modalities/{name}", data=payload)

    def store_to_modality(self, modality_name: str, resource_ids: List[str]) -> Any:
        payload = {
            "Resources": resource_ids,
            "Asynchronous": True
        }
        return self._request("POST", f"/modalities/{modality_name}/store", data=payload)

    def delete_modality(self, name: str) -> Any:
        return self._request("DELETE", f"/modalities/{name}")


