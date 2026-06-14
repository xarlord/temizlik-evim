import unittest
from unittest.mock import patch, MagicMock
import os
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch.dict(os.environ, {"PAT": "fake_pat", "GITHUB_REPOSITORY": "fake_owner/fake_repo"})
    @patch('pr_reviewer.Github')
    def test_get_github_repo_success(self, MockGithub):
        mock_g = MagicMock()
        MockGithub.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        repo = pr_reviewer.get_github_repo()

        MockGithub.assert_called_once_with("fake_pat")
        mock_g.get_repo.assert_called_once_with("fake_owner/fake_repo")
        self.assertEqual(repo, mock_repo)

    @patch.dict(os.environ, clear=True)
    def test_get_github_repo_missing_env(self):
        with self.assertRaises(ValueError):
            pr_reviewer.get_github_repo()

    @patch('pr_reviewer.requests.get')
    def test_fetch_pr_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.text = "diff content"
        mock_response.raise_for_status.return_value = None
        mock_get.return_value = mock_response

        diff = pr_reviewer.fetch_pr_diff("http://fake.url", "fake_token")

        mock_get.assert_called_once_with("http://fake.url", headers={
            "Authorization": "token fake_token",
            "Accept": "application/vnd.github.v3.diff"
        })
        self.assertEqual(diff, "diff content")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fake_key"})
    @patch('pr_reviewer.OpenAI')
    def test_review_code_with_openai_pass(self, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content='{"passed": true, "summary": "Looks good", "issues": ""}'))]
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.review_code_with_openai("fake diff")

        mock_client.chat.completions.create.assert_called_once()
        self.assertTrue(result["passed"])
        self.assertEqual(result["summary"], "Looks good")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fake_key"})
    @patch('pr_reviewer.OpenAI')
    def test_review_code_with_openai_fail(self, MockOpenAI):
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content='{"passed": false, "summary": "Found issues", "issues": "Line 1: secret leak"}'))]
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.review_code_with_openai("fake diff")

        mock_client.chat.completions.create.assert_called_once()
        self.assertFalse(result["passed"])
        self.assertEqual(result["issues"], "Line 1: secret leak")

if __name__ == '__main__':
    unittest.main()
