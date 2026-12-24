# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Sample-template loader must deliver V2 even when a V1 row already exists."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from m8flow_backend.services import sample_template_loader as loader


def test_version_is_v3():
    assert loader.VERSION == "V3"
    assert loader._template_version("recurring-timer-start-verification") == "V4"
    assert loader._template_version("call-activity-data-mapping") == "V7"
    assert loader._template_version("eligibility-check-child") == "V4"
    assert loader._template_version("other-sample") == "V3"


def test_recurring_timer_verification_template_has_reviewer_pool():
    import xml.etree.ElementTree as ET
    import zipfile
    from pathlib import Path

    sample_dir = Path(loader._SAMPLE_TEMPLATES_DIR)
    bpmn_name = "Recurring Timer Start Verification.bpmn"
    bpmn_source = (sample_dir / bpmn_name).read_bytes()
    with zipfile.ZipFile(sample_dir / "Recurring Timer Start Verification.zip") as archive:
        packaged_bpmn = archive.read(bpmn_name)

    assert packaged_bpmn == bpmn_source
    root = ET.fromstring(packaged_bpmn)
    ns = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL"}
    participant = root.find("bpmn:collaboration/bpmn:participant", ns)
    lane = root.find(".//bpmn:lane[@name='reviewer']", ns)

    assert participant is not None
    assert participant.attrib["processRef"] == "Process_recurring_timer_start_verification"
    assert lane is not None
    assert lane.findtext("bpmn:flowNodeRef", namespaces=ns) == "Task_inspect_occurrence"


def test_cron_timer_start_template_is_standalone_and_contains_cron_cycle():
    import xml.etree.ElementTree as ET
    import zipfile
    from pathlib import Path

    sample_dir = Path(loader._SAMPLE_TEMPLATES_DIR)
    bpmn_name = "Cron Timer Start.bpmn"
    zip_name = "Cron Timer Start.zip"
    bpmn_source = (sample_dir / bpmn_name).read_bytes()
    with zipfile.ZipFile(sample_dir / zip_name) as archive:
        packaged_bpmn = archive.read(bpmn_name)

    assert loader._derive_template_key(zip_name) == "cron-timer-start"
    assert loader._template_version("cron-timer-start") == loader.VERSION
    assert packaged_bpmn == bpmn_source
    root = ET.fromstring(packaged_bpmn)
    ns = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL"}
    processes = root.findall("bpmn:process", ns)
    timer_cycle = root.findtext(".//bpmn:timeCycle", namespaces=ns)
    reviewer_lane = root.find(".//bpmn:lane[@name='reviewer']", ns)
    reviewer_lane_shape = root.find(
        ".//{http://www.omg.org/spec/BPMN/20100524/DI}BPMNShape[@bpmnElement='Lane_reviewer']"
    )

    assert len(processes) == 1
    assert processes[0].get("id") == "Process_cron_timer_start"
    assert root.find("bpmn:collaboration", ns) is None
    assert timer_cycle is not None
    assert timer_cycle.strip("'\"") == "0 0/1 * * * ?"
    assert reviewer_lane is not None
    assert reviewer_lane.findtext("bpmn:flowNodeRef", namespaces=ns) == (
        "Task_inspect_cron_occurrence"
    )
    assert reviewer_lane_shape is not None
    lane_bounds = reviewer_lane_shape.find("{http://www.omg.org/spec/DD/20100524/DC}Bounds")
    assert lane_bounds is not None


