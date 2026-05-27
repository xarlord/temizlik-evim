import unittest
from unittest.mock import MagicMock, patch
import json

# Import the main functions from the script
import pr_reviewer

class TestPRReviewer(unittest.TestCase):
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.run_openai_review')
    @patch('pr_reviewer.os.getenv')
    def test_draft_pr_skipped(self, mock_getenv, mock_run_openai, mock_requests_get, mock_github):
        mock_getenv.side_effect = lambda key: "dummy" if key in ["GITHUB_TOKEN", "GITHUB_REPOSITORY", "OPENAI_API_KEY"] else None

        mock_repo = MagicMock()
        mock_github.return_value.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = True
        mock_pr.number = 1

        mock_repo.get_pulls.return_value = [mock_pr]

        pr_reviewer.main()

        # Verify the PR was skipped and no comments/labels were added
        mock_pr.create_issue_comment.assert_not_called()
        mock_pr.add_to_labels.assert_not_called()
        mock_pr.merge.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.run_openai_review')
    @patch('pr_reviewer.os.getenv')
    def test_wip_pr_skipped(self, mock_getenv, mock_run_openai, mock_requests_get, mock_github):
        mock_getenv.side_effect = lambda key: "dummy" if key in ["GITHUB_TOKEN", "GITHUB_REPOSITORY", "OPENAI_API_KEY"] else None

        mock_repo = MagicMock()
        mock_github.return_value.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_label = MagicMock()
        mock_label.name = 'WIP'
        mock_pr.labels = [mock_label]
        mock_pr.number = 2

        mock_repo.get_pulls.return_value = [mock_pr]

        pr_reviewer.main()

        # Verify the PR was skipped
        mock_pr.create_issue_comment.assert_not_called()
        mock_pr.add_to_labels.assert_not_called()
        mock_pr.merge.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.run_openai_review')
    @patch('pr_reviewer.os.getenv')
    def test_ci_failure_blocks_pr(self, mock_getenv, mock_run_openai, mock_requests_get, mock_github):
        mock_getenv.side_effect = lambda key: "dummy" if key in ["GITHUB_TOKEN", "GITHUB_REPOSITORY", "OPENAI_API_KEY"] else None

        mock_repo = MagicMock()
        mock_github.return_value.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.number = 3
        mock_pr.mergeable_state = 'clean'

        mock_repo.get_pulls.return_value = [mock_pr]

        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = 'failure'
        mock_commit.get_statuses.return_value = [mock_status]
        mock_commit.get_check_runs.return_value = []

        mock_repo.get_commit.return_value = mock_commit

        pr_reviewer.main()

        # Verify comment was created for CI failure
        mock_pr.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        mock_pr.merge.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.run_openai_review')
    @patch('pr_reviewer.os.getenv')
    def test_large_pr_blocked(self, mock_getenv, mock_run_openai, mock_requests_get, mock_github):
        mock_getenv.side_effect = lambda key: "dummy" if key in ["GITHUB_TOKEN", "GITHUB_REPOSITORY", "OPENAI_API_KEY"] else None

        mock_repo = MagicMock()
        mock_github.return_value.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.number = 4
        mock_pr.mergeable_state = 'clean'

        # Mock 31 files
        mock_files = [MagicMock(filename=f"file{i}.py") for i in range(31)]
        mock_pr.get_files.return_value = mock_files

        mock_repo.get_pulls.return_value = [mock_pr]

        mock_commit = MagicMock()
        mock_commit.get_statuses.return_value = []
        mock_commit.get_check_runs.return_value = []
        mock_repo.get_commit.return_value = mock_commit

        pr_reviewer.main()

        # Verify large PR handled
        mock_pr.create_issue_comment.assert_called_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")
        mock_pr.merge.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.run_openai_review')
    @patch('pr_reviewer.os.getenv')
    def test_infrastructure_change_blocked(self, mock_getenv, mock_run_openai, mock_requests_get, mock_github):
        mock_getenv.side_effect = lambda key: "dummy" if key in ["GITHUB_TOKEN", "GITHUB_REPOSITORY", "OPENAI_API_KEY"] else None

        mock_repo = MagicMock()
        mock_github.return_value.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.number = 5
        mock_pr.mergeable_state = 'clean'

        mock_files = [MagicMock(filename="Dockerfile")]
        mock_pr.get_files.return_value = mock_files

        mock_repo.get_pulls.return_value = [mock_pr]

        mock_commit = MagicMock()
        mock_commit.get_statuses.return_value = []
        mock_commit.get_check_runs.return_value = []
        mock_repo.get_commit.return_value = mock_commit

        pr_reviewer.main()

        # Verify infra change handled
        mock_pr.create_issue_comment.assert_called_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")
        mock_pr.merge.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.run_openai_review')
    @patch('pr_reviewer.os.getenv')
    def test_openai_rejection(self, mock_getenv, mock_run_openai, mock_requests_get, mock_github):
        mock_getenv.side_effect = lambda key: "dummy" if key in ["GITHUB_TOKEN", "GITHUB_REPOSITORY", "OPENAI_API_KEY"] else None

        mock_repo = MagicMock()
        mock_github.return_value.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.labels = []
        mock_pr.number = 6
        mock_pr.mergeable_state = 'clean'

        mock_files = [MagicMock(filename="app.py")]
        mock_pr.get_files.return_value = mock_files

        mock_repo.get_pulls.return_value = [mock_pr]

        mock_commit = MagicMock()
        mock_commit.get_statuses.return_value = []
        mock_commit.get_check_runs.return_value = []
        mock_repo.get_commit.return_value = mock_commit

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "diff text"
        mock_requests_get.return_value = mock_resp

        mock_run_openai.return_value = (False, "Found vulnerabilities")

        pr_reviewer.main()

        # Verify OpenAI rejection handled
        mock_pr.create_issue_comment.assert_called_with("Found vulnerabilities")
        mock_pr.add_to_labels.assert_called_with("changes-requested")
        mock_pr.merge.assert_not_called()

if __name__ == '__main__':
    unittest.main()
