import unittest
from unittest.mock import patch, MagicMock
import os
import json

# Set environment variables for testing before importing the script
os.environ['GITHUB_TOKEN'] = 'fake_token'
os.environ['GITHUB_REPOSITORY'] = 'fake_owner/fake_repo'
os.environ['OPENAI_API_KEY'] = 'fake_openai_key'

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.Github')
    def test_get_repo(self, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g
        repo = pr_reviewer.get_repo()
        mock_g.get_repo.assert_called_with('fake_owner/fake_repo')
        self.assertEqual(repo, mock_g.get_repo.return_value)

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.text = 'fake_diff_text'
        mock_get.return_value = mock_response
        diff = pr_reviewer.get_pr_diff('fake_url', 'fake_token')
        mock_get.assert_called_once()
        self.assertEqual(diff, 'fake_diff_text')

    @patch('pr_reviewer.OpenAI')
    def test_review_code_with_openai_approved(self, mock_openai_class):
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client
        mock_client.api_key = 'fake_key'

        mock_response = MagicMock()
        mock_message = MagicMock()
        expected_result = {"approved": True, "summary": "Looks good", "issues": []}
        mock_message.content = json.dumps(expected_result)
        mock_response.choices = [MagicMock(message=mock_message)]
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.review_code_with_openai('fake_diff')
        self.assertEqual(result, expected_result)

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.get_pr_diff')
    @patch('pr_reviewer.review_code_with_openai')
    def test_process_prs_approved_and_merged(self, mock_review, mock_get_diff, mock_get_repo):
        mock_repo = MagicMock()
        mock_repo.full_name = 'fake_owner/fake_repo'
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.number = 1
        mock_pr.get_labels.return_value = []
        mock_pr.mergeable = True

        # Scope limit mock
        mock_file = MagicMock()
        mock_file.filename = 'app.py'
        mock_pr.get_files.return_value = [mock_file]

        # CI mock
        mock_commit = MagicMock()
        mock_check_run = MagicMock()
        mock_check_run.name = 'Tests'
        mock_check_run.status = 'completed'
        mock_check_run.conclusion = 'success'
        mock_commit.get_check_runs.return_value = [mock_check_run]

        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = 'success'
        mock_commit.get_combined_status.return_value = mock_status
        mock_pr.get_commits.return_value = [mock_commit]

        # Branch delete mock setup
        mock_pr.head.repo.full_name = 'fake_owner/fake_repo'
        mock_pr.head.ref = 'feature-branch'

        # Only return 1 PR then stop loop
        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        mock_get_diff.return_value = 'fake diff'
        mock_review.return_value = {"approved": True, "summary": "LGTM", "issues": []}

        pr_reviewer.process_prs()

        mock_pr.merge.assert_called_with(merge_method='squash')
        mock_repo.get_git_ref.assert_called_with('heads/feature-branch')
        mock_repo.get_git_ref.return_value.delete.assert_called_once()

    @patch('pr_reviewer.get_repo')
    def test_process_prs_pending_ci(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.number = 2
        mock_pr.get_labels.return_value = []
        mock_pr.mergeable = True

        mock_file = MagicMock()
        mock_file.filename = 'app.py'
        mock_pr.get_files.return_value = [mock_file]

        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = 'pending' # Pending CI
        mock_commit.get_check_runs.return_value = []
        mock_commit.get_combined_status.return_value = mock_status
        mock_pr.get_commits.return_value = [mock_commit]

        mock_comment = MagicMock()
        mock_comment.body = "Random comment"
        mock_pr.get_issue_comments.return_value = [mock_comment]

        # Return 1 PR then empty list
        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        mock_pr.add_to_labels.assert_not_called()
        mock_pr.merge.assert_not_called()

    @patch('pr_reviewer.get_repo')
    def test_process_prs_failed_ci(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.number = 3
        mock_pr.get_labels.return_value = []
        mock_pr.mergeable = True

        mock_file = MagicMock()
        mock_file.filename = 'app.py'
        mock_pr.get_files.return_value = [mock_file]

        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.total_count = 1
        mock_status.state = 'failure' # Failed CI
        mock_commit.get_check_runs.return_value = []
        mock_commit.get_combined_status.return_value = mock_status
        mock_pr.get_commits.return_value = [mock_commit]

        # Return 1 PR then empty list
        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")
        mock_pr.merge.assert_not_called()

    @patch('pr_reviewer.get_repo')
    def test_process_prs_large_scope(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.number = 4
        mock_pr.get_labels.return_value = []
        mock_pr.mergeable = True

        mock_file = MagicMock()
        mock_file.filename = 'Dockerfile' # Infra change
        mock_pr.get_files.return_value = [mock_file]

        # Return 1 PR then empty list
        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")
        mock_pr.merge.assert_not_called()

if __name__ == '__main__':
    unittest.main()
