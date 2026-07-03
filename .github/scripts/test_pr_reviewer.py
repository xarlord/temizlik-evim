import unittest
from unittest.mock import MagicMock, patch
import os
import json

# Set fake env vars for tests to prevent actual API calls
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
os.environ["GITHUB_TOKEN"] = "fake_token"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"

from pr_reviewer import (
    check_ci_status,
    is_large_or_infra_change,
    has_bot_comment,
    process_prs
)

class TestPRReviewer(unittest.TestCase):

    def test_check_ci_status_pending(self):
        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "pending"
        mock_status.total_count = 1
        mock_commit.get_combined_status.return_value = mock_status
        mock_commit.get_check_runs.return_value = []

        self.assertEqual(check_ci_status(mock_commit), "pending")

    def test_check_ci_status_failed(self):
        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "failure"
        mock_status.total_count = 1
        mock_commit.get_combined_status.return_value = mock_status
        mock_commit.get_check_runs.return_value = []

        self.assertEqual(check_ci_status(mock_commit), "failed")

    def test_check_ci_status_skipped_check_run(self):
        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "success"
        mock_status.total_count = 1
        mock_commit.get_combined_status.return_value = mock_status

        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "skipped"

        mock_commit.get_check_runs.return_value = [mock_check]

        self.assertEqual(check_ci_status(mock_commit), "failed")

    def test_check_ci_status_success(self):
        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "success"
        mock_status.total_count = 1
        mock_commit.get_combined_status.return_value = mock_status

        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"

        mock_commit.get_check_runs.return_value = [mock_check]

        self.assertEqual(check_ci_status(mock_commit), "success")

    def test_is_large_change(self):
        mock_pr = MagicMock()
        mock_pr.get_files.return_value = [MagicMock() for _ in range(31)]
        self.assertTrue(is_large_or_infra_change(mock_pr))

    def test_is_infra_change(self):
        mock_pr = MagicMock()
        mock_file = MagicMock()
        mock_file.filename = ".github/workflows/deploy.yml"
        mock_pr.get_files.return_value = [mock_file]
        self.assertTrue(is_large_or_infra_change(mock_pr))

    def test_has_bot_comment(self):
        mock_pr = MagicMock()
        mock_comment = MagicMock()
        mock_comment.body = "⚠️ Merge conflict detected."
        mock_pr.get_issue_comments.return_value = [mock_comment]

        self.assertTrue(has_bot_comment(mock_pr, "Merge conflict detected."))
        self.assertFalse(has_bot_comment(mock_pr, "Review Passed"))

    @patch("pr_reviewer.get_repo")
    @patch("pr_reviewer.fetch_pr_diff")
    @patch("pr_reviewer.evaluate_diff_with_openai")
    def test_process_prs_merge_success(self, mock_evaluate, mock_fetch_diff, mock_get_repo):
        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.mergeable_state = "clean"
        mock_pr.mergeable = True
        mock_pr.get_files.return_value = [MagicMock(filename="src/main.py")]

        # CI Success
        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "success"
        mock_status.total_count = 1
        mock_commit.get_combined_status.return_value = mock_status
        mock_commit.get_check_runs.return_value = []
        mock_repo.get_commit.return_value = mock_commit

        # Open PRs
        mock_repo.get_pulls.side_effect = [[mock_pr], []] # Returns PR first loop, empty second loop
        mock_get_repo.return_value = mock_repo

        mock_fetch_diff.return_value = "fake diff"
        mock_evaluate.return_value = {"passed": True, "summary": "Great changes."}

        # Run
        process_prs()

        # Assertions
        mock_pr.merge.assert_called_once_with(merge_method="squash")
        mock_pr.create_issue_comment.assert_called_once()
        self.assertIn("✅ Autonomous Review Passed", mock_pr.create_issue_comment.call_args[0][0])

if __name__ == "__main__":
    unittest.main()
