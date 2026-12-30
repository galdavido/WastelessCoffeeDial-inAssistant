"""The response models must refuse what the serializers did not promise.

Every model in core/api_schemas.py forbids unknown keys and requires every
field, so a serializer that grows or loses a key is a 500 in
tests/test_api_flows.py instead of quietly changing what app.js receives.
That only works while every model is strict, which is what is checked here.
"""

from __future__ import annotations

import inspect
import unittest

from pydantic import BaseModel, ValidationError

from core import api_schemas
from core.api_schemas import CoffeeDataOut

# Echoes the client's own coffee_data, so it cannot know every key.
LOOSE = {CoffeeDataOut}


class TestEveryModelIsStrict(unittest.TestCase):
    def test_no_model_lets_a_key_come_or_go_unnoticed(self) -> None:
        models = [
            model
            for _, model in inspect.getmembers(api_schemas, inspect.isclass)
            if issubclass(model, BaseModel) and model.__module__ == api_schemas.__name__
        ]
        self.assertGreater(len(models), 30)
        for model in models:
            if model in LOOSE:
                continue
            with self.subTest(model=model.__name__):
                self.assertEqual(model.model_config.get("extra"), "forbid")
                optional = [
                    name
                    for name, field in model.model_fields.items()
                    if not field.is_required()
                ]
                self.assertEqual(optional, [], "a missing key would go unnoticed")

    def test_coffee_data_keeps_unknown_keys_and_tolerates_missing_ones(self) -> None:
        dumped = CoffeeDataOut.model_validate(
            {
                "preferred_dose_g": 18.0,
                "dose_from_roast": True,
                "name": "X",
                "varietal": "Bourbon",
            }
        ).model_dump()
        self.assertEqual(dumped["varietal"], "Bourbon")
        self.assertIsNone(dumped["origin"])
        with self.assertRaises(ValidationError):
            CoffeeDataOut.model_validate({"dose_from_roast": True})


if __name__ == "__main__":
    unittest.main()
