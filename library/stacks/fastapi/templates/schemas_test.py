# library-expected: templates/schemas_test.py::test_schemas
import pytest
from pydantic import ValidationError
from sample import ItemCreate, ItemOut, ItemPatch


def test_schemas() -> None:
    assert ItemCreate(name="one").name == "one"
    assert ItemPatch().changes() == {}
    assert ItemPatch(name=None).changes() == {"name": None}
    assert ItemOut(id=1, name="one").model_dump() == {"id": 1, "name": "one"}
    with pytest.raises(ValidationError):
        ItemCreate.model_validate({"name": "one", "extra": 1})
    with pytest.raises(ValidationError):
        ItemPatch.model_validate({"name": 5})
    with pytest.raises(ValidationError):
        ItemOut.model_validate({"id": 1, "name": "one", "internal": "x"})
