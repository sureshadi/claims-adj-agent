"""The chatbot screens (app/streamlit_app.py), on a small made-up database and a fake model."""

import os
import unittest
from pathlib import Path
from unittest import mock

from tests.tools.test_claims_sql import DatabaseTest, FakeLLM, sql_reply
from tools import claims_sql

APP = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")


class ChatbotTests(DatabaseTest):
    def setUp(self):
        super().setUp()
        from streamlit.testing.v1 import AppTest

        self.AppTest = AppTest
        self.patches = [
            mock.patch.object(claims_sql, "DB_PATH", self.db),
            mock.patch.object(claims_sql.config, "load_env"),
            mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test"}),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        super().tearDown()

    def test_missing_key_shows_setup_message(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            at = self.AppTest.from_file(APP).run(timeout=30)
        self.assertIn("OPENAI_API_KEY is not set", at.error[0].value)

    def test_missing_database_shows_build_message(self):
        with mock.patch.object(claims_sql, "DB_PATH", Path(self.tmp.name) / "missing.db"):
            at = self.AppTest.from_file(APP).run(timeout=30)
        self.assertIn("python3 -m ingestion.load_claims", at.error[0].value)

    def test_question_shows_answer_table_and_sql(self):
        llm = FakeLLM(sql_reply("SELECT claim_id, amount_usd FROM test_claims WHERE amount_usd > 1000"),
                      "One claim: C-2.")
        with mock.patch.object(claims_sql, "make_llm", return_value=llm):
            at = self.AppTest.from_file(APP).run(timeout=30)
            at.chat_input[0].set_value("Which claims are over $1,000?").run(timeout=30)
        self.assertFalse(at.exception)
        self.assertIn("One claim: C-2.", [m.value for m in at.markdown])
        self.assertEqual(at.dataframe[0].value.iloc[0]["claim_id"], "C-2")
        self.assertIn("amount_usd > 1000", at.code[0].value)

    def test_sample_question_button_asks_it(self):
        llm = FakeLLM(sql_reply("SELECT COUNT(*) AS n FROM claim_history"), "One past claim.")
        with mock.patch.object(claims_sql, "make_llm", return_value=llm):
            at = self.AppTest.from_file(APP).run(timeout=30)
            at.sidebar.button[1].click().run(timeout=30)  # [0] is "Clear chat"
        self.assertEqual(llm.calls[0][-1].content, at.sidebar.button[1].label)
        self.assertIn("One past claim.", [m.value for m in at.markdown])


if __name__ == "__main__":
    unittest.main()
