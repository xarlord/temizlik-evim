import unittest
from unittest.mock import patch, MagicMock
import os
import sys

# Add the directory to sys.path so we can import the script
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.os.environ.get')
    def test_get_env_vars(self, mock_env_get):
        mock_env_get.side_effect = lambda k: {
            "PAT": "fake_pat",
            "OPENAI_API_KEY": "fake_openai",
            "GITHUB_REPOSITORY": "fake_owner/fake_repo"
        }.get(k)

        pat, openai_key, repo_name = pr_reviewer.get_env_vars()
        self.assertEqual(pat, "fake_pat")
        self.assertEqual(openai_key, "fake_openai")
        self.assertEqual(repo_name, "fake_owner/fake_repo")

    @patch('pr_reviewer.get_env_vars')
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    def test_process_prs_no_prs(self, mock_openai_class, mock_github_class, mock_get_env_vars):
        mock_get_env_vars.return_value = ("fake_pat", "fake_openai", "fake_owner/fake_repo")

        mock_github = MagicMock()
        mock_github_class.return_value = mock_github

        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo

        # Return empty list of PRs
        mock_repo.get_pulls.return_value = []

        pr_reviewer.process_prs()

        mock_repo.get_pulls.assert_called_once_with(state='open', sort='created', direction='asc', base='main')

    @patch('pr_reviewer.get_env_vars')
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.requests.get')
    def test_process_prs_draft(self, mock_requests_get, mock_openai_class, mock_github_class, mock_get_env_vars):
         mock_get_env_vars.return_value = ("fake_pat", "fake_openai", "fake_owner/fake_repo")

         mock_github = MagicMock()
         mock_github_class.return_value = mock_github
         mock_repo = MagicMock()
         mock_github.get_repo.return_value = mock_repo

         mock_pr = MagicMock()
         mock_pr.number = 1
         mock_pr.draft = True

         mock_repo.get_pulls.return_value = [mock_pr]

         pr_reviewer.process_prs()

         mock_pr.get_commits.assert_not_called()

if __name__ == '__main__':
    unittest.main()
