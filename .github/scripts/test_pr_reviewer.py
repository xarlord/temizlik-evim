import unittest
from unittest.mock import MagicMock, patch
import os
import json

# Set environment variables for testing before importing to avoid real API calls
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
os.environ["GITHUB_TOKEN"] = "fake_token"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"

import pr_reviewer

class TestPRReviewerSetup(unittest.TestCase):
    def setUp(self):
        self.repo = MagicMock()
        self.repo.full_name = "fake_owner/fake_repo"
        self.repo.default_branch = "main"

    def test_get_repo_lazy_load(self):
        with patch('pr_reviewer.Github') as MockGithub:
            mock_github_instance = MockGithub.return_value
            mock_github_instance.get_repo.return_value = self.repo

            repo = pr_reviewer.get_repo()

            MockGithub.assert_called_once_with("fake_token")
            mock_github_instance.get_repo.assert_called_once_with("fake_owner/fake_repo")
            self.assertEqual(repo, self.repo)

class TestPRReviewerCI(unittest.TestCase):
    def setUp(self):
        self.pr = MagicMock()
        self.commit = MagicMock()
        self.pr.get_commits.return_value = [self.commit]

    def test_ci_passing_with_success(self):
        # Setup modern check runs
        check1 = MagicMock()
        check1.name = "Tests"
        check1.status = "completed"
        check1.conclusion = "success"

        # Ensure reviewer check is ignored
        check2 = MagicMock()
        check2.name = "Automated PR Reviewer"
        check2.status = "in_progress"

        self.commit.get_check_runs.return_value = [check1, check2]

        # Setup legacy status check
        status = MagicMock()
        status.total_count = 1
        status.state = "success"
        self.commit.get_combined_status.return_value = status

        passed, msg = pr_reviewer.is_ci_passing(self.pr)
        self.assertTrue(passed)
        self.assertEqual(msg, "Success")

    def test_ci_passing_with_pending(self):
        # Setup modern check runs
        check1 = MagicMock()
        check1.name = "Tests"
        check1.status = "in_progress"
        self.commit.get_check_runs.return_value = [check1]

        status = MagicMock()
        status.total_count = 1
        status.state = "pending"
        self.commit.get_combined_status.return_value = status

        passed, msg = pr_reviewer.is_ci_passing(self.pr)
        self.assertFalse(passed)
        self.assertEqual(msg, "Pending")

    def test_ci_passing_with_failure(self):
        self.commit.get_check_runs.return_value = []

        status = MagicMock()
        status.total_count = 1
        status.state = "failure"
        self.commit.get_combined_status.return_value = status

        passed, msg = pr_reviewer.is_ci_passing(self.pr)
        self.assertFalse(passed)
        self.assertEqual(msg, "Failed")

    def test_ci_passing_with_skipped(self):
        check1 = MagicMock()
        check1.name = "Tests"
        check1.status = "completed"
        check1.conclusion = "skipped"
        self.commit.get_check_runs.return_value = [check1]

        status = MagicMock()
        status.total_count = 0
        self.commit.get_combined_status.return_value = status

        passed, msg = pr_reviewer.is_ci_passing(self.pr)
        self.assertFalse(passed)
        self.assertEqual(msg, "Failed")

class TestPRReviewerLogic(unittest.TestCase):
    def setUp(self):
        self.repo = MagicMock()
        self.repo.full_name = "fake_owner/fake_repo"

        self.pr1 = MagicMock()
        self.pr1.number = 1
        self.pr1.title = "PR 1"
        self.pr1.mergeable_state = 'clean'
        self.pr1.mergeable = True
        self.pr1.head.repo.full_name = "fake_owner/fake_repo"
        self.pr1.head.ref = "feature-branch"

        self.pr2 = MagicMock()
        self.pr2.number = 2
        self.pr2.title = "PR 2"
        self.pr2.mergeable_state = 'clean'
        self.pr2.mergeable = True

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.get_open_prs')
    @patch('pr_reviewer.is_ci_passing')
    @patch('pr_reviewer.has_large_scope')
    @patch('pr_reviewer.get_pr_diff')
    @patch('pr_reviewer.review_code_with_openai')
    def test_merge_execution_and_loop_break(self, mock_review, mock_diff, mock_scope, mock_ci, mock_get_prs, mock_get_repo):
        mock_get_repo.return_value = self.repo

        # We need to simulate the loop.
        # First pass: returns pr1 and pr2. pr1 gets merged, which should break the inner loop.
        # Second pass: returns only pr2 (as pr1 was merged). pr2 fails review.
        # Third pass: returns empty list.

        mock_get_prs.side_effect = [
            [self.pr1, self.pr2],
            [self.pr2],
            []
        ]

        mock_ci.return_value = (True, "Success")
        mock_scope.return_value = False
        mock_diff.return_value = "fake diff"

        # Review result for pr1 (approve), pr2 (reject)
        mock_review.side_effect = [
            {"approved": True, "summary": "Looks good", "issues": ""},
            {"approved": False, "summary": "Issues found", "issues": "Bad code"}
        ]

        merge_status = MagicMock()
        merge_status.merged = True
        self.pr1.merge.return_value = merge_status

        mock_ref = MagicMock()
        self.repo.get_git_ref.return_value = mock_ref

        pr_reviewer.main()

        # Verify pr1 was merged
        self.pr1.merge.assert_called_once_with(merge_method="squash")

        # Verify branch deletion for pr1
        self.repo.get_git_ref.assert_called_once_with("heads/feature-branch")
        mock_ref.delete.assert_called_once()

        # Verify pr2 was processed in the second loop pass and had issues commented
        self.pr2.create_issue_comment.assert_called()
        self.pr2.add_to_labels.assert_called_with("changes-requested")

        # The review function should have been called twice (once for pr1, once for pr2)
        self.assertEqual(mock_review.call_count, 2)

if __name__ == '__main__':
    unittest.main()
