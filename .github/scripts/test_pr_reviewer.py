import unittest
from unittest.mock import MagicMock, patch
import os
import sys

# Setup environment variables before importing pr_reviewer
os.environ["PAT"] = "fake_pat"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def test_get_prs_to_review(self):
        repo_mock = MagicMock()

        pr1 = MagicMock()
        pr1.draft = False
        pr1.get_labels.return_value = []

        pr2 = MagicMock()
        pr2.draft = True # Should be skipped

        pr3 = MagicMock()
        pr3.draft = False
        label_mock = MagicMock()
        label_mock.name = "wip"
        pr3.get_labels.return_value = [label_mock] # Should be skipped

        pr4 = MagicMock()
        pr4.draft = False
        label_mock2 = MagicMock()
        label_mock2.name = "DO-NOT-MERGE"
        pr4.get_labels.return_value = [label_mock2] # Should be skipped

        repo_mock.get_pulls.return_value = [pr1, pr2, pr3, pr4]

        prs = pr_reviewer.get_prs_to_review(repo_mock)

        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0], pr1)

    def test_check_ci_status_all_success(self):
        repo_mock = MagicMock()
        pr_mock = MagicMock()
        pr_mock.head.sha = "fake_sha"

        commit_mock = MagicMock()
        repo_mock.get_commit.return_value = commit_mock

        status_mock = MagicMock()
        status_mock.state = "success"
        commit_mock.get_statuses.return_value = [status_mock]

        check_run_mock = MagicMock()
        check_run_mock.name = "Tests"
        check_run_mock.status = "completed"
        check_run_mock.conclusion = "success"

        reviewer_run_mock = MagicMock()
        reviewer_run_mock.name = "Automated PR Reviewer"
        reviewer_run_mock.status = "in_progress"
        reviewer_run_mock.conclusion = None

        commit_mock.get_check_runs.return_value = [check_run_mock, reviewer_run_mock]

        self.assertTrue(pr_reviewer.check_ci_status(repo_mock, pr_mock))

    def test_check_ci_status_pending(self):
        repo_mock = MagicMock()
        pr_mock = MagicMock()
        pr_mock.head.sha = "fake_sha"

        commit_mock = MagicMock()
        repo_mock.get_commit.return_value = commit_mock
        commit_mock.get_statuses.return_value = []

        check_run_mock = MagicMock()
        check_run_mock.name = "Tests"
        check_run_mock.status = "in_progress"
        check_run_mock.conclusion = None

        commit_mock.get_check_runs.return_value = [check_run_mock]

        self.assertFalse(pr_reviewer.check_ci_status(repo_mock, pr_mock))

    def test_check_scope_limit_too_many_files(self):
        pr_mock = MagicMock()
        files_mock = MagicMock()
        files_mock.totalCount = 31
        pr_mock.get_files.return_value = files_mock

        is_large, msg = pr_reviewer.check_scope_limit(pr_mock)
        self.assertTrue(is_large)
        self.assertIn("more than 30 files", msg)

    def test_check_scope_limit_core_infrastructure(self):
        pr_mock = MagicMock()
        files_mock = MagicMock()
        files_mock.totalCount = 2

        f1 = MagicMock()
        f1.filename = "src/main.py"
        f2 = MagicMock()
        f2.filename = "Dockerfile"

        # We need to make the MagicMock iterable
        files_mock.__iter__.return_value = [f1, f2]

        pr_mock.get_files.return_value = files_mock

        is_large, msg = pr_reviewer.check_scope_limit(pr_mock)
        self.assertTrue(is_large)
        self.assertIn("core infrastructure", msg)

    @patch('pr_reviewer.openai_client')
    def test_review_code_pass(self, mock_openai):
        pr_mock = MagicMock()
        file_mock = MagicMock()
        file_mock.filename = "test.py"
        file_mock.patch = "+ print('hello')"

        files_mock = MagicMock()
        files_mock.__iter__.return_value = [file_mock]
        pr_mock.get_files.return_value = files_mock

        mock_response = MagicMock()
        mock_response.choices[0].message.content = "PASS\n---\n* Added hello world print"
        mock_openai.chat.completions.create.return_value = mock_response

        passed, feedback = pr_reviewer.review_code(pr_mock)

        self.assertTrue(passed)
        self.assertEqual(feedback, "* Added hello world print")

    @patch('pr_reviewer.openai_client')
    def test_review_code_fail(self, mock_openai):
        pr_mock = MagicMock()
        file_mock = MagicMock()
        file_mock.filename = "test.py"
        file_mock.patch = "+ api_key = '12345'"

        files_mock = MagicMock()
        files_mock.__iter__.return_value = [file_mock]
        pr_mock.get_files.return_value = files_mock

        mock_response = MagicMock()
        mock_response.choices[0].message.content = "FAIL\n---\nFound hardcoded API key in test.py"
        mock_openai.chat.completions.create.return_value = mock_response

        passed, feedback = pr_reviewer.review_code(pr_mock)

        self.assertFalse(passed)
        self.assertEqual(feedback, "Found hardcoded API key in test.py")

if __name__ == '__main__':
    unittest.main()
