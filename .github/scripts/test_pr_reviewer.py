import unittest
from unittest.mock import MagicMock, patch
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def test_is_large_scope_files_count(self):
        pr_mock = MagicMock()
        pr_mock.changed_files = 31
        self.assertTrue(pr_reviewer.is_large_scope(pr_mock))

    def test_is_large_scope_infra_files(self):
        pr_mock = MagicMock()
        pr_mock.changed_files = 5
        file_mock = MagicMock()
        file_mock.filename = ".github/workflows/test.yml"
        pr_mock.get_files.return_value = [file_mock]
        self.assertTrue(pr_reviewer.is_large_scope(pr_mock))

    def test_is_large_scope_false(self):
        pr_mock = MagicMock()
        pr_mock.changed_files = 5
        file_mock = MagicMock()
        file_mock.filename = "src/main.py"
        pr_mock.get_files.return_value = [file_mock]
        self.assertFalse(pr_reviewer.is_large_scope(pr_mock))

    def test_check_ci_status_success(self):
        repo_mock = MagicMock()
        pr_mock = MagicMock()
        pr_mock.head.sha = "123"
        commit_mock = MagicMock()
        repo_mock.get_commit.return_value = commit_mock

        status_mock = MagicMock()
        status_mock.context = "ci/test"
        status_mock.state = "success"
        commit_mock.get_statuses.return_value = [status_mock]

        run_mock = MagicMock()
        run_mock.name = "build"
        run_mock.status = "completed"
        run_mock.conclusion = "success"
        commit_mock.get_check_runs.return_value = [run_mock]

        self.assertTrue(pr_reviewer.check_ci_status(repo_mock, pr_mock))

    def test_check_ci_status_pending(self):
        repo_mock = MagicMock()
        pr_mock = MagicMock()
        pr_mock.head.sha = "123"
        commit_mock = MagicMock()
        repo_mock.get_commit.return_value = commit_mock

        status_mock = MagicMock()
        status_mock.context = "ci/test"
        status_mock.state = "pending"
        commit_mock.get_statuses.return_value = [status_mock]

        commit_mock.get_check_runs.return_value = []

        self.assertFalse(pr_reviewer.check_ci_status(repo_mock, pr_mock))

    def test_check_ci_status_ignore_reviewer(self):
        repo_mock = MagicMock()
        pr_mock = MagicMock()
        pr_mock.head.sha = "123"
        commit_mock = MagicMock()
        repo_mock.get_commit.return_value = commit_mock

        status_mock = MagicMock()
        status_mock.context = "Automated PR Reviewer"
        status_mock.state = "pending"
        commit_mock.get_statuses.return_value = [status_mock]

        commit_mock.get_check_runs.return_value = []

        self.assertTrue(pr_reviewer.check_ci_status(repo_mock, pr_mock))

if __name__ == '__main__':
    unittest.main()
