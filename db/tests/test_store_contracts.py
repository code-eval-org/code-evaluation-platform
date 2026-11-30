"""The adapters have the same methods and parameters as Student 1's protocols.

These tests need no database.
"""

import inspect

import pytest

from db.adapters import SqlAlchemyEvaluationStore, SqlAlchemySubmissionStore
from shared.store_contracts import EvaluationStore, SubmissionStore


def protocol_methods(protocol):
    return {
        name: member
        for name, member in vars(protocol).items()
        if inspect.isfunction(member) and not name.startswith("_")
    }


@pytest.mark.parametrize(
    "protocol, adapter",
    [(SubmissionStore, SqlAlchemySubmissionStore), (EvaluationStore, SqlAlchemyEvaluationStore)],
)
def test_adapter_implements_every_protocol_method(protocol, adapter):
    methods = protocol_methods(protocol)
    assert methods, "the protocol has no methods?"
    for name, expected_function in methods.items():
        assert hasattr(adapter, name), f"{adapter.__name__} lacks {name}"
        expected = inspect.signature(expected_function).parameters
        actual = inspect.signature(getattr(adapter, name)).parameters
        assert list(actual) == list(expected), f"{name}: parameter names differ"
        for parameter_name, parameter in expected.items():
            assert actual[parameter_name].kind == parameter.kind, f"{name}.{parameter_name}: kind differs"
            assert actual[parameter_name].default == parameter.default, f"{name}.{parameter_name}: default differs"


@pytest.mark.parametrize("adapter", [SqlAlchemySubmissionStore, SqlAlchemyEvaluationStore])
def test_adapters_can_be_built_without_arguments(adapter, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    adapter()  # building one must not need a database