import unittest
from unittest.mock import patch, MagicMock
import os
from github import GithubException
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        # Set fake environment variables
        os.environ["GITHUB_TOKEN"] = "fake_token"
        os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
        os.environ["OPENAI_API_KEY"] = "fake_openai_key"

    @patch('pr_reviewer.Github')
    def test_get_repo(self, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g

        pr_reviewer.get_repo()

        mock_github.assert_called_once_with("fake_token")
        mock_g.get_repo.assert_called_once_with("fake_owner/fake_repo")

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.check_ci_status')
    @patch('pr_reviewer.check_infrastructure_changes')
    @patch('pr_reviewer.get_pr_diff')
    @patch('pr_reviewer.review_code_with_openai')
    def test_process_prs_approval_and_branch_deletion(self, mock_review, mock_diff, mock_infra, mock_ci, mock_get_repo):
        # Mock repository and PRs
        mock_repo = MagicMock()
        mock_repo.full_name = "fake_owner/fake_repo"
        mock_get_repo.return_value = mock_repo

        mock_pr1 = MagicMock()
        mock_pr1.number = 1
        mock_pr1.draft = False
        mock_pr1.labels = []
        mock_pr1.mergeable_state = "clean"
        mock_pr1.head.repo.full_name = "fake_owner/fake_repo"
        mock_pr1.head.ref = "feature-branch"

        mock_pr2 = MagicMock()
        mock_pr2.number = 2
        mock_pr2.draft = False
        mock_pr2.labels = []
        mock_pr2.mergeable_state = "clean"
        mock_pr2.head.repo.full_name = "fake_owner/fake_repo"
        mock_pr2.head.ref = "feature-branch-2"

        # First time get_pulls is called, return [pr1, pr2]
        # Second time (after PR1 is merged), return [pr2]
        # Third time (after PR2 is processed but not merged), return [pr2]
        mock_repo.get_pulls.side_effect = [
            [mock_pr1, mock_pr2],
            [mock_pr2],
            [mock_pr2]
        ]

        mock_ci.return_value = "success"
        mock_infra.return_value = False
        mock_diff.return_value = "fake diff"

        # PR1 passes, PR2 fails
        mock_review.side_effect = [
            {"approved": True, "summary": "Looks good"},
            {"approved": False, "comments": [{"file": "f1", "line": 1, "message": "bad"}]}
        ]

        mock_ref = MagicMock()
        mock_repo.get_git_ref.return_value = mock_ref

        pr_reviewer.process_prs()

        # PR1 assertions
        mock_pr1.create_issue_comment.assert_called_once_with(
            "✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\nLooks good"
        )
        mock_pr1.merge.assert_called_once_with(merge_method='squash')
        mock_repo.get_git_ref.assert_called_with("heads/feature-branch")
        mock_ref.delete.assert_called_once()

        # PR2 assertions
        mock_pr2.create_issue_comment.assert_called_once()
        mock_pr2.add_to_labels.assert_called_once_with("changes-requested")

        # Check that get_pulls was called to refetch queue
        self.assertEqual(mock_repo.get_pulls.call_count, 2)

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.check_ci_status')
    @patch('pr_reviewer.check_infrastructure_changes')
    def test_process_prs_infrastructure_change(self, mock_infra, mock_ci, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.mergeable_state = "clean"
        mock_pr.get_issue_comments.return_value = []

        mock_repo.get_pulls.return_value = [mock_pr]

        mock_ci.return_value = "success"
        mock_infra.return_value = True

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_once_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.check_ci_status')
    def test_process_prs_ci_failure(self, mock_ci, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.mergeable_state = "clean"
        mock_pr.get_issue_comments.return_value = []

        mock_repo.get_pulls.return_value = [mock_pr]

        mock_ci.return_value = "failed"

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_once_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")

    @patch('pr_reviewer.get_repo')
    def test_process_prs_merge_conflict(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.mergeable_state = "dirty"
        mock_pr.get_issue_comments.return_value = []

        mock_repo.get_pulls.return_value = [mock_pr]

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_once_with("⚠️ Merge conflict detected. Please rebase with main.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.check_ci_status')
    @patch('pr_reviewer.check_infrastructure_changes')
    @patch('pr_reviewer.get_pr_diff')
    @patch('pr_reviewer.review_code_with_openai')
    def test_process_prs_branch_deletion_failure_caught(self, mock_review, mock_diff, mock_infra, mock_ci, mock_get_repo):
        mock_repo = MagicMock()
        mock_repo.full_name = "fake_owner/fake_repo"
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.mergeable_state = "clean"
        mock_pr.head.repo.full_name = "fake_owner/fake_repo"
        mock_pr.head.ref = "feature-branch"

        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        mock_ci.return_value = "success"
        mock_infra.return_value = False
        mock_review.return_value = {"approved": True, "summary": "Looks good"}

        mock_ref = MagicMock()
        mock_ref.delete.side_effect = GithubException(404, {"message": "Not Found"}, headers={})
        mock_repo.get_git_ref.return_value = mock_ref

        # Should not raise exception
        pr_reviewer.process_prs()

        mock_ref.delete.assert_called_once()
        self.assertEqual(mock_repo.get_pulls.call_count, 2)


if __name__ == '__main__':
    unittest.main()
