from backend.app.jobs import resolve_instances_for_resource, resolve_new_id


class FakeClient:
    def __init__(self, patient=None, study=None, series=None, instance=None):
        self.patient = patient
        self.study = study
        self.series = series
        self.instance = instance

    def _request(self, method, path):
        if path.startswith("/patients/") and self.patient is not None:
            return self.patient
        raise RuntimeError("not a patient")

    def get_study_instances(self, resource_id):
        if self.study is not None:
            return self.study
        raise RuntimeError("not a study")

    def get_series_instances(self, resource_id):
        if self.series is not None:
            return self.series
        raise RuntimeError("not a series")

    def get_instance(self, resource_id):
        if self.instance is not None:
            return self.instance
        raise RuntimeError("not an instance")


def test_resolve_instances_accepts_patient_output_id():
    client = FakeClient(patient=[{"ID": "study-1"}], study=[{"ID": "inst-1"}])

    instances = resolve_instances_for_resource(client, "patient-output-id")

    assert instances == [{"ID": "inst-1"}]


def test_resolve_instances_falls_back_to_study_output_id():
    client = FakeClient(study=[{"ID": "inst-2"}])

    instances = resolve_instances_for_resource(client, "study-output-id")

    assert instances == [{"ID": "inst-2"}]


def test_resolve_new_id_infers_type_from_path():
    class Client:
        def _request(self, method, path):
            assert path == "/patients/patient-1/studies"
            return [{"ID": "study-1"}]

    new_id = resolve_new_id(Client(), {"ID": "patient-1", "Path": "/patients/patient-1"}, "Study")

    assert new_id == "study-1"


def test_resolve_new_id_traces_anonymized_from():
    class MockClient:
        def __init__(self):
            self.requests = []
            
        def _request(self, method, path):
            self.requests.append((method, path))
            if path == "/patients/patient-1":
                return {"ID": "patient-1"}
            elif path == "/patients/patient-1/studies":
                return [{"ID": "anon-study-1"}, {"ID": "anon-study-2"}]
            raise RuntimeError(f"Unknown path: {path}")
            
        def get_study_instances(self, study_id):
            if study_id == "original-study-1":
                return [{"ID": "orig-inst-1"}]
            elif study_id == "anon-study-1":
                return [{"ID": "anon-inst-1"}]
            elif study_id == "anon-study-2":
                return [{"ID": "anon-inst-2"}]
            raise RuntimeError(f"Unknown study: {study_id}")
            
        def get_instance(self, inst_id):
            if inst_id == "anon-inst-1":
                return {"ID": "anon-inst-1", "AnonymizedFrom": "other-inst"}
            elif inst_id == "anon-inst-2":
                return {"ID": "anon-inst-2", "AnonymizedFrom": "orig-inst-1"}
            raise RuntimeError(f"Unknown instance: {inst_id}")
            
    client = MockClient()
    result = {"ID": "patient-1", "Type": "Study"}
    
    resolved = resolve_new_id(client, result, "Study", original_id="original-study-1")
    assert resolved == "anon-study-2"
