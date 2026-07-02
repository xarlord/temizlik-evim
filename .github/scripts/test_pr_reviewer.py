import unittest
from unittest.mock import MagicMock, patch
import os
import json

# Setup env before importing the module
os.environ['GITHUB_REPOSITORY'] = 'fake_owner/fake_repo'
os.environ['GITHUB_TOKEN'] = 'fake_token'
os.environ['OPENAI_API_KEY'] = 'fake_openai_key'

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        self.mock_repo = MagicMock()
        self.mock_repo.default_branch = 'main'

    def test_fetch_open_prs_ignores_drafts_and_labels(self):
        pr_valid = MagicMock()
        pr_valid.draft = False
        pr_valid.get_labels.return_value = [MagicMock(name='bug')]
        pr_valid.get_labels.return_value[0].name = 'bug'

        pr_draft = MagicMock()
        pr_draft.draft = True

        pr_wip = MagicMock()
        pr_wip.draft = False
        pr_wip.get_labels.return_value = [MagicMock(name='wip')]
        pr_wip.get_labels.return_value[0].name = 'wip'

        self.mock_repo.get_pulls.return_value = [pr_valid, pr_draft, pr_wip]

        valid_prs = pr_reviewer.fetch_open_prs(self.mock_repo)

        self.assertEqual(len(valid_prs), 1)
        self.assertEqual(valid_prs[0], pr_valid)

    def test_evaluate_ci_status_success(self):
        pr = MagicMock()
        commit = MagicMock()
        pr.get_commits.return_value.reversed = [commit]

        status = MagicMock()
        status.context = 'test'
        status.state = 'success'
        commit.get_combined_status.return_value.statuses = [status]

        commit.get_check_runs.return_value = []

        self.assertEqual(pr_reviewer.evaluate_ci_status(pr), 'success')

    def test_evaluate_ci_status_pending(self):
        pr = MagicMock()
        commit = MagicMock()
        pr.get_commits.return_value.reversed = [commit]

        status = MagicMock()
        status.context = 'test'
        status.state = 'pending'
        commit.get_combined_status.return_value.statuses = [status]

        commit.get_check_runs.return_value = []

        self.assertEqual(pr_reviewer.evaluate_ci_status(pr), 'pending')

    def test_evaluate_ci_status_failed(self):
        pr = MagicMock()
        commit = MagicMock()
        pr.get_commits.return_value.reversed = [commit]

        run = MagicMock()
        run.name = 'test'
        run.conclusion = 'failure'
        commit.get_check_runs.return_value = [run]

        commit.get_combined_status.return_value.statuses = []

        self.assertEqual(pr_reviewer.evaluate_ci_status(pr), 'failed')

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        pr = MagicMock()
        pr.url = 'http://fake.url'
        mock_response = MagicMock()
        mock_response.text = 'fake diff'
        mock_get.return_value = mock_response

        diff = pr_reviewer.get_pr_diff(pr)
        self.assertEqual(diff, 'fake diff')
        mock_get.assert_called_once_with('http://fake.url', headers={
            'Authorization': 'token fake_token',
            'Accept': 'application/vnd.github.v3.diff'
        })

    @patch('pr_reviewer.OpenAI')
    def test_analyze_code_with_openai(self, MockOpenAI):
        mock_client = MockOpenAI.return_value
        mock_response = MagicMock()
        mock_response.choices[0].message.content = '{"passed": true, "summary": "test"}'
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.analyze_code_with_openai('fake diff')
        self.assertTrue(result['passed'])
        self.assertEqual(result['summary'], 'test')

if __name__ == '__main__':
    unittest.main()
