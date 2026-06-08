import unittest
from unittest.mock import patch, MagicMock
import os
import sys

# Import the script
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "fake diff content"
        mock_get.return_value = mock_response

        mock_pr = MagicMock()
        mock_pr.url = "https://api.github.com/repos/test/pulls/1"

        diff = pr_reviewer.get_pr_diff(mock_pr, "fake_token")
        self.assertEqual(diff, "fake diff content")
        mock_get.assert_called_once_with(
            "https://api.github.com/repos/test/pulls/1",
            headers={"Authorization": "token fake_token", "Accept": "application/vnd.github.v3.diff"}
        )

    def test_verify_ci_status_success(self):
        mock_pr = MagicMock()
        mock_commit = MagicMock()

        mock_commits = MagicMock()
        mock_commits.totalCount = 1
        mock_commits.__getitem__.return_value = mock_commit
        mock_pr.get_commits.return_value = mock_commits

        mock_run = MagicMock()
        mock_run.name = "CI"
        mock_run.status = "completed"
        mock_run.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_run]

        mock_status = MagicMock()
        mock_status.context = "CI"
        mock_status.state = "success"
        mock_commit.get_statuses.return_value = [mock_status]

        self.assertTrue(pr_reviewer.verify_ci_status(mock_pr))

    def test_check_scope_and_infra_pass(self):
        mock_pr = MagicMock()
        mock_files = MagicMock()
        mock_files.totalCount = 2

        file1 = MagicMock()
        file1.filename = "app/main.py"
        file2 = MagicMock()
        file2.filename = "app/utils.py"

        mock_files.__iter__.return_value = [file1, file2]
        mock_pr.get_files.return_value = mock_files

        self.assertTrue(pr_reviewer.check_scope_and_infra(mock_pr))

    def test_check_scope_and_infra_fail_file_count(self):
        mock_pr = MagicMock()
        mock_files = MagicMock()
        mock_files.totalCount = 31
        mock_pr.get_files.return_value = mock_files
        self.assertFalse(pr_reviewer.check_scope_and_infra(mock_pr))

    def test_check_scope_and_infra_fail_infra_file(self):
        mock_pr = MagicMock()
        mock_files = MagicMock()
        mock_files.totalCount = 2

        file1 = MagicMock()
        file1.filename = "Dockerfile"
        mock_files.__iter__.return_value = [file1]
        mock_pr.get_files.return_value = mock_files

        self.assertFalse(pr_reviewer.check_scope_and_infra(mock_pr))

    @patch('pr_reviewer.OpenAI')
    def test_analyze_diff(self, mock_openai):
        mock_client = mock_openai.return_value
        mock_response = MagicMock()
        mock_response.choices[0].message.content = '{"approved": true, "summary": "Looks good", "issues": []}'
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.analyze_diff(mock_client, "fake diff")
        self.assertEqual(result.get("approved"), True)
        self.assertEqual(result.get("summary"), "Looks good")

if __name__ == '__main__':
    unittest.main()
