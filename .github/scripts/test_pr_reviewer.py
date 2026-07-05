import unittest
from unittest.mock import MagicMock, patch
import json
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        self.mock_repo = MagicMock()
        self.mock_pr = MagicMock()
        self.mock_repo.default_branch = "main"
        self.mock_pr.base.ref = "main"
        self.mock_pr.draft = False
        self.mock_pr.get_labels.return_value = []
        self.mock_pr.mergeable_state = "clean"
        self.mock_pr.mergeable = True
        self.mock_commit = MagicMock()
        self.mock_pr.get_commits.return_value = [self.mock_commit]
        self.mock_pr.get_files.return_value = []

    def test_ci_status_pending(self):
        self.mock_commit.get_check_runs.return_value = []
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = "pending"
        self.mock_commit.get_combined_status.return_value = mock_status

        status = pr_reviewer.check_ci_status(self.mock_pr)
        self.assertEqual(status, "pending")

    def test_ci_status_failed(self):
        self.mock_commit.get_check_runs.return_value = []
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = "failure"
        self.mock_commit.get_combined_status.return_value = mock_status

        status = pr_reviewer.check_ci_status(self.mock_pr)
        self.assertEqual(status, "failed")

    def test_ci_status_success(self):
        self.mock_commit.get_check_runs.return_value = []
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = "success"
        self.mock_commit.get_combined_status.return_value = mock_status

        status = pr_reviewer.check_ci_status(self.mock_pr)
        self.assertEqual(status, "success")

    def test_ci_status_skipped_check_run(self):
        mock_run = MagicMock()
        mock_run.name = "tests"
        mock_run.status = "completed"
        mock_run.conclusion = "skipped"
        self.mock_commit.get_check_runs.return_value = [mock_run]

        status = pr_reviewer.check_ci_status(self.mock_pr)
        self.assertEqual(status, "skipped")

    def test_infrastructure_change_dockerfile(self):
        mock_file = MagicMock()
        mock_file.filename = "Dockerfile"
        self.mock_pr.get_files.return_value = [mock_file]

        self.assertTrue(pr_reviewer.check_infrastructure_or_large_changes(self.mock_pr))

    def test_infrastructure_change_large_scope(self):
        self.mock_pr.get_files.return_value = [MagicMock()] * 31
        self.assertTrue(pr_reviewer.check_infrastructure_or_large_changes(self.mock_pr))

    @patch('pr_reviewer.get_repo')
    def test_ignore_wip_label(self, mock_get_repo):
        mock_get_repo.return_value = self.mock_repo
        self.mock_repo.get_pulls.return_value = [self.mock_pr]

        mock_label = MagicMock()
        mock_label.name = "wip"
        self.mock_pr.get_labels.return_value = [mock_label]

        pr_reviewer.process_prs()
        self.mock_pr.create_issue_comment.assert_not_called()

if __name__ == '__main__':
    unittest.main()