def test_call_activity_mapping_templates_use_a_separate_child_model_without_collaboration():
    import xml.etree.ElementTree as ET
    import zipfile
    from pathlib import Path

    sample_dir = Path(loader._SAMPLE_TEMPLATES_DIR)
    parent_name = "Call Activity Data Mapping.bpmn"
    child_name = "Eligibility Check Child.bpmn"
    parent_source = (sample_dir / parent_name).read_bytes()
    child_source = (sample_dir / child_name).read_bytes()
    with zipfile.ZipFile(sample_dir / "Call Activity Data Mapping.zip") as archive:
        packaged_parent = archive.read(parent_name)
    with zipfile.ZipFile(sample_dir / "Eligibility Check Child.zip") as archive:
        packaged_child = archive.read(child_name)

    assert packaged_parent == parent_source
    assert packaged_child == child_source
    ns = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL"}
    parent_root = ET.fromstring(packaged_parent)
    child_root = ET.fromstring(packaged_child)
    parent_processes = parent_root.findall("bpmn:process", ns)
    child_processes = child_root.findall("bpmn:process", ns)
    call = parent_root.find(".//bpmn:callActivity", ns)

    assert len(parent_processes) == 1
    assert parent_processes[0].get("id") == "Process_customer_intake"
    assert parent_root.find("bpmn:collaboration", ns) is None
    assert len(child_processes) == 1
    assert child_processes[0].get("id") == "Process_customer_eligibility"
    assert call is not None
    assert call.get("calledElement") == "Process_customer_eligibility"
    assert parent_root.find(".//bpmn:dataInputAssociation/bpmn:sourceRef", ns).text == "customerName"
    assert parent_root.find(".//bpmn:dataOutputAssociation/bpmn:targetRef", ns).text == "eligibilityResult"
    child_input = child_root.find(".//bpmn:dataInput[@name='applicantName']", ns)
    child_output = child_root.find(".//bpmn:dataOutput[@name='decision']", ns)
    assert child_input is not None
    assert child_input.get("id") == "applicantName"
    assert child_output is not None
    assert child_output.get("id") == "decision"
    assert child_root.findtext(".//bpmn:inputSet/bpmn:dataInputRefs", namespaces=ns) == "applicantName"
    assert child_root.findtext(".//bpmn:outputSet/bpmn:dataOutputRefs", namespaces=ns) == "decision"
    child_script = child_root.findtext(".//bpmn:scriptTask/bpmn:script", namespaces=ns)
    assert child_script is not None
    assert "applicantName" in child_script
    assert "decision = 'approved'" in child_script
    task_input = child_root.find(".//bpmn:scriptTask/bpmn:ioSpecification/bpmn:dataInput", ns)
    task_output = child_root.find(".//bpmn:scriptTask/bpmn:ioSpecification/bpmn:dataOutput", ns)
    assert task_input is not None and task_input.get("name") == "applicantName"
    assert task_output is not None and task_output.get("name") == "decision"


def test_child_mapping_names_survive_template_process_id_remapping():
    import xml.etree.ElementTree as ET
    from pathlib import Path

    from m8flow_backend.services.template_service import TemplateService

    sample_dir = Path(loader._SAMPLE_TEMPLATES_DIR)
    source = (sample_dir / "Eligibility Check Child.bpmn").read_bytes()
    transformed, _ = TemplateService._transform_bpmn_content(source, "eligibility-child-import")

    root = ET.fromstring(transformed)
    ns = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL"}
    child_input = root.find(".//bpmn:dataInput[@name='applicantName']", ns)
    child_output = root.find(".//bpmn:dataOutput[@name='decision']", ns)

    assert child_input is not None and child_input.get("id") == "applicantName"
    assert child_output is not None and child_output.get("id") == "decision"
    assert root.findtext(".//bpmn:inputSet/bpmn:dataInputRefs", namespaces=ns) == "applicantName"
    assert root.findtext(".//bpmn:outputSet/bpmn:dataOutputRefs", namespaces=ns) == "decision"


class _Query:
    def __init__(self, result, calls):
        self._result = result
        self._calls = calls

    def filter_by(self, **kwargs):
        self._calls.append(kwargs)
        return self

    def first(self):
        return self._result


@pytest.fixture
def loader_env(tmp_path, monkeypatch):
    import zipfile

    sample_dir = tmp_path / "sample_templates"
    sample_dir.mkdir()
    zip_path = sample_dir / "demo-template.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("process.bpmn", "<bpmn:definitions />")

    monkeypatch.setattr(loader, "_SAMPLE_TEMPLATES_DIR", str(sample_dir))
    monkeypatch.setenv("M8FLOW_LOAD_SAMPLE_TEMPLATES", "true")
    return sample_dir


def _run_loader(existing_row, calls, storage=None):
    flask_app = MagicMock()
    flask_app.app_context.return_value.__enter__ = lambda *_: None
    flask_app.app_context.return_value.__exit__ = lambda *_: None

    added = []
    session = MagicMock()
    session.query.return_value = _Query(existing_row, calls)
    with (
        patch.object(loader, "resolve_default_shared_realm_tenant_id", return_value="tenant-1"),
        patch.object(loader, "FilesystemTemplateStorageService", return_value=storage or MagicMock()),
        patch.object(loader, "get_session_factory", return_value=lambda: session),
        patch.object(loader, "TemplateModel") as template_model,
        patch.object(loader, "file_type_from_filename", return_value="bpmn"),
    ):
        template_model.side_effect = lambda **kwargs: added.append(kwargs) or MagicMock()
        loader.load_sample_templates(flask_app)
    return added


def test_existence_check_includes_the_version(loader_env):
    calls: list[dict] = []
    _run_loader(existing_row=None, calls=calls)

    assert calls, "the loader never queried for an existing template"
    assert calls[0]["version"] == loader.VERSION
    assert calls[0]["template_key"] == "demo-template"
    assert calls[0]["m8f_tenant_id"] == "tenant-1"


