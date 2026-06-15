import unittest
from unittest.mock import patch, MagicMock
import os
import json

# Ensure GITHUB_REPOSITORY is set before importing pr_reviewer
# to avoid failing if someone imports this module.
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
os.environ["GITHUB_TOKEN"] = "fake_token"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.Github')
    def test_get_github_repo(self, MockGithub):
        mock_g = MockGithub.return_value
        repo = pr_reviewer.get_github_repo()
        MockGithub.assert_called_with("fake_token")
        mock_g.get_repo.assert_called_with("fake_owner/fake_repo")

    def test_is_infrastructure_change(self):
        self.assertTrue(pr_reviewer.is_infrastructure_change("Dockerfile"))
        self.assertTrue(pr_reviewer.is_infrastructure_change(".github/workflows/main.yml"))
        self.assertFalse(pr_reviewer.is_infrastructure_change("src/main.py"))

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.text = "fake diff"
        mock_get.return_value = mock_response

        mock_pr = MagicMock()
        mock_pr.url = "http://fake_url"

        diff = pr_reviewer.get_pr_diff(mock_pr)
        self.assertEqual(diff, "fake diff")
        mock_get.assert_called_with("http://fake_url", headers={
            "Authorization": "token fake_token",
            "Accept": "application/vnd.github.v3.diff"
        })

    @patch('pr_reviewer.OpenAI')
    def test_review_pr_with_openai_pass(self, MockOpenAI):
        mock_client = MockOpenAI.return_value
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({
            "pass": True,
            "summary": "Looks good",
            "issues": []
        })
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.review_pr_with_openai("fake diff")
        self.assertTrue(result["pass"])
        self.assertEqual(result["summary"], "Looks good")

    @patch('pr_reviewer.OpenAI')
    def test_review_pr_with_openai_fail(self, MockOpenAI):
        mock_client = MockOpenAI.return_value
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({
            "pass": False,
            "summary": "Issues found",
            "issues": [{"file": "main.py", "line": "10", "comment": "Memory leak"}]
        })
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.review_pr_with_openai("fake diff")
        self.assertFalse(result["pass"])
        self.assertEqual(len(result["issues"]), 1)

    def test_check_ci_status_pass(self):
        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_commit.get_check_runs.return_value = []
        mock_commit.get_statuses.return_value = []

        passed, state = pr_reviewer.check_ci_status(mock_repo, mock_pr)
        self.assertTrue(passed)
        self.assertEqual(state, "Success")

    def test_check_ci_status_fail(self):
        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_run = MagicMock()
        mock_run.name = "test"
        mock_run.status = "completed"
        mock_run.conclusion = "failure"
        mock_commit.get_check_runs.return_value = [mock_run]
        mock_commit.get_statuses.return_value = []

        passed, state = pr_reviewer.check_ci_status(mock_repo, mock_pr)
        self.assertFalse(passed)
        self.assertEqual(state, "Failed")

if __name__ == '__main__':
    unittest.main()
