import os
import unittest
from unittest.mock import patch, MagicMock

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        # Setup fake environment variables
        self.env_patcher = patch.dict(os.environ, {
            "PAT": "fake_token",
            "GITHUB_REPOSITORY": "fake_owner/fake_repo",
            "OPENAI_API_KEY": "fake_openai_key"
        })
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()

    def test_get_repo(self):
        with patch('pr_reviewer.Github') as MockGithub:
            mock_g = MockGithub.return_value
            mock_g.get_repo.return_value = MagicMock()

            repo = pr_reviewer.get_repo()

            MockGithub.assert_called_once_with("fake_token")
            mock_g.get_repo.assert_called_once_with("fake_owner/fake_repo")
            self.assertIsNotNone(repo)

    def test_get_open_prs_to_review_filters_drafts(self):
        mock_repo = MagicMock()
        mock_pr1 = MagicMock(draft=True)
        mock_pr2 = MagicMock(draft=False)
        mock_pr2.get_labels.return_value = []

        mock_repo.get_pulls.return_value = [mock_pr1, mock_pr2]

        prs = pr_reviewer.get_open_prs_to_review(mock_repo)
        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0], mock_pr2)

    def test_check_ci_status_success(self):
        mock_repo = MagicMock()
        mock_pr = MagicMock()

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        # Combined status
        mock_combined = MagicMock(state='success')
        mock_commit.get_combined_status.return_value = mock_combined

        # Check runs
        mock_run1 = MagicMock(name='tests', conclusion='success', status='completed')
        mock_commit.get_check_runs.return_value = [mock_run1]

        passed, msg = pr_reviewer.check_ci_status(mock_repo, mock_pr)
        self.assertTrue(passed)
        self.assertEqual(msg, "")

    def test_check_ci_status_failure(self):
        mock_repo = MagicMock()
        mock_pr = MagicMock()

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_combined = MagicMock(state='success')
        mock_commit.get_combined_status.return_value = mock_combined

        mock_run1 = MagicMock(name='tests', conclusion='failure', status='completed')
        mock_commit.get_check_runs.return_value = [mock_run1]

        passed, msg = pr_reviewer.check_ci_status(mock_repo, mock_pr)
        self.assertFalse(passed)
        self.assertEqual(msg, "Failed or Skipped check runs detected (failure).")

    @patch('pr_reviewer.fetch_pr_diff')
    @patch('pr_reviewer.review_code_with_openai')
    def test_process_pr_success(self, mock_review, mock_fetch):
        mock_repo = MagicMock(full_name="fake_owner/fake_repo")
        mock_pr = MagicMock(number=1, title="Test PR", mergeable=True, changed_files=5)
        mock_pr.head.repo.full_name = "fake_owner/fake_repo"
        mock_pr.get_files.return_value = [MagicMock(filename="src/main.py")]

        # Mock CI pass
        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit
        mock_commit.get_combined_status.return_value = MagicMock(state='success')
        mock_commit.get_check_runs.return_value = [MagicMock(name='test', conclusion='success', status='completed')]

        mock_fetch.return_value = "diff --git a/src/main.py"
        mock_review.return_value = {"approved": True, "summary": "Looks good"}

        merged = pr_reviewer.process_pr(mock_repo, mock_pr)

        self.assertTrue(merged)
        mock_pr.merge.assert_called_once_with(merge_method="squash")
        mock_repo.get_git_ref.assert_called_once_with(f"heads/{mock_pr.head.ref}")

if __name__ == '__main__':
    unittest.main()
