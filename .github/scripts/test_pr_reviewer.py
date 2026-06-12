import unittest
from unittest.mock import MagicMock, patch
import os
import json

# Import the module to test
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        # Set required environment variables for testing
        os.environ["PAT"] = "fake_pat"
        os.environ["OPENAI_API_KEY"] = "fake_openai_key"
        os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"

    def test_get_env_vars(self):
        token, openai_key, repo_name = pr_reviewer.get_env_vars()
        self.assertEqual(token, "fake_pat")
        self.assertEqual(openai_key, "fake_openai_key")
        self.assertEqual(repo_name, "fake_owner/fake_repo")

    def test_is_infra_change(self):
        self.assertTrue(pr_reviewer.is_infra_change("Dockerfile"))
        self.assertTrue(pr_reviewer.is_infra_change(".github/workflows/deploy.yml"))
        self.assertFalse(pr_reviewer.is_infra_change("src/main.py"))

    @patch('pr_reviewer.requests.get')
    def test_fetch_diff_success(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "fake_diff"
        mock_get.return_value = mock_response

        pr_mock = MagicMock()
        pr_mock.url = "https://api.github.com/repos/fake_owner/fake_repo/pulls/1"

        diff = pr_reviewer.fetch_diff(pr_mock, "fake_pat")
        self.assertEqual(diff, "fake_diff")

        mock_get.assert_called_once()
        args, kwargs = mock_get.call_args
        self.assertEqual(args[0], "https://api.github.com/repos/fake_owner/fake_repo/pulls/1")
        self.assertEqual(kwargs['headers']['Authorization'], "token fake_pat")
        self.assertEqual(kwargs['headers']['Accept'], "application/vnd.github.v3.diff")

    def test_check_ci_status_success(self):
        repo_mock = MagicMock()
        pr_mock = MagicMock()

        commit_mock = MagicMock()
        pr_mock.get_commits.return_value = MagicMock(totalCount=1)
        pr_mock.get_commits.return_value.__getitem__.return_value = commit_mock

        check_run_mock = MagicMock()
        check_run_mock.name = "tests"
        check_run_mock.status = "completed"
        check_run_mock.conclusion = "success"

        commit_mock.get_check_runs.return_value = [check_run_mock]
        commit_mock.get_statuses.return_value = []

        passed, msg = pr_reviewer.check_ci_status(repo_mock, pr_mock)
        self.assertTrue(passed)

    def test_check_ci_status_failure(self):
        repo_mock = MagicMock()
        pr_mock = MagicMock()

        commit_mock = MagicMock()
        pr_mock.get_commits.return_value = MagicMock(totalCount=1)
        pr_mock.get_commits.return_value.__getitem__.return_value = commit_mock

        check_run_mock = MagicMock()
        check_run_mock.name = "tests"
        check_run_mock.status = "completed"
        check_run_mock.conclusion = "failure"

        commit_mock.get_check_runs.return_value = [check_run_mock]
        commit_mock.get_statuses.return_value = []

        passed, msg = pr_reviewer.check_ci_status(repo_mock, pr_mock)
        self.assertFalse(passed)
        self.assertIn("not completely successful", msg)

    @patch('pr_reviewer.analyze_diff_with_openai')
    @patch('pr_reviewer.fetch_diff')
    @patch('pr_reviewer.check_ci_status')
    def test_process_pr_approve_and_merge(self, mock_check_ci, mock_fetch_diff, mock_analyze):
        mock_check_ci.return_value = (True, "CI is green")
        mock_fetch_diff.return_value = "fake_diff"

        mock_analyze.return_value = {
            "approved": True,
            "summary": "Looks good",
            "issues": []
        }

        repo_mock = MagicMock()
        repo_mock.full_name = "fake_owner/fake_repo"

        pr_mock = MagicMock()
        pr_mock.number = 1
        pr_mock.title = "Test PR"
        pr_mock.mergeable = True
        pr_mock.head.repo.full_name = "fake_owner/fake_repo"
        pr_mock.head.ref = "feature-branch"

        # No infra files
        file_mock = MagicMock()
        file_mock.filename = "src/main.py"
        pr_mock.get_files.return_value = [file_mock]

        openai_mock = MagicMock()

        result = pr_reviewer.process_pr(repo_mock, pr_mock, "fake_pat", openai_mock)

        self.assertTrue(result) # Merged successfully
        pr_mock.merge.assert_called_once_with(merge_method="squash")
        repo_mock.get_git_ref.assert_called_once_with("heads/feature-branch")

    @patch('pr_reviewer.analyze_diff_with_openai')
    @patch('pr_reviewer.fetch_diff')
    @patch('pr_reviewer.check_ci_status')
    def test_process_pr_reject(self, mock_check_ci, mock_fetch_diff, mock_analyze):
        mock_check_ci.return_value = (True, "CI is green")
        mock_fetch_diff.return_value = "fake_diff"

        mock_analyze.return_value = {
            "approved": False,
            "summary": "Has issues",
            "issues": [
                {
                    "file": "src/main.py",
                    "line": "10",
                    "description": "Hardcoded secret",
                    "remediation": "Use env var"
                }
            ]
        }

        repo_mock = MagicMock()

        pr_mock = MagicMock()
        pr_mock.number = 1
        pr_mock.mergeable = True

        # No infra files
        file_mock = MagicMock()
        file_mock.filename = "src/main.py"
        pr_mock.get_files.return_value = [file_mock]

        openai_mock = MagicMock()

        result = pr_reviewer.process_pr(repo_mock, pr_mock, "fake_pat", openai_mock)

        self.assertFalse(result) # Did not merge
        pr_mock.merge.assert_not_called()
        pr_mock.create_issue_comment.assert_called()
        pr_mock.add_to_labels.assert_called_with("needs-human-review")

if __name__ == '__main__':
    unittest.main()
