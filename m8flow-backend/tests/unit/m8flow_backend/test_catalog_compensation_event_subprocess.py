from importlib.metadata import version
from pathlib import Path

import pytest
from m8flow_core import api
from m8flow_core.errors import ValidationError

from m8flow_backend.catalog import _reject_unsupported_constructs, versioned
from m8flow_backend.errors import ApiError


FIXTURE = (
    Path(__file__).resolve().parents[2] / "fixtures" / "compensation_event_subprocess"
    / "row41-compensation-event-subprocess.bpmn"
)


def test_inline_compensation_is_delegated_to_public_core_validator(monkeypatch):
    source = FIXTURE.read_text(encoding="utf-8")
    validated = []
    monkeypatch.setattr(api, "validate_compensation_bpmn", validated.append)
    _reject_unsupported_constructs(source)
    assert validated == [source]


@pytest.mark.parametrize("trigger", ["timer", "signal", "message"])
def test_mixed_compensation_start_surfaces_core_validation(monkeypatch, trigger):
    source = FIXTURE.read_text(encoding="utf-8").replace(
        '<bpmn:startEvent id="Evt_start">',
        f'<bpmn:startEvent id="Evt_start"><bpmn:{trigger}EventDefinition/>',
    )
    message = "Compensation start must have exactly one compensation event definition"

    def reject_mixed_start(xml):
        assert xml == source
        raise ValidationError(message)

    monkeypatch.setattr(api, "validate_compensation_bpmn", reject_mixed_start)
    with pytest.raises(ApiError, match=message) as error:
        versioned.validate_bpmn(source)
    assert error.value.status_code == 400
    assert error.value.error_code == "unsupported_bpmn"


def test_inline_compensation_keeps_older_core_rejection(monkeypatch):
    def older_core(source):
        raise ValidationError("Event subprocesses in compensation models are unsupported")

    monkeypatch.setattr(api, "validate_compensation_bpmn", older_core)
    with pytest.raises(ApiError, match="Event subprocesses in compensation models") as error:
        _reject_unsupported_constructs(FIXTURE.read_text(encoding="utf-8"))
    assert error.value.status_code == 400
    assert error.value.error_code == "unsupported_bpmn"


def test_inline_compensation_requires_core_validation_api(monkeypatch):
    monkeypatch.delattr(api, "validate_compensation_bpmn")
    with pytest.raises(ApiError, match="installed core does not support compensation"):
        _reject_unsupported_constructs(FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("validate", [_reject_unsupported_constructs, versioned.validate_bpmn])
def test_inline_compensation_with_installed_core(validate):
    source = FIXTURE.read_text(encoding="utf-8")
    if version("m8flow-core") == "1.1.0b3":
        with pytest.raises(ApiError, match="Event subprocesses in compensation models"):
            validate(source)
    else:
        # A fixed wheel must actually validate; do not silently skip a broken release.
        validate(source)
