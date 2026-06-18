import unittest
from unittest.mock import MagicMock, patch
import os
import json

# Set environment variables for testing before importing the script
os.environ["PAT"] = "fake_token"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        self.repo_mock = MagicMock()
        self.pr_mock = MagicMock()
        self.pr_mock.number = 1
        self.pr_mock.title = "Test PR"
        self.pr_mock.url = "https://api.github.com/repos/fake_owner/fake_repo/pulls/1"
        self.pr_mock.base.ref = "main"
        self.repo_mock.default_branch = "main"
        self.pr_mock.draft = False
        self.pr_mock.get_labels.return_value = []
        self.pr_mock.mergeable_state = "clean"

    def test_get_prs_to_review(self):
        self.repo_mock.get_pulls.return_value = [self.pr_mock]

        prs = pr_reviewer.get_prs_to_review(self.repo_mock)
        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0], self.pr_mock)

    def test_ignore_draft(self):
        self.pr_mock.draft = True
        self.repo_mock.get_pulls.return_value = [self.pr_mock]

        prs = pr_reviewer.get_prs_to_review(self.repo_mock)
        self.assertEqual(len(prs), 0)

    def test_ignore_wip_label(self):
        label_mock = MagicMock()
        label_mock.name = "wip"
        self.pr_mock.get_labels.return_value = [label_mock]
        self.repo_mock.get_pulls.return_value = [self.pr_mock]

        prs = pr_reviewer.get_prs_to_review(self.repo_mock)
        self.assertEqual(len(prs), 0)

    @patch('pr_reviewer.check_ci_status')
    @patch('pr_reviewer.check_scope')
    @patch('pr_reviewer.fetch_pr_diff')
    @patch('pr_reviewer.review_code')
    def test_main_loop_approval(self, mock_review_code, mock_fetch_diff, mock_check_scope, mock_check_ci_status):
        mock_check_ci_status.return_value = (True, "success")
        mock_check_scope.return_value = (True, "Scope is acceptable")
        mock_fetch_diff.return_value = "+ print('hello')"
        mock_review_code.return_value = {"approved": True, "summary": "Looks good"}

        self.repo_mock.get_pulls.side_effect = [[self.pr_mock], []]  # Return PR first time, then empty list to break loop
        self.pr_mock.head.repo.full_name = "fake_owner/fake_repo"
        self.repo_mock.full_name = "fake_owner/fake_repo"

        with patch('pr_reviewer.setup_clients') as mock_setup:
            mock_setup.return_value = (MagicMock(), self.repo_mock, MagicMock())
            pr_reviewer.main()

        self.pr_mock.create_issue_comment.assert_called_with("✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\nLooks good")
        self.pr_mock.merge.assert_called_with(merge_method="squash")

    @patch('pr_reviewer.check_ci_status')
    @patch('pr_reviewer.check_scope')
    @patch('pr_reviewer.fetch_pr_diff')
    @patch('pr_reviewer.review_code')
    def test_main_loop_rejection(self, mock_review_code, mock_fetch_diff, mock_check_scope, mock_check_ci_status):
        mock_check_ci_status.return_value = (True, "success")
        mock_check_scope.return_value = (True, "Scope is acceptable")
        mock_fetch_diff.return_value = "+ password = 'password123'"
        mock_review_code.return_value = {
            "approved": False,
            "issues": [
                {"file": "test.py", "line": 1, "description": "Hardcoded password"}
            ]
        }

        self.repo_mock.get_pulls.return_value = [self.pr_mock] # Never merged, so breaks out naturally

        with patch('pr_reviewer.setup_clients') as mock_setup:
            mock_setup.return_value = (MagicMock(), self.repo_mock, MagicMock())
            pr_reviewer.main()

        self.assertTrue(self.pr_mock.create_issue_comment.called)
        self.pr_mock.add_to_labels.assert_called_with("changes-requested")
        self.pr_mock.merge.assert_not_called()

if __name__ == '__main__':
    unittest.main()
