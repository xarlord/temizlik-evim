import unittest
from unittest.mock import patch, MagicMock
import json
import os
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff_success(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "diff content"
        mock_get.return_value = mock_response

        diff = pr_reviewer.get_pr_diff("token", "repo", 1)
        self.assertEqual(diff, "diff content")
        mock_get.assert_called_once()

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff_failure(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        diff = pr_reviewer.get_pr_diff("token", "repo", 1)
        self.assertIsNone(diff)

    def test_verify_ci_status_success(self):
        mock_repo = MagicMock()
        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_run1 = MagicMock()
        mock_run1.name = "tests"
        mock_run1.status = "completed"
        mock_run1.conclusion = "success"

        mock_run2 = MagicMock()
        mock_run2.name = "pr_reviewer"

        mock_commit.get_check_runs.return_value = [mock_run1, mock_run2]

        passed, msg = pr_reviewer.verify_ci_status(mock_repo, "sha")
        self.assertTrue(passed)

    def test_verify_ci_status_failure_pending(self):
        mock_repo = MagicMock()
        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_run1 = MagicMock()
        mock_run1.name = "tests"
        mock_run1.status = "in_progress"

        mock_commit.get_check_runs.return_value = [mock_run1]

        passed, msg = pr_reviewer.verify_ci_status(mock_repo, "sha")
        self.assertFalse(passed)
        self.assertIn("in_progress", msg)

    def test_verify_ci_status_failure_failed(self):
        mock_repo = MagicMock()
        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_run1 = MagicMock()
        mock_run1.name = "tests"
        mock_run1.status = "completed"
        mock_run1.conclusion = "failure"

        mock_commit.get_check_runs.return_value = [mock_run1]

        passed, msg = pr_reviewer.verify_ci_status(mock_repo, "sha")
        self.assertFalse(passed)
        self.assertIn("failure", msg)

    @patch('pr_reviewer.OpenAI')
    def test_analyze_diff_with_openai_success(self, MockOpenAI):
        mock_client = MockOpenAI()
        mock_response = MagicMock()
        mock_message = MagicMock()
        mock_message.content = json.dumps({"approved": True, "summary": "Looks good", "feedback": ""})
        mock_response.choices = [MagicMock(message=mock_message)]
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.analyze_diff_with_openai("diff", mock_client)
        self.assertTrue(result["approved"])
        self.assertEqual(result["summary"], "Looks good")

    @patch('pr_reviewer.OpenAI')
    def test_analyze_diff_with_openai_failure(self, MockOpenAI):
        mock_client = MockOpenAI()
        mock_client.chat.completions.create.side_effect = Exception("API error")

        result = pr_reviewer.analyze_diff_with_openai("diff", mock_client)
        self.assertFalse(result["approved"])
        self.assertIn("API error", result["feedback"])

if __name__ == '__main__':
    unittest.main()
