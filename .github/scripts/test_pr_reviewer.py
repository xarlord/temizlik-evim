import unittest
from unittest.mock import patch, MagicMock
import json

# Import functions from pr_reviewer
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.text = "diff content"
        mock_response.raise_for_status.return_value = None
        mock_get.return_value = mock_response

        diff = pr_reviewer.get_pr_diff("http://fake-url", "fake-token")
        self.assertEqual(diff, "diff content")
        mock_get.assert_called_once_with("http://fake-url", headers={
            "Authorization": "token fake-token",
            "Accept": "application/vnd.github.v3.diff"
        })

    def test_check_ci_status_success(self):
        pr_mock = MagicMock()
        commit_mock = MagicMock()
        pr_mock.get_commits.return_value.reversed = [commit_mock]

        status_mock = MagicMock()
        status_mock.context = "Some check"
        status_mock.state = "success"
        commit_mock.get_statuses.return_value = [status_mock]

        check_run_mock = MagicMock()
        check_run_mock.name = "Some other check"
        check_run_mock.status = "completed"
        check_run_mock.conclusion = "success"
        commit_mock.get_check_runs.return_value = [check_run_mock]

        passed, state = pr_reviewer.check_ci_status(pr_mock)
        self.assertTrue(passed)
        self.assertEqual(state, "Success")

    def test_check_ci_status_pending(self):
        pr_mock = MagicMock()
        commit_mock = MagicMock()
        pr_mock.get_commits.return_value.reversed = [commit_mock]

        status_mock = MagicMock()
        status_mock.context = "Some check"
        status_mock.state = "pending"
        commit_mock.get_statuses.return_value = [status_mock]

        commit_mock.get_check_runs.return_value = []

        passed, state = pr_reviewer.check_ci_status(pr_mock)
        self.assertFalse(passed)
        self.assertEqual(state, "Pending")

    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.OPENAI_API_KEY', 'fake-key')
    def test_analyze_diff_approved(self, mock_openai):
        mock_client = MagicMock()
        mock_openai.return_value = mock_client

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({
            "approved": True,
            "summary": "Looks good",
            "issues": []
        })
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.analyze_diff("fake diff")
        self.assertTrue(result["approved"])
        self.assertEqual(result["summary"], "Looks good")

    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.OPENAI_API_KEY', 'fake-key')
    def test_analyze_diff_rejected(self, mock_openai):
        mock_client = MagicMock()
        mock_openai.return_value = mock_client

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({
            "approved": False,
            "summary": "Needs work",
            "issues": [
                {
                    "file": "test.py",
                    "line": 10,
                    "description": "Bad code",
                    "remediation": "Fix it"
                }
            ]
        })
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.analyze_diff("fake diff")
        self.assertFalse(result["approved"])
        self.assertEqual(len(result["issues"]), 1)
        self.assertEqual(result["issues"][0]["file"], "test.py")

if __name__ == '__main__':
    unittest.main()
