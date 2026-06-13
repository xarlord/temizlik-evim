import unittest
from unittest.mock import patch, MagicMock
import sys
import os

# Ensure the mock environment variables are set before importing the script
os.environ['PAT'] = 'fake_pat'
os.environ['OPENAI_API_KEY'] = 'fake_openai_key'
os.environ['GITHUB_REPOSITORY'] = 'fake_owner/fake_repo'

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def test_has_skip_label(self):
        mock_pr = MagicMock()

        # Test with no labels
        mock_pr.get_labels.return_value = []
        self.assertFalse(pr_reviewer.has_skip_label(mock_pr))

        # Test with a non-skip label
        mock_label = MagicMock()
        mock_label.name = 'bug'
        mock_pr.get_labels.return_value = [mock_label]
        self.assertFalse(pr_reviewer.has_skip_label(mock_pr))

        # Test with a skip label
        mock_label.name = 'wip'
        mock_pr.get_labels.return_value = [mock_label]
        self.assertTrue(pr_reviewer.has_skip_label(mock_pr))

    def test_check_ci_status(self):
        mock_pr = MagicMock()
        mock_commits = MagicMock()
        mock_commit = MagicMock()

        mock_pr.get_commits.return_value = mock_commits
        mock_commits.totalCount = 1
        mock_commits.__getitem__.return_value = mock_commit

        # Test successful CI
        mock_run = MagicMock()
        mock_run.name = 'Tests'
        mock_run.status = 'completed'
        mock_run.conclusion = 'success'
        mock_commit.get_check_runs.return_value = [mock_run]

        mock_status = MagicMock()
        mock_status.context = 'Linting'
        mock_status.state = 'success'
        mock_commit.get_statuses.return_value = [mock_status]

        ok, msg = pr_reviewer.check_ci_status(mock_pr)
        self.assertTrue(ok)
        self.assertEqual(msg, "CI passed.")

        # Test pending CI
        mock_run.status = 'in_progress'
        ok, msg = pr_reviewer.check_ci_status(mock_pr)
        self.assertFalse(ok)
        self.assertTrue("is pending" in msg)

        # Test failed CI
        mock_run.status = 'completed'
        mock_run.conclusion = 'failure'
        ok, msg = pr_reviewer.check_ci_status(mock_pr)
        self.assertFalse(ok)
        self.assertTrue("failed or skipped" in msg)

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        mock_pr = MagicMock()
        mock_pr.url = 'https://api.github.com/repos/fake/fake/pulls/1'

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = 'fake diff'
        mock_get.return_value = mock_response

        diff = pr_reviewer.get_pr_diff(mock_pr)
        self.assertEqual(diff, 'fake diff')

        mock_get.assert_called_with('https://api.github.com/repos/fake/fake/pulls/1', headers={
            'Authorization': 'token fake_pat',
            'Accept': 'application/vnd.github.v3.diff'
        })

    def test_check_scope(self):
        mock_pr = MagicMock()
        mock_files = MagicMock()

        mock_pr.get_files.return_value = mock_files

        # Test large PR (> 30 files)
        mock_files.totalCount = 31
        ok, msg = pr_reviewer.check_scope(mock_pr)
        self.assertFalse(ok)
        self.assertTrue("Large scope" in msg)

        # Test infra changes
        mock_files.totalCount = 5
        mock_file = MagicMock()
        mock_file.filename = 'Dockerfile'
        mock_files.__iter__.return_value = [mock_file]

        ok, msg = pr_reviewer.check_scope(mock_pr)
        self.assertFalse(ok)
        self.assertTrue("Large scope" in msg)

        # Test good PR
        mock_file.filename = 'app.py'
        ok, msg = pr_reviewer.check_scope(mock_pr)
        self.assertTrue(ok)
        self.assertEqual(msg, "Scope is acceptable.")

    @patch('pr_reviewer.client.chat.completions.create')
    def test_analyze_diff_approved(self, mock_create):
        mock_response = MagicMock()
        mock_message = MagicMock()
        mock_message.content = '{"approved": true, "summary": "Looks good."}'
        mock_response.choices = [MagicMock(message=mock_message)]
        mock_create.return_value = mock_response

        review = pr_reviewer.analyze_diff('fake diff')
        self.assertTrue(review.get('approved'))
        self.assertEqual(review.get('summary'), 'Looks good.')

if __name__ == '__main__':
    unittest.main()
