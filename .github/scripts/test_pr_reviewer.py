import unittest
from unittest.mock import MagicMock, patch
from pr_reviewer import check_ci_status, analyze_with_openai

class TestPRReviewer(unittest.TestCase):

    def test_check_ci_status_success(self):
        pr = MagicMock()
        commit = MagicMock()
        status = MagicMock()
        status.state = "success"
        commit.get_combined_status.return_value = status

        # Mocking empty check runs to rely on combined status
        commit.get_check_runs.return_value = []
        pr.get_commits.return_value = [commit]

        repo = MagicMock()
        passed, msg = check_ci_status(repo, pr)
        self.assertTrue(passed)
        self.assertEqual(msg, "CI checks are Success.")

    def test_check_ci_status_pending(self):
        pr = MagicMock()
        commit = MagicMock()
        status = MagicMock()
        status.state = "pending"
        commit.get_combined_status.return_value = status

        commit.get_check_runs.return_value = []
        pr.get_commits.return_value = [commit]

        repo = MagicMock()
        passed, msg = check_ci_status(repo, pr)
        self.assertFalse(passed)
        self.assertEqual(msg, "CI checks are Pending.")

    def test_check_ci_status_failure(self):
        pr = MagicMock()
        commit = MagicMock()
        status = MagicMock()
        status.state = "failure"
        commit.get_combined_status.return_value = status

        commit.get_check_runs.return_value = []
        pr.get_commits.return_value = [commit]

        repo = MagicMock()
        passed, msg = check_ci_status(repo, pr)
        self.assertFalse(passed)
        self.assertEqual(msg, "CI checks have Failed.")

    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.os.getenv')
    def test_analyze_with_openai_pass(self, mock_getenv, mock_openai_client):
        mock_getenv.return_value = "dummy_key"

        mock_client_instance = MagicMock()
        mock_openai_client.return_value = mock_client_instance

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = 'PASS: - Fixed a typo\n- Added a test'
        mock_client_instance.chat.completions.create.return_value = mock_response

        passed, msg, summary = analyze_with_openai("diff content")

        self.assertTrue(passed)
        self.assertEqual(msg, "Passed")
        self.assertEqual(summary, "- Fixed a typo\n- Added a test")

    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.os.getenv')
    def test_analyze_with_openai_fail(self, mock_getenv, mock_openai_client):
        mock_getenv.return_value = "dummy_key"

        mock_client_instance = MagicMock()
        mock_openai_client.return_value = mock_client_instance

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = 'FAIL: Found a hardcoded API key on line 12.'
        mock_client_instance.chat.completions.create.return_value = mock_response

        passed, msg, summary = analyze_with_openai("diff content")

        self.assertFalse(passed)
        self.assertEqual(msg, "Failed")
        self.assertEqual(summary, "Found a hardcoded API key on line 12.")

if __name__ == '__main__':
    unittest.main()
