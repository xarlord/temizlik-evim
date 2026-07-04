import unittest
from unittest.mock import MagicMock, patch
import os

# Set fake repo env var before importing to trigger lazy loading skip in main()
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def test_check_ci_status_legacy_pending(self):
        # Create mock PR and commit
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_pr.get_commits.return_value = [mock_commit]

        # Mock no modern check runs
        mock_commit.get_check_runs.return_value = []

        # Mock legacy combined status with total_count > 0 and state pending
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = "pending"
        mock_commit.get_combined_status.return_value = mock_status

        status = pr_reviewer.check_ci_status(mock_pr)
        self.assertEqual(status, "pending")

    def test_check_ci_status_legacy_failed(self):
        # Create mock PR and commit
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_pr.get_commits.return_value = [mock_commit]

        # Mock no modern check runs
        mock_commit.get_check_runs.return_value = []

        # Mock legacy combined status with total_count > 0 and state failure
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = "failure"
        mock_commit.get_combined_status.return_value = mock_status

        status = pr_reviewer.check_ci_status(mock_pr)
        self.assertEqual(status, "failed")

    def test_check_ci_status_legacy_success(self):
        # Create mock PR and commit
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_pr.get_commits.return_value = [mock_commit]

        # Mock no modern check runs
        mock_commit.get_check_runs.return_value = []

        # Mock legacy combined status with total_count > 0 and state success
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = "success"
        mock_commit.get_combined_status.return_value = mock_status

        status = pr_reviewer.check_ci_status(mock_pr)
        self.assertEqual(status, "success")

    def test_check_ci_status_modern_failed(self):
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_pr.get_commits.return_value = [mock_commit]

        mock_run = MagicMock()
        mock_run.name = "Tests"
        mock_run.status = "completed"
        mock_run.conclusion = "failure"

        mock_commit.get_check_runs.return_value = [mock_run]

        status = pr_reviewer.check_ci_status(mock_pr)
        self.assertEqual(status, "failed")

if __name__ == '__main__':
    unittest.main()
