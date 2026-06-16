import unittest
from unittest.mock import patch, MagicMock
import os
import json
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.Github')
    def test_get_repo(self, mock_github):
        os.environ['GITHUB_TOKEN'] = 'fake_token'
        os.environ['GITHUB_REPOSITORY'] = 'fake_owner/fake_repo'

        mock_g = MagicMock()
        mock_github.return_value = mock_g

        repo = pr_reviewer.get_repo()

        mock_github.assert_called_once_with('fake_token')
        mock_g.get_repo.assert_called_once_with('fake_owner/fake_repo')

    def test_get_open_prs_chronological(self):
        mock_repo = MagicMock()

        mock_pr1 = MagicMock()
        mock_pr1.draft = False
        mock_label1 = MagicMock()
        mock_label1.name = "bug"
        mock_pr1.get_labels.return_value = [mock_label1]

        mock_pr2 = MagicMock()
        mock_pr2.draft = True

        mock_pr3 = MagicMock()
        mock_pr3.draft = False
        mock_label3 = MagicMock()
        mock_label3.name = "wip"
        mock_pr3.get_labels.return_value = [mock_label3]

        mock_repo.get_pulls.return_value = [mock_pr1, mock_pr2, mock_pr3]

        filtered_prs = pr_reviewer.get_open_prs_chronological(mock_repo)

        self.assertEqual(len(filtered_prs), 1)
        self.assertEqual(filtered_prs[0], mock_pr1)

    def test_check_ci_status_passed(self):
        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.head.sha = 'abcdef'

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_status = MagicMock()
        mock_status.context = 'tests'
        mock_status.state = 'success'
        mock_commit.get_statuses.return_value = [mock_status]

        mock_suite = MagicMock()
        mock_suite.app.name = 'github actions'
        mock_run = MagicMock()
        mock_run.name = 'lint'
        mock_run.status = 'completed'
        mock_run.conclusion = 'success'
        mock_suite.get_check_runs.return_value = [mock_run]
        mock_commit.get_check_suites.return_value = [mock_suite]

        passed, msg = pr_reviewer.check_ci_status(mock_repo, mock_pr)
        self.assertTrue(passed)

    def test_check_ci_status_failed(self):
        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.head.sha = 'abcdef'

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_commit.get_statuses.return_value = []

        mock_suite = MagicMock()
        mock_suite.app.name = 'github actions'
        mock_run = MagicMock()
        mock_run.name = 'lint'
        mock_run.status = 'completed'
        mock_run.conclusion = 'failure'
        mock_suite.get_check_runs.return_value = [mock_run]
        mock_commit.get_check_suites.return_value = [mock_suite]

        passed, msg = pr_reviewer.check_ci_status(mock_repo, mock_pr)
        self.assertFalse(passed)

    def test_check_scope_and_infra_passed(self):
        mock_pr = MagicMock()

        mock_file1 = MagicMock()
        mock_file1.filename = 'src/main.py'
        mock_file2 = MagicMock()
        mock_file2.filename = 'tests/test_main.py'

        mock_pr.get_files.return_value = [mock_file1, mock_file2]

        passed, msg = pr_reviewer.check_scope_and_infra(mock_pr)
        self.assertTrue(passed)

    def test_check_scope_and_infra_failed(self):
        mock_pr = MagicMock()

        mock_file1 = MagicMock()
        mock_file1.filename = 'Dockerfile'

        mock_pr.get_files.return_value = [mock_file1]

        passed, msg = pr_reviewer.check_scope_and_infra(mock_pr)
        self.assertFalse(passed)

if __name__ == '__main__':
    unittest.main()
