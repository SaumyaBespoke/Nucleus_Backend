"""Payslip document storage: local compatibility and mocked Google Drive."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import Column, MetaData, String, Table

from services.payroll import payslip_documents
from services.payroll.payslip_documents import (
    attach_generated_payslip_pdf,
    delete_stored_payslip_document,
    load_payslip_document,
    parse_payslip_locator,
    payslip_has_document,
    serve_payslip_pdf,
    verify_payslip_document_available,
)
from services.payroll.storage import (
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_LOCAL,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    get_payslip_document_store,
)
from services.payroll.storage.google_drive import (
    GoogleDrivePayslipDocumentStore,
    GoogleDrivePayslipGateway,
)
from services.payroll.storage.local import LocalPayslipDocumentStore
from services.payroll.storage.types import StoredPayslipDocument
from services.payroll.missing_documents import list_payslips_missing_documents


PDF_BYTES = b"%PDF-1.4 test-payslip-content"


class _RecordingDriveFilesApi:
    """Minimal Drive files() stub for gateway cleanup unit tests."""

    def __init__(self, *, fail_update: bool = False):
        self.fail_update = fail_update
        self.update_calls: list[dict] = []
        self.delete_calls: list[dict] = []

    def update(self, **kwargs):
        self.update_calls.append(kwargs)

        class _Request:
            def __init__(self, parent: "_RecordingDriveFilesApi"):
                self._parent = parent

            def execute(self):
                if self._parent.fail_update:
                    raise RuntimeError("trash failed")
                return {"id": kwargs.get("fileId")}

        return _Request(self)

    def delete(self, **kwargs):
        self.delete_calls.append(kwargs)

        class _Request:
            def execute(self):
                raise AssertionError("permanent delete must not be used for Shared Drive cleanup")

        return _Request()


class _RecordingDriveClient:
    def __init__(self, files_api: _RecordingDriveFilesApi):
        self._files_api = files_api

    def files(self):
        return self._files_api


class FakeDriveGateway:
    def __init__(self):
        self.files: dict[str, dict] = {}
        self.folders: dict[tuple[str, str], str] = {}
        self.root_folder_id = "root-folder"
        self.fail_upload = False
        self.fail_download = False
        self.fail_exists = False
        self.deleted: list[str] = []
        self.upload_calls = 0
        self.update_calls = 0

    def find_child_folder(self, parent_id: str, name: str):
        return self.folders.get((parent_id, name))

    def create_folder(self, parent_id: str, name: str) -> str:
        folder_id = f"folder-{len(self.folders) + 1}"
        self.folders[(parent_id, name)] = folder_id
        return folder_id

    def find_child_file(self, parent_id: str, name: str):
        for file_id, meta in self.files.items():
            if (
                meta["parent_id"] == parent_id
                and meta["filename"] == name
                and not meta["trashed"]
            ):
                return file_id
        return None

    def upload_or_replace_pdf(self, *, parent_id: str, filename: str, content: bytes) -> str:
        existing = self.find_child_file(parent_id, filename)
        if existing:
            return self.update_pdf(existing, content)
        return self.upload_pdf(parent_id=parent_id, filename=filename, content=content)

    def update_pdf(self, file_id: str, content: bytes) -> str:
        if self.fail_upload:
            raise RuntimeError("upload failed")
        self.update_calls += 1
        self.files[file_id]["content"] = content
        self.files[file_id]["trashed"] = False
        return file_id

    def upload_pdf(self, *, parent_id: str, filename: str, content: bytes) -> str:
        if self.fail_upload:
            raise RuntimeError("upload failed")
        self.upload_calls += 1
        file_id = f"file-{len(self.files) + 1}"
        self.files[file_id] = {
            "parent_id": parent_id,
            "filename": filename,
            "content": content,
            "trashed": False,
        }
        return file_id

    def file_exists(self, file_id: str) -> bool:
        if self.fail_exists:
            raise RuntimeError("exists failed")
        item = self.files.get(file_id)
        return bool(item) and not item["trashed"]

    def download_pdf(self, file_id: str) -> bytes:
        if self.fail_download:
            raise RuntimeError("download failed")
        if not self.file_exists(file_id):
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        return self.files[file_id]["content"]

    def delete_file(self, file_id: str) -> None:
        self.deleted.append(file_id)
        if file_id in self.files:
            self.files[file_id]["trashed"] = True


@pytest.fixture
def local_root(tmp_path, monkeypatch):
    root = tmp_path / "payslips" / "output"
    root.mkdir(parents=True)
    monkeypatch.setenv("PAYSLIP_STORAGE_PROVIDER", "local")
    monkeypatch.setenv("PAYSLIP_STORAGE_ROOT", str(root))
    monkeypatch.setattr("services.payroll.pdf_generation.PAYSLIP_STORAGE_ROOT", root.resolve())
    monkeypatch.setattr(
        "services.payroll.pdf_generation.PROJECT_ROOT",
        tmp_path.resolve(),
    )
    monkeypatch.setattr(
        "services.payroll.storage.config.PROJECT_ROOT",
        tmp_path.resolve(),
    )
    return root


def _write_local_pdf(root: Path, pay_period: str, payslip_code: str) -> tuple[Path, str]:
    folder = root / pay_period
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{payslip_code}.pdf"
    path.write_bytes(PDF_BYTES)
    relative = f"payslips/output/{pay_period}/{payslip_code}.pdf"
    return path, relative


def _orm_mapped_payslip(**kwargs):
    """SimpleNamespace backed by a fake SQLAlchemy table so dedicated columns activate."""
    metadata = MetaData()
    table = Table(
        "nc_payslip",
        metadata,
        Column("payslip_code", String(36)),
        Column("payslip_file_path", String(255)),
        Column("payslip_storage_provider", String(20)),
        Column("payslip_drive_file_id", String(128)),
    )

    class MappedPayslip:
        __table__ = table

    defaults = {
        "payslip_code": str(uuid.uuid4()),
        "payslip_name": "October",
        "payslip_file_path": None,
        "payslip_storage_provider": None,
        "payslip_drive_file_id": None,
    }
    defaults.update(kwargs)
    obj = MappedPayslip()
    for key, value in defaults.items():
        setattr(obj, key, value)
    return obj


def test_configured_provider_defaults_to_local(monkeypatch):
    monkeypatch.delenv("PAYSLIP_STORAGE_PROVIDER", raising=False)
    store = get_payslip_document_store()
    assert store.provider == PROVIDER_LOCAL


def test_invalid_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("PAYSLIP_STORAGE_PROVIDER", "s3")
    with pytest.raises(PayslipDocumentStorageConfigError):
        get_payslip_document_store()


def test_local_storage_backward_compatibility(local_root, monkeypatch):
    payslip_code = str(uuid.uuid4())
    path, relative = _write_local_pdf(local_root, "2026-10", payslip_code)
    monkeypatch.setattr(
        "services.payroll.payslip_documents.generate_payslip_pdf",
        lambda snapshot, pay_period, code: relative,
    )
    payslip = _orm_mapped_payslip(payslip_code=payslip_code)
    stored = attach_generated_payslip_pdf(
        payslip,
        snapshot={"employee": {}},
        pay_period="2026-10",
        employee_code="1",
        store=LocalPayslipDocumentStore(root=local_root),
    )
    assert stored.provider == PROVIDER_LOCAL
    assert payslip.payslip_file_path == relative
    assert payslip.payslip_storage_provider == PROVIDER_LOCAL
    assert payslip.payslip_drive_file_id is None
    assert payslip_has_document(payslip) is True
    verify_payslip_document_available(
        payslip, store=LocalPayslipDocumentStore(root=local_root)
    )
    response = serve_payslip_pdf(payslip, store=LocalPayslipDocumentStore(root=local_root))
    assert response.media_type == "application/pdf"


def test_google_drive_upload_and_retrieval(local_root, monkeypatch):
    gateway = FakeDriveGateway()
    payslip_code = str(uuid.uuid4())
    path, relative = _write_local_pdf(local_root, "2026-10", payslip_code)
    monkeypatch.setenv("PAYSLIP_STORAGE_PROVIDER", "google_drive")
    monkeypatch.setenv("PAYSLIP_GOOGLE_DRIVE_FOLDER_ID", "root-folder")
    monkeypatch.setenv("PAYSLIP_GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE", str(local_root / "sa.json"))
    (local_root / "sa.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "services.payroll.payslip_documents.generate_payslip_pdf",
        lambda snapshot, pay_period, code: str(path),
    )
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = _orm_mapped_payslip(payslip_code=payslip_code)
    stored = attach_generated_payslip_pdf(
        payslip,
        snapshot={"employee": {}},
        pay_period="2026-10",
        employee_code="42",
        store=store,
    )
    assert stored.provider == PROVIDER_GOOGLE_DRIVE
    assert payslip.payslip_storage_provider == PROVIDER_GOOGLE_DRIVE
    assert payslip.payslip_drive_file_id == stored.drive_file_id
    assert payslip.payslip_file_path is None
    assert not path.exists()
    year_folder = gateway.folders[("root-folder", "2026")]
    employee_folder = gateway.folders[(year_folder, "42")]
    uploaded = gateway.files[stored.drive_file_id]
    assert uploaded["parent_id"] == employee_folder
    assert uploaded["filename"] == f"2026-10_{payslip_code}.pdf"
    document = load_payslip_document(payslip, store=store)
    assert document.content == PDF_BYTES
    response = serve_payslip_pdf(payslip, store=store)
    assert response.body == PDF_BYTES


def test_duplicate_upload_retries_same_drive_file(local_root, monkeypatch):
    gateway = FakeDriveGateway()
    payslip_code = str(uuid.uuid4())
    path, _ = _write_local_pdf(local_root, "2026-10", payslip_code)
    monkeypatch.setattr(
        "services.payroll.payslip_documents.generate_payslip_pdf",
        lambda snapshot, pay_period, code: str(path),
    )
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = _orm_mapped_payslip(payslip_code=payslip_code)
    first = attach_generated_payslip_pdf(
        payslip, snapshot={}, pay_period="2026-10", employee_code="1", store=store
    )
    path.write_bytes(PDF_BYTES)
    second = attach_generated_payslip_pdf(
        payslip, snapshot={}, pay_period="2026-10", employee_code="1", store=store
    )
    assert first.drive_file_id == second.drive_file_id
    assert gateway.upload_calls == 1
    assert gateway.update_calls == 1
    assert len([f for f in gateway.files.values() if not f["trashed"]]) == 1


def test_missing_file_and_drive_outage(local_root):
    gateway = FakeDriveGateway()
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = SimpleNamespace(
        payslip_name="Missing",
        payslip_file_path="gdrive:missing-file",
        payslip_storage_provider=None,
        payslip_drive_file_id=None,
    )
    with pytest.raises(HTTPException) as missing:
        load_payslip_document(payslip, store=store)
    assert missing.value.status_code == 409

    gateway.files["drive-1"] = {
        "parent_id": "p",
        "filename": "a.pdf",
        "content": PDF_BYTES,
        "trashed": False,
    }
    gateway.fail_download = True
    payslip.payslip_file_path = "gdrive:drive-1"
    with pytest.raises(HTTPException) as outage:
        load_payslip_document(payslip, store=store)
    assert outage.value.status_code == 503
    assert "credential" not in str(outage.value.detail).lower()


def test_upload_failure_cleans_local_temp(local_root, monkeypatch):
    gateway = FakeDriveGateway()
    gateway.fail_upload = True
    payslip_code = str(uuid.uuid4())
    path, relative = _write_local_pdf(local_root, "2026-10", payslip_code)
    monkeypatch.setattr(
        "services.payroll.payslip_documents.generate_payslip_pdf",
        lambda snapshot, pay_period, code: str(path),
    )
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = _orm_mapped_payslip(payslip_code=payslip_code)
    with pytest.raises(PayslipDocumentStorageError):
        attach_generated_payslip_pdf(
            payslip,
            snapshot={},
            pay_period="2026-10",
            employee_code="1",
            store=store,
        )
    assert not path.exists()
    assert payslip.payslip_drive_file_id is None


def test_upload_then_locator_assignment_failure_deletes_drive_file(local_root, monkeypatch):
    gateway = FakeDriveGateway()
    payslip_code = str(uuid.uuid4())
    path, _ = _write_local_pdf(local_root, "2026-10", payslip_code)
    monkeypatch.setattr(
        "services.payroll.payslip_documents.generate_payslip_pdf",
        lambda snapshot, pay_period, code: str(path),
    )

    def boom(payslip, file_id):
        raise RuntimeError("locator assignment failed")

    monkeypatch.setattr(payslip_documents, "_assign_drive_locator", boom)
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = _orm_mapped_payslip(payslip_code=payslip_code)
    with pytest.raises(RuntimeError, match="locator assignment failed"):
        attach_generated_payslip_pdf(
            payslip,
            snapshot={},
            pay_period="2026-10",
            employee_code="1",
            store=store,
        )
    assert gateway.deleted
    assert gateway.files[gateway.deleted[0]]["trashed"] is True
    assert not path.exists()


def test_upload_then_temp_cleanup_failure_deletes_drive_file(local_root, monkeypatch):
    gateway = FakeDriveGateway()
    payslip_code = str(uuid.uuid4())
    path, _ = _write_local_pdf(local_root, "2026-10", payslip_code)
    monkeypatch.setattr(
        "services.payroll.payslip_documents.generate_payslip_pdf",
        lambda snapshot, pay_period, code: str(path),
    )

    def boom(local_path):
        raise OSError("temp cleanup failed")

    monkeypatch.setattr(payslip_documents, "delete_generated_payslip", boom)
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = _orm_mapped_payslip(payslip_code=payslip_code)
    with pytest.raises(OSError, match="temp cleanup failed"):
        attach_generated_payslip_pdf(
            payslip,
            snapshot={},
            pay_period="2026-10",
            employee_code="1",
            store=store,
        )
    assert gateway.deleted


def test_commit_failure_after_upload_deletes_drive_file(local_root, monkeypatch):
    gateway = FakeDriveGateway()
    payslip_code = str(uuid.uuid4())
    path, relative = _write_local_pdf(local_root, "2026-10", payslip_code)
    monkeypatch.setattr(
        "services.payroll.payslip_documents.generate_payslip_pdf",
        lambda snapshot, pay_period, code: str(path),
    )
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = _orm_mapped_payslip(payslip_code=payslip_code)
    stored = attach_generated_payslip_pdf(
        payslip,
        snapshot={},
        pay_period="2026-10",
        employee_code="9",
        store=store,
    )
    assert stored.drive_file_id in gateway.files
    delete_stored_payslip_document(stored, store=store)
    assert stored.drive_file_id in gateway.deleted
    assert gateway.files[stored.drive_file_id]["trashed"] is True


def test_gateway_delete_file_trashes_via_update():
    """Shared Drive cleanup must trash (update) rather than permanently delete."""
    files_api = _RecordingDriveFilesApi()
    gateway = GoogleDrivePayslipGateway(_RecordingDriveClient(files_api), "root-folder")
    gateway.delete_file("drive-file-1")
    assert files_api.delete_calls == []
    assert len(files_api.update_calls) == 1
    call = files_api.update_calls[0]
    assert call["fileId"] == "drive-file-1"
    assert call["body"] == {"trashed": True}
    assert call["supportsAllDrives"] is True


def test_gateway_delete_file_maps_trash_failure_to_storage_error():
    files_api = _RecordingDriveFilesApi(fail_update=True)
    gateway = GoogleDrivePayslipGateway(_RecordingDriveClient(files_api), "root-folder")
    with pytest.raises(PayslipDocumentStorageError, match="temporarily unavailable"):
        gateway.delete_file("drive-file-2")
    assert files_api.delete_calls == []
    assert len(files_api.update_calls) == 1


def test_store_delete_uses_gateway_trash(local_root):
    gateway = FakeDriveGateway()
    gateway.files["drive-9"] = {
        "parent_id": "p",
        "filename": "a.pdf",
        "content": PDF_BYTES,
        "trashed": False,
    }
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    store.delete(StoredPayslipDocument(provider=PROVIDER_GOOGLE_DRIVE, drive_file_id="drive-9"))
    assert gateway.deleted == ["drive-9"]
    assert gateway.files["drive-9"]["trashed"] is True
    assert gateway.file_exists("drive-9") is False


def test_replacement_delete_local_document(local_root):
    payslip_code = str(uuid.uuid4())
    path, relative = _write_local_pdf(local_root, "2026-10", payslip_code)
    stored = StoredPayslipDocument(provider=PROVIDER_LOCAL, local_path=relative)
    delete_stored_payslip_document(stored)
    assert not path.exists()


def test_own_payslip_authorization_still_requires_document(local_root):
    payslip = SimpleNamespace(
        payslip_name="Empty",
        payslip_file_path=None,
        payslip_storage_provider=None,
        payslip_drive_file_id=None,
    )
    assert payslip_has_document(payslip) is False
    with pytest.raises(HTTPException) as missing:
        verify_payslip_document_available(payslip)
    assert missing.value.status_code == 409


def test_parse_rejects_empty_and_contradictory_locators():
    with pytest.raises(PayslipDocumentStorageError):
        parse_payslip_locator(
            SimpleNamespace(
                payslip_file_path="gdrive:",
                payslip_storage_provider=None,
                payslip_drive_file_id=None,
            )
        )
    with pytest.raises(PayslipDocumentStorageError):
        parse_payslip_locator(
            SimpleNamespace(
                payslip_file_path=None,
                payslip_storage_provider=PROVIDER_GOOGLE_DRIVE,
                payslip_drive_file_id="",
            )
        )
    with pytest.raises(PayslipDocumentStorageError):
        parse_payslip_locator(
            SimpleNamespace(
                payslip_file_path="payslips/output/a.pdf",
                payslip_storage_provider=PROVIDER_GOOGLE_DRIVE,
                payslip_drive_file_id="file-1",
            )
        )
    provider, locator = parse_payslip_locator(
        SimpleNamespace(
            payslip_file_path="payslips/output/a.pdf",
            payslip_storage_provider=PROVIDER_LOCAL,
            payslip_drive_file_id=None,
        )
    )
    assert provider == PROVIDER_LOCAL
    assert locator == "payslips/output/a.pdf"
    provider, locator = parse_payslip_locator(
        SimpleNamespace(
            payslip_file_path=None,
            payslip_storage_provider=PROVIDER_GOOGLE_DRIVE,
            payslip_drive_file_id="file-9",
        )
    )
    assert provider == PROVIDER_GOOGLE_DRIVE
    assert locator == "file-9"
    # Dedicated columns win over transitional path when provider is set.
    provider, locator = parse_payslip_locator(
        SimpleNamespace(
            payslip_file_path=None,
            payslip_storage_provider=PROVIDER_GOOGLE_DRIVE,
            payslip_drive_file_id="dedicated",
        )
    )
    assert locator == "dedicated"


def test_historical_drive_with_local_default_provider(local_root, monkeypatch):
    gateway = FakeDriveGateway()
    gateway.files["hist-1"] = {
        "parent_id": "p",
        "filename": "a.pdf",
        "content": PDF_BYTES,
        "trashed": False,
    }
    monkeypatch.setenv("PAYSLIP_STORAGE_PROVIDER", "local")
    store = GoogleDrivePayslipDocumentStore(gateway=gateway, root_folder_id="root-folder")
    payslip = SimpleNamespace(
        payslip_name="History",
        payslip_file_path=None,
        payslip_storage_provider=PROVIDER_GOOGLE_DRIVE,
        payslip_drive_file_id="hist-1",
    )
    document = load_payslip_document(payslip, store=store)
    assert document.content == PDF_BYTES

    monkeypatch.delenv("PAYSLIP_GOOGLE_DRIVE_FOLDER_ID", raising=False)
    monkeypatch.delenv("PAYSLIP_GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE", raising=False)
    with pytest.raises(HTTPException) as missing_config:
        load_payslip_document(payslip)
    assert missing_config.value.status_code == 503


def test_historical_missing_documents_report():
    rows = [
        SimpleNamespace(
            payslip_code=uuid.uuid4(),
            job_code=uuid.uuid4(),
            pay_period="2026-10",
            lifecycle_status="published",
            version=1,
            created_at=None,
            payslip_storage_provider=None,
            payslip_file_path=None,
            payslip_drive_file_id=None,
        ),
        SimpleNamespace(
            payslip_code=uuid.uuid4(),
            job_code=uuid.uuid4(),
            pay_period="2026-10",
            lifecycle_status="published",
            version=1,
            created_at=None,
            payslip_storage_provider=PROVIDER_LOCAL,
            payslip_file_path="payslips/output/2026-10/a.pdf",
            payslip_drive_file_id=None,
        ),
        SimpleNamespace(
            payslip_code=uuid.uuid4(),
            job_code=uuid.uuid4(),
            pay_period="2026-10",
            lifecycle_status="published",
            version=1,
            created_at=None,
            payslip_storage_provider=None,
            payslip_file_path="gdrive:file-legacy",
            payslip_drive_file_id=None,
        ),
        SimpleNamespace(
            payslip_code=uuid.uuid4(),
            job_code=uuid.uuid4(),
            pay_period="2026-10",
            lifecycle_status="published",
            version=1,
            created_at=None,
            payslip_storage_provider=PROVIDER_GOOGLE_DRIVE,
            payslip_file_path=None,
            payslip_drive_file_id="file-dedicated",
        ),
    ]

    class Query:
        def __init__(self, data):
            self.data = data

        def filter(self, *args, **kwargs):
            # Approximate SQL prefilter with payslip_has_document inversion for unit test.
            self.data = [row for row in self.data if not payslip_has_document(row)]
            return self

        def order_by(self, *args, **kwargs):
            return self

        def all(self):
            return list(self.data)

    class Session:
        def query(self, model):
            return Query(list(rows))

    result = list_payslips_missing_documents(Session(), pay_period="2026-10", offset=0, limit=10)
    assert result["missing_count"] == 1
    assert result["total"] == 1
    assert result["payslips"][0]["has_local_path"] is False
    assert result["payslips"][0]["has_drive_file_id"] is False


def test_missing_documents_pagination_after_filter():
    missing_rows = [
        SimpleNamespace(
            payslip_code=uuid.uuid4(),
            job_code=uuid.uuid4(),
            pay_period="2026-10",
            lifecycle_status="published",
            version=i,
            created_at=None,
            payslip_storage_provider=None,
            payslip_file_path=None,
            payslip_drive_file_id=None,
        )
        for i in range(5)
    ]

    class Query:
        def filter(self, *args, **kwargs):
            return self

        def order_by(self, *args, **kwargs):
            return self

        def all(self):
            return list(missing_rows)

    class Session:
        def query(self, model):
            return Query()

    page = list_payslips_missing_documents(Session(), offset=2, limit=2)
    assert page["missing_count"] == 5
    assert len(page["payslips"]) == 2
    assert page["payslips"][0]["version"] == 2


def test_local_store_rejects_path_outside_root(local_root, tmp_path):
    store = LocalPayslipDocumentStore(root=local_root)
    outside = tmp_path / "escape.pdf"
    outside.write_bytes(PDF_BYTES)
    with pytest.raises(PayslipDocumentStorageError):
        store.verify_local_path(str(outside))


def test_replacement_storage_error_returns_503(monkeypatch):
    from endpoints.payroll import payslips as payslips_mod

    class FakeDB:
        def __init__(self):
            self.rolled_back = False

        def add(self, obj):
            return None

        def flush(self):
            return None

        def commit(self):
            raise AssertionError("commit should not run")

        def rollback(self):
            self.rolled_back = True

        def refresh(self, obj):
            return None

        def query(self, *args):
            return self

        def filter(self, *args):
            return self

        def order_by(self, *args):
            return self

        def first(self):
            return SimpleNamespace(employee_code="1")

    db = FakeDB()
    source = SimpleNamespace(
        pay_period="2026-10",
        calculation_snapshot={"earnings": [], "deductions": [], "totals": {}},
        job_code=uuid.uuid4(),
        payslip_name="October",
        payroll_run_code=None,
        compensation_code=None,
        period_start=None,
        period_end=None,
        payment_date=None,
        paid_days=None,
        lop_days=None,
        employee_snapshot={"employee_code": "1"},
        version=1,
        payslip_code=uuid.uuid4(),
    )
    request = SimpleNamespace(
        earnings=[SimpleNamespace(line_key="basic", display_label="Basic", amount=100)],
        deductions=[],
        correction_reason="fix amount",
    )
    monkeypatch.setattr(
        payslips_mod,
        "has_newer_payslip_version",
        lambda db, source: False,
    )
    monkeypatch.setattr(
        payslips_mod,
        "attach_generated_payslip_pdf",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            PayslipDocumentStorageError("Payslip PDF could not be stored")
        ),
    )
    cleaned = {"called": False}
    monkeypatch.setattr(
        payslips_mod,
        "delete_stored_payslip_document",
        lambda stored: cleaned.__setitem__("called", True),
    )

    with pytest.raises(HTTPException) as exc:
        payslips_mod._create_replacement_draft(
            db,
            source=source,
            request=request,
            payroll_admin=SimpleNamespace(user_id=uuid.uuid4()),
            event_action="test_replacement",
            retain_payroll_run_link=False,
        )
    assert exc.value.status_code == 503
    assert db.rolled_back is True
    assert "credential" not in str(exc.value.detail).lower()