def test_template_is_loaded_when_only_an_older_version_exists(loader_env):
    calls: list[dict] = []
    added = _run_loader(existing_row=None, calls=calls)

    assert len(added) == 1
    assert added[0]["version"] == "V3"


def test_recurring_timer_template_loads_as_v4(tmp_path, monkeypatch):
    import zipfile

    sample_dir = tmp_path / "sample_templates"
    sample_dir.mkdir()
    with zipfile.ZipFile(sample_dir / "recurring-timer-start-verification.zip", "w") as archive:
        archive.writestr("process.bpmn", "<bpmn:definitions />")
    monkeypatch.setattr(loader, "_SAMPLE_TEMPLATES_DIR", str(sample_dir))
    monkeypatch.setenv("M8FLOW_LOAD_SAMPLE_TEMPLATES", "true")

    calls: list[dict] = []
    storage = MagicMock()
    added = _run_loader(existing_row=None, calls=calls, storage=storage)

    assert calls[0]["version"] == "V4"
    assert added[0]["version"] == "V4"
    storage.store_file.assert_called_once_with(
        "tenant-1", "recurring-timer-start-verification", "V4",
        "process.bpmn", "bpmn", b"<bpmn:definitions />",
    )


def test_template_is_skipped_when_the_same_version_exists(loader_env):
    calls: list[dict] = []
    added = _run_loader(existing_row=MagicMock(), calls=calls)

    assert added == []


def test_existing_template_files_missing_from_storage_are_restored(loader_env):
    """a DB row whose files are gone from storage (e.g. a recreated
    templates volume) must be healed from the ZIP, not skipped forever."""
    existing = MagicMock()
    existing.files = [{"file_type": "bpmn", "file_name": "process.bpmn"}]
    storage = MagicMock()
    storage.list_files.return_value = []

    added = _run_loader(existing_row=existing, calls=[], storage=storage)

    assert added == []
    storage.store_file.assert_called_once_with(
        "tenant-1", "demo-template", "V3", "process.bpmn", "bpmn", b"<bpmn:definitions />"
    )


def test_restore_names_files_the_zip_cannot_supply(loader_env, caplog):
    existing = MagicMock()
    existing.files = [
        {"file_type": "bpmn", "file_name": "process.bpmn"},
        {"file_type": "json", "file_name": "gone.json"},
        {"file_type": "other"},
    ]
    storage = MagicMock()
    storage.list_files.return_value = []

    with caplog.at_level("WARNING", logger=loader.__name__):
        _run_loader(existing_row=existing, calls=[], storage=storage)

    storage.store_file.assert_called_once()
    assert "missing 2 file(s)" in caplog.text
    assert "restored 1" in caplog.text
    assert "not in the ZIP: gone.json" in caplog.text


def test_restore_failure_is_logged_without_aborting_the_load(loader_env, caplog):
    existing = MagicMock()
    existing.files = [{"file_type": "bpmn", "file_name": "process.bpmn"}]
    storage = MagicMock()
    storage.list_files.return_value = []
    storage.store_file.side_effect = OSError("disk full")

    with caplog.at_level("INFO", logger=loader.__name__):
        _run_loader(existing_row=existing, calls=[], storage=storage)

    assert "demo-template.zip" in caplog.text
    assert "Sample templates loading complete" in caplog.text


def test_existing_template_with_files_in_storage_is_not_rewritten(loader_env):
    existing = MagicMock()
    existing.files = [{"file_type": "bpmn", "file_name": "process.bpmn"}]
    storage = MagicMock()
    storage.list_files.return_value = [{"file_name": "process.bpmn", "file_type": "bpmn"}]

    _run_loader(existing_row=existing, calls=[], storage=storage)

    storage.store_file.assert_not_called()


def test_create_app_does_not_load_samples_in_unit_testing(db_engine, monkeypatch):
    monkeypatch.setenv("M8FLOW_LOAD_SAMPLE_TEMPLATES", "true")
    with patch("m8flow_backend.services.sample_template_loader.load_sample_templates") as load:
        from m8flow_backend.app import create_app

        create_app()
        load.assert_not_called()


def test_create_app_loads_samples_outside_unit_testing(db_engine, monkeypatch):
    monkeypatch.setenv("M8FLOW_LOAD_SAMPLE_TEMPLATES", "true")
    # app.py binds the helper at import time — patch the name used there.
    with patch("m8flow_backend.app.is_unit_testing_environment", return_value=False):
        with patch("m8flow_backend.services.sample_template_loader.load_sample_templates") as load:
            from m8flow_backend.app import create_app

            create_app()
            load.assert_called_once()
