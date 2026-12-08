import json
import tempfile
import unittest
from pathlib import Path

from report_agent.experiments.manifest import load_experiment_config
from report_agent.orchestration.variants import ArchitectureVariant


class ExperimentConfigTests(unittest.TestCase):
    def write_config(self, **overrides):
        values = {
            "variant": "pipeline_a",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "retry_budget": 1,
            "max_rows": 1000,
        }
        values.update(overrides)
        temp = tempfile.TemporaryDirectory()
        path = Path(temp.name) / "experiment.json"
        path.write_text(json.dumps(values), encoding="utf-8")
        self.addCleanup(temp.cleanup)
        return path

    def test_loads_each_supported_architecture_variant(self):
        for value, expected in (
            ("pipeline_a", ArchitectureVariant.PIPELINE_A),
            ("supervisor_b", ArchitectureVariant.SUPERVISOR_B),
            ("monolithic_c", ArchitectureVariant.MONOLITHIC_C),
        ):
            with self.subTest(value=value):
                config = load_experiment_config(self.write_config(variant=value))
                self.assertIs(config.variant, expected)
                self.assertEqual(config.model, "gpt-6.1-sol")

    def test_rejects_unknown_or_extra_fields(self):
        with self.assertRaisesRegex(ValueError, "variant"):
            load_experiment_config(self.write_config(variant="other"))
        with self.assertRaisesRegex(ValueError, "fields"):
            load_experiment_config(self.write_config(unexpected=True))

    def test_rejects_invalid_frozen_controls(self):
        invalid = (
            ({"reasoning_effort": "ultra"}, "reasoning"),
            ({"retry_budget": -1}, "retry"),
            ({"max_rows": 0}, "max_rows"),
        )
        for overrides, message in invalid:
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, message):
                load_experiment_config(self.write_config(**overrides))


if __name__ == "__main__":
    unittest.main()
