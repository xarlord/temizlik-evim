import unittest
from unittest.mock import MagicMock, patch
import json
import os

# We need to set env vars before importing pr_reviewer
os.environ["GITHUB_TOKEN"] = "fake_token"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        self.mock_repo = MagicMock()

    def test_filter_prs(self):
        pr1 = MagicMock()
        pr1.draft = False
        label1 = MagicMock()
        label1.name = 'bug'
        pr1.get_labels.return_value = [label1]

        pr2 = MagicMock()
        pr2.draft = True

        pr3 = MagicMock()
        pr3.draft = False
        label3 = MagicMock()
        label3.name = 'wip'
        pr3.get_labels.return_value = [label3]

        self.mock_repo.get_pulls.return_value = [pr1, pr2, pr3]

        filtered = pr_reviewer.filter_prs(self.mock_repo)

        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0], pr1)
        self.mock_repo.get_pulls.assert_called_once_with(state='open', sort='created', direction='asc', base='main')

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.text = "diff content"
        mock_get.return_value = mock_response

        pr = MagicMock()
        pr.url = "http://fake_url"

        diff = pr_reviewer.get_pr_diff(pr)
        self.assertEqual(diff, "diff content")
        mock_get.assert_called_once()
        headers_passed = mock_get.call_args[1]['headers']
        self.assertEqual(headers_passed['Accept'], 'application/vnd.github.v3.diff')
        self.assertEqual(headers_passed['Authorization'], 'token fake_token')

    def test_check_ci_status_success(self):
        pr = MagicMock()
        commit = MagicMock()

        status = MagicMock()
        status.context = 'tests'
        status.state = 'success'
        commit.get_statuses.return_value = [status]

        check_run = MagicMock()
        check_run.name = 'lint'
        check_run.status = 'completed'
        check_run.conclusion = 'success'
        commit.get_check_runs.return_value = [check_run]

        pr.get_commits.return_value = [commit]

        self.assertEqual(pr_reviewer.check_ci_status(pr), 'SUCCESS')

    def test_check_ci_status_pending(self):
        pr = MagicMock()
        commit = MagicMock()

        status = MagicMock()
        status.context = 'tests'
        status.state = 'pending'
        commit.get_statuses.return_value = [status]
        commit.get_check_runs.return_value = []

        pr.get_commits.return_value = [commit]

        self.assertEqual(pr_reviewer.check_ci_status(pr), 'PENDING')

    def test_check_ci_status_failed(self):
        pr = MagicMock()
        commit = MagicMock()

        status = MagicMock()
        status.context = 'tests'
        status.state = 'success'
        commit.get_statuses.return_value = [status]

        check_run = MagicMock()
        check_run.name = 'lint'
        check_run.status = 'completed'
        check_run.conclusion = 'failure'
        commit.get_check_runs.return_value = [check_run]

        pr.get_commits.return_value = [commit]

        self.assertEqual(pr_reviewer.check_ci_status(pr), 'FAILED')

    @patch('pr_reviewer.OpenAI')
    def test_analyze_diff_with_openai_approved(self, mock_openai_class):
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({
            "status": "APPROVED",
            "summary": "Looks good.",
            "issues": []
        })
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.analyze_diff_with_openai("some diff")
        self.assertEqual(result['status'], 'APPROVED')
        self.assertEqual(result['summary'], 'Looks good.')

    @patch('pr_reviewer.OpenAI')
    def test_analyze_diff_with_openai_rejected(self, mock_openai_class):
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({
            "status": "REJECTED",
            "summary": "Issues found.",
            "issues": [
                {"file": "test.py", "line": 10, "description": "Hardcoded secret"}
            ]
        })
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.analyze_diff_with_openai("some diff")
        self.assertEqual(result['status'], 'REJECTED')
        self.assertEqual(len(result['issues']), 1)

if __name__ == '__main__':
    unittest.main()
