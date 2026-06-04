import unittest
from unittest.mock import MagicMock, patch
import os
import json

# Set environment variables for testing before importing the script
os.environ["GITHUB_TOKEN"] = "fake_token"
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        self.repo = MagicMock()

    def test_get_open_prs_filtering(self):
        # Create some fake PRs
        pr_normal = MagicMock()
        pr_normal.draft = False
        pr_normal.get_labels.return_value = []

        pr_draft = MagicMock()
        pr_draft.draft = True

        pr_wip = MagicMock()
        pr_wip.draft = False
        label_wip = MagicMock()
        label_wip.name = "wip"
        pr_wip.get_labels.return_value = [label_wip]

        self.repo.get_pulls.return_value = [pr_normal, pr_draft, pr_wip]

        valid_prs = pr_reviewer.get_open_prs(self.repo)

        self.assertEqual(len(valid_prs), 1)
        self.assertEqual(valid_prs[0], pr_normal)

    def test_check_ci_status_success(self):
        pr = MagicMock()
        head_commit = MagicMock()
        self.repo.get_commit.return_value = head_commit

        # Mock status
        status = MagicMock()
        status.state = "success"
        head_commit.get_statuses.return_value = [status]

        # Mock check run
        check_run = MagicMock()
        check_run.name = "Some Test"
        check_run.status = "completed"
        check_run.conclusion = "success"
        head_commit.get_check_runs.return_value = [check_run]

        self.assertTrue(pr_reviewer.check_ci_status(self.repo, pr))

    def test_check_ci_status_failure(self):
        pr = MagicMock()
        head_commit = MagicMock()
        self.repo.get_commit.return_value = head_commit

        status = MagicMock()
        status.state = "failure"
        head_commit.get_statuses.return_value = [status]

        head_commit.get_check_runs.return_value = []

        self.assertFalse(pr_reviewer.check_ci_status(self.repo, pr))
        pr.create_issue_comment.assert_called_once()
        pr.add_to_labels.assert_called_once_with("needs-human-review")

    def test_check_mergeability_conflict(self):
        pr = MagicMock()
        pr.mergeable_state = 'dirty'

        self.assertFalse(pr_reviewer.check_mergeability_and_scope(self.repo, pr))
        pr.create_issue_comment.assert_called_once()
        pr.add_to_labels.assert_called_once_with("needs-human-review")

    def test_check_mergeability_large_scope(self):
        pr = MagicMock()
        pr.mergeable_state = 'clean'
        pr.mergeable = True

        # Mock getting files
        files = [MagicMock() for _ in range(31)]
        pr.get_files.return_value = files

        self.assertFalse(pr_reviewer.check_mergeability_and_scope(self.repo, pr))
        pr.create_issue_comment.assert_called_once()

    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.OpenAI')
    def test_perform_openai_review_success(self, mock_openai_class, mock_requests_get):
        pr = MagicMock()
        pr.url = "http://fake.url"

        # Mock requests
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "fake diff"
        mock_requests_get.return_value = mock_response

        # Mock OpenAI
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client
        mock_completion = MagicMock()
        mock_message = MagicMock()
        mock_message.content = '{"passed": true, "summary": "Looks good"}'
        mock_completion.choices = [MagicMock(message=mock_message)]
        mock_client.chat.completions.create.return_value = mock_completion

        result = pr_reviewer.perform_openai_review("fake_token", pr)

        self.assertTrue(result['passed'])
        self.assertEqual(result['summary'], "Looks good")

if __name__ == '__main__':
    unittest.main()
