"""tools/tool_definitions.py stays in step with the functions in tools/tools.py and the Decision format."""

import inspect
import json
import unittest
import typing

from tools import claims
from tools.tool_definitions import DECISION_SCHEMA, TOOL_DEFINITIONS
from tools.tools import ClaimTools


class ToolDefinitionTests(unittest.TestCase):
    def setUp(self):
        self.functions = ClaimTools(conn=None).functions()
        self.definitions = {d["function"]["name"]: d["function"] for d in TOOL_DEFINITIONS}

    def test_every_tool_is_defined_once(self):
        self.assertEqual(len(TOOL_DEFINITIONS), len(self.definitions))
        self.assertEqual(sorted(self.definitions), sorted(self.functions))

    def test_parameters_match_the_functions(self):
        for name, function in self.functions.items():
            with self.subTest(name):
                params = self.definitions[name]["parameters"]
                arguments = list(inspect.signature(function).parameters)
                self.assertEqual(list(params["properties"]), arguments)
                self.assertEqual(params["required"], arguments)
                self.assertFalse(params["additionalProperties"])
                self.assertTrue(self.definitions[name]["description"])

    def test_decision_schema_matches_the_decision_model(self):
        self.assertEqual(sorted(DECISION_SCHEMA["properties"]), sorted(claims.Decision.model_fields))
        required = sorted(n for n, f in claims.Decision.model_fields.items() if f.is_required())
        # escalated has a default in the model, but the AI must always say it.
        self.assertEqual(sorted(DECISION_SCHEMA["required"]), sorted(required + ["escalated"]))
        claim_types = typing.get_args(claims.Decision.model_fields["claim_type"].annotation)
        self.assertEqual(tuple(DECISION_SCHEMA["properties"]["claim_type"]["enum"]), claim_types)
        self.assertEqual(DECISION_SCHEMA["properties"]["rules_applied"]["items"]["enum"], list(claims.RULE_NAMES))

    def test_claim_types_match_the_coverage_table(self):
        claim_types = typing.get_args(claims.Decision.model_fields["claim_type"].annotation)
        self.assertEqual(claim_types, claims.CLAIM_TYPES)

    def test_definitions_are_plain_json(self):
        json.dumps(TOOL_DEFINITIONS)


if __name__ == "__main__":
    unittest.main()
