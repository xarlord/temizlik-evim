import unittest
from unittest.mock import patch, MagicMock
import os
import sys

# Add directory to sys.path to easily import pr_reviewer
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from pr_reviewer import (
    check_ci_status,
    has_posted_comment,
    check_infrastructure_or_large_scope,
    process_queue,
    APPROVAL_MSG,
    CONFLICT_MSG,
    LARGE_SCOPE_MSG,
    CI_BLOCK_MSG
)

class TestPRReviewer(unittest.TestCase):
    def setUp(self):
        os.environ['PAT'] = 'fake_token'
        os.environ['GITHUB_REPOSITORY'] = 'fake_owner/fake_repo'
        os.environ['OPENAI_API_KEY'] = 'fake_openai_key'

    def tearDown(self):
        del os.environ['PAT']
        del os.environ['GITHUB_REPOSITORY']
        del os.environ['OPENAI_API_KEY']

    def test_check_ci_status_success(self):
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_pr.get_commits().reversed = [mock_commit]

        mock_check = MagicMock()
        mock_check.name = 'test_suite'
        mock_check.status = 'completed'
        mock_check.conclusion = 'success'
        mock_commit.get_check_runs.return_value = [mock_check]

        mock_combined_status = MagicMock()
        mock_combined_status.state = 'success'
        mock_commit.get_combined_status.return_value = mock_combined_status

        self.assertTrue(check_ci_status(mock_pr))

    def test_check_ci_status_pending(self):
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_pr.get_commits().reversed = [mock_commit]

        mock_check = MagicMock()
        mock_check.name = 'test_suite'
        mock_check.status = 'in_progress'
        mock_commit.get_check_runs.return_value = [mock_check]

        self.assertFalse(check_ci_status(mock_pr))

    def test_check_ci_status_ignore_self(self):
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_pr.get_commits().reversed = [mock_commit]

        mock_check = MagicMock()
        mock_check.name = 'Automated PR Reviewer'
        mock_check.status = 'in_progress'
        mock_commit.get_check_runs.return_value = [mock_check]

        mock_combined_status = MagicMock()
        mock_combined_status.state = 'success'
        mock_commit.get_combined_status.return_value = mock_combined_status

        self.assertTrue(check_ci_status(mock_pr))

    def test_has_posted_comment(self):
        mock_pr = MagicMock()
        mock_comment1 = MagicMock()
        mock_comment1.body = "Some comment"
        mock_comment2 = MagicMock()
        mock_comment2.body = CI_BLOCK_MSG

        mock_pr.get_issue_comments.return_value = [mock_comment1, mock_comment2]

        self.assertTrue(has_posted_comment(mock_pr, 'Merge blocked: CI/CD pipeline must pass completely'))
        self.assertFalse(has_posted_comment(mock_pr, 'Merge conflict detected'))

    def test_check_infrastructure_or_large_scope_file_count(self):
        mock_pr = MagicMock()
        mock_pr.get_files.return_value = [MagicMock()] * 31
        self.assertTrue(check_infrastructure_or_large_scope(mock_pr))

    def test_check_infrastructure_or_large_scope_infra_files(self):
        mock_pr = MagicMock()
        mock_file = MagicMock()
        mock_file.filename = 'Dockerfile'
        mock_pr.get_files.return_value = [mock_file]
        self.assertTrue(check_infrastructure_or_large_scope(mock_pr))

        mock_file.filename = '.github/workflows/test.yml'
        self.assertTrue(check_infrastructure_or_large_scope(mock_pr))

        mock_file.filename = 'db_schema.sql'
        self.assertTrue(check_infrastructure_or_large_scope(mock_pr))

    def test_check_infrastructure_or_large_scope_normal(self):
        mock_pr = MagicMock()
        mock_file = MagicMock()
        mock_file.filename = 'src/main.py'
        mock_pr.get_files.return_value = [mock_file]
        self.assertFalse(check_infrastructure_or_large_scope(mock_pr))

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.get_diff')
    @patch('pr_reviewer.review_code_with_openai')
    def test_process_queue_success_and_restart(self, mock_review, mock_get_diff, mock_get_repo):
        # We need process_queue to loop twice. First loop merges PR 1, breaks out.
        # Second loop processes PR 2. Third loop no PRs.

        mock_repo = MagicMock()
        mock_repo.full_name = 'fake_owner/fake_repo'
        mock_get_repo.return_value = mock_repo

        mock_pr1 = MagicMock()
        mock_pr1.number = 1
        mock_pr1.draft = False
        mock_pr1.get_labels.return_value = []
        mock_pr1.mergeable = True
        mock_pr1.head.repo.full_name = 'fake_owner/fake_repo'
        mock_pr1.head.ref = 'feature-1'
        mock_pr1.get_commits().reversed = [MagicMock()]
        mock_pr1.get_commits().reversed[0].get_check_runs.return_value = []
        mock_combined_status1 = MagicMock()
        mock_combined_status1.state = 'success'
        mock_pr1.get_commits().reversed[0].get_combined_status.return_value = mock_combined_status1
        mock_pr1.get_files.return_value = [MagicMock(filename='test.py')]

        mock_pr2 = MagicMock()
        mock_pr2.number = 2
        mock_pr2.draft = False
        mock_pr2.get_labels.return_value = []
        mock_pr2.mergeable = True
        mock_pr2.head.repo.full_name = 'fake_owner/fake_repo'
        mock_pr2.head.ref = 'feature-2'
        mock_pr2.get_commits().reversed = [MagicMock()]
        mock_pr2.get_commits().reversed[0].get_check_runs.return_value = []
        mock_combined_status2 = MagicMock()
        mock_combined_status2.state = 'success'
        mock_pr2.get_commits().reversed[0].get_combined_status.return_value = mock_combined_status2
        mock_pr2.get_files.return_value = [MagicMock(filename='test2.py')]

        # mock_repo.get_pulls returns different lists on each call to simulate queue state changing after merge
        mock_repo.get_pulls.side_effect = [
            [mock_pr1, mock_pr2],
            [mock_pr2],
            []
        ]

        mock_get_diff.return_value = "fake diff"

        # Both reviews pass
        mock_review.return_value = {'approved': True, 'comments': 'Looks good!'}

        process_queue()

        self.assertEqual(mock_repo.get_pulls.call_count, 3)
        mock_pr1.merge.assert_called_once_with(merge_method='squash')
        mock_pr2.merge.assert_called_once_with(merge_method='squash')

        # Verify comment includes summary and approval message
        mock_pr1.create_issue_comment.assert_called_once_with(f"Looks good!\n\n{APPROVAL_MSG}")

        # Verify branch deletion
        mock_repo.get_git_ref.assert_any_call('heads/feature-1')
        mock_repo.get_git_ref.assert_any_call('heads/feature-2')

    @patch('pr_reviewer.get_repo')
    def test_process_queue_skip_draft_and_labels(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr1 = MagicMock()
        mock_pr1.number = 1
        mock_pr1.draft = True

        mock_pr2 = MagicMock()
        mock_pr2.number = 2
        mock_pr2.draft = False
        mock_label = MagicMock()
        mock_label.name = 'wip'
        mock_pr2.get_labels.return_value = [mock_label]

        mock_repo.get_pulls.return_value = [mock_pr1, mock_pr2]

        process_queue()

        # Neither should have comments or labels added or be merged
        mock_pr1.create_issue_comment.assert_not_called()
        mock_pr2.create_issue_comment.assert_not_called()

    @patch('pr_reviewer.get_repo')
    def test_process_queue_conflict(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr1 = MagicMock()
        mock_pr1.number = 1
        mock_pr1.draft = False
        mock_pr1.get_labels.return_value = []
        mock_pr1.mergeable = False
        mock_pr1.get_issue_comments.return_value = []

        mock_repo.get_pulls.return_value = [mock_pr1]

        process_queue()

        mock_pr1.create_issue_comment.assert_called_once_with(CONFLICT_MSG)
        mock_pr1.add_to_labels.assert_called_once_with('needs-human-review')

    @patch('pr_reviewer.get_repo')
    def test_process_queue_ci_block(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr1 = MagicMock()
        mock_pr1.number = 1
        mock_pr1.draft = False
        mock_pr1.get_labels.return_value = []
        mock_pr1.mergeable = True
        mock_pr1.get_issue_comments.return_value = []

        # Make CI fail
        mock_commit = MagicMock()
        mock_pr1.get_commits().reversed = [mock_commit]
        mock_combined_status = MagicMock()
        mock_combined_status.state = 'failure'
        mock_commit.get_combined_status.return_value = mock_combined_status
        mock_commit.get_check_runs.return_value = []

        # Mock check_infrastructure_or_large_scope to return False
        mock_pr1.get_files.return_value = [MagicMock(filename='test.py')]

        mock_repo.get_pulls.return_value = [mock_pr1]

        process_queue()

        mock_pr1.create_issue_comment.assert_called_once_with(CI_BLOCK_MSG)
        mock_pr1.add_to_labels.assert_called_once_with('needs-human-review')

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.get_diff')
    @patch('pr_reviewer.review_code_with_openai')
    def test_process_queue_review_rejection(self, mock_review, mock_get_diff, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr1 = MagicMock()
        mock_pr1.number = 1
        mock_pr1.draft = False
        mock_pr1.get_labels.return_value = []
        mock_pr1.mergeable = True
        mock_pr1.get_files.return_value = [MagicMock(filename='test.py')]
        mock_pr1.get_commits().reversed = [MagicMock()]
        mock_pr1.get_commits().reversed[0].get_check_runs.return_value = []
        mock_combined_status = MagicMock()
        mock_combined_status.state = 'success'
        mock_pr1.get_commits().reversed[0].get_combined_status.return_value = mock_combined_status

        mock_repo.get_pulls.return_value = [mock_pr1]

        mock_get_diff.return_value = "fake diff"
        mock_review.return_value = {'approved': False, 'comments': 'Code is insecure.'}

        process_queue()

        mock_pr1.create_issue_comment.assert_called_once_with('Code is insecure.')
        mock_pr1.add_to_labels.assert_called_once_with('changes-requested')
        mock_pr1.merge.assert_not_called()

if __name__ == '__main__':
    unittest.main()
