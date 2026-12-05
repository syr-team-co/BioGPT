from __future__ import annotations

from flask import Flask

from backend.routes import specialist_routes
from backend.services.specialist.domain import (
    ProjectSpecialistInstance,
    SpecialistProfile,
)
from backend.services.specialist.package_domain import (
    PackageEnvironmentVersion,
    PackageManifest,
    PackageRequirement,
)


class _FakeSpecialistSystem:
    def __init__(self):
        self.profile = SpecialistProfile(
            profile_id="sp_legacy_229",
            name="Robin",
            specialist_type="Bioinformatics",
            persona_prompt="You are Robin.",
            legacy_worker_id=229,
        )
        self.instance = ProjectSpecialistInstance(
            instance_id="spi_0123456789abcdef",
            profile_id=self.profile.profile_id,
            project_path="/project",
            workspace_path="/project/.biolab/specialists/instances/spi_0123456789abcdef/workspace",
            container_name="specialist_spi_0123456789abcdef",
            specialist_name="Robin",
            specialist_type="Bioinformatics",
            persona_prompt="You are Robin.",
            legacy_worker_id=229,
        )
        self.manifest = PackageManifest(
            instance_id=self.instance.instance_id,
            profile_id=self.profile.profile_id,
            revision=1,
            requirements=(PackageRequirement(package_name="scanpy"),),
        )
        self.environment = PackageEnvironmentVersion(
            environment_version_id="env_0123456789abcdef0123",
            instance_id=self.instance.instance_id,
            profile_id=self.profile.profile_id,
            manifest_revision=1,
            parent_environment_version_id=None,
            image_ref="biolab_specialist:v1",
            manifest_digest="a" * 64,
            lock_digest="b" * 64,
            created_at="2026-08-11T00:00:00+00:00",
            created_by="test",
        )

    def list_profiles(self, **_kwargs):
        return [self.profile]

    def get_profile(self, profile_id):
        if profile_id != self.profile.profile_id:
            raise KeyError("missing")
        return self.profile

    def create_instance(self, **_kwargs):
        return self.instance

    def list_instances(self, **_kwargs):
        return [self.instance]

    def get_instance(self, **_kwargs):
        return self.instance

    def get_instance_context(self, **_kwargs):
        return {
            "instance_id": self.instance.instance_id,
            "profile_id": self.profile.profile_id,
            "inheritance_mode": "snapshot",
            "packages": [],
        }

    def start_instance(self, **_kwargs):
        return self.instance

    def stop_instance(self, **_kwargs):
        return self.instance

    def get_package_state(self, **_kwargs):
        return {
            "instance": self.instance.to_dict(),
            "manifest": self.manifest.to_dict(),
            "observed_packages": [],
            "current_environment": self.environment.to_dict(),
            "environments": [{**self.environment.to_dict(), "lock": []}],
            "binding_history": [],
        }

    def update_package_manifest(self, **_kwargs):
        return self.manifest

    def create_package_environment(self, **_kwargs):
        return self.environment, self.instance

    def activate_package_environment(self, **_kwargs):
        return self.instance


def _client(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(specialist_routes.specialist_bp)
    fake = _FakeSpecialistSystem()
    monkeypatch.setattr(specialist_routes, "_get_specialist_system", lambda: fake)
    return app.test_client()


def test_specialist_profile_and_instance_routes(monkeypatch):
    client = _client(monkeypatch)

    profiles = client.get("/api/specialist/profiles")
    created = client.post(
        "/api/specialist/instances",
        json={"project_path": "/project", "profile_id": "sp_legacy_229"},
    )
    instances = client.get("/api/specialist/instances?project_path=/project")
    context = client.get(
        "/api/specialist/instances/spi_0123456789abcdef/context?project_path=/project"
    )

    assert profiles.status_code == 200
    assert profiles.get_json()["data"][0]["profile_id"] == "sp_legacy_229"
    assert created.status_code == 201
    assert created.get_json()["data"]["instance_id"] == "spi_0123456789abcdef"
    assert instances.status_code == 200
    assert instances.get_json()["data"][0]["container_name"].startswith("specialist_")
    assert context.status_code == 200
    assert context.get_json()["data"]["inheritance_mode"] == "snapshot"


def test_specialist_route_returns_404_for_unknown_profile(monkeypatch):
    client = _client(monkeypatch)
    response = client.get("/api/specialist/profiles/sp_legacy_999")

    assert response.status_code == 404
    assert response.get_json()["code"] == 404


def test_specialist_package_lifecycle_routes(monkeypatch):
    client = _client(monkeypatch)
    base = "/api/specialist/instances/spi_0123456789abcdef"

    state = client.get(f"{base}/packages?project_path=/project")
    manifest = client.put(
        f"{base}/packages/manifest",
        json={
            "project_path": "/project",
            "expected_revision": 0,
            "requirements": [{"package_name": "scanpy"}],
        },
    )
    created = client.post(
        f"{base}/environments",
        json={"project_path": "/project", "expected_binding_version": 0},
    )
    activated = client.post(
        f"{base}/environments/env_0123456789abcdef0123/activate",
        json={"project_path": "/project", "action": "rollback"},
    )

    assert state.status_code == 200
    assert state.get_json()["data"]["manifest"]["revision"] == 1
    assert manifest.status_code == 200
    assert created.status_code == 201
    assert created.get_json()["data"]["environment"]["image_ref"] == "biolab_specialist:v1"
    assert activated.status_code == 200
