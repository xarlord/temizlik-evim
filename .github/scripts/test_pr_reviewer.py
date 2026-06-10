import unittest
from unittest.mock import patch, MagicMock
import json
import os
import pr_reviewer

class TestPRReviewer(unittest.TestCase):
    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff_success(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "diff data"
        mock_get.return_value = mock_response

        mock_pr = MagicMock()
        mock_pr.url = "http://example.com/pr/1"

        diff = pr_reviewer.get_pr_diff(mock_pr, "fake_token")
        self.assertEqual(diff, "diff data")
        mock_get.assert_called_once()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.os.getenv')
    @patch('pr_reviewer.get_pr_diff')
    def test_main_ci_failed(self, mock_get_diff, mock_getenv, mock_openai, mock_github):
        mock_getenv.side_effect = lambda k: {
            "PAT": "fake_pat",
            "OPENAI_API_KEY": "fake_key",
            "GITHUB_REPOSITORY": "fake_owner/fake_repo"
        }.get(k)

        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.number = 1

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "failure"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_commit.get_statuses.return_value = []

        mock_repo.get_pulls.side_effect = [[mock_pr], []] # Returns PR first loop, empty second loop

        pr_reviewer.main()

        mock_pr.create_issue_comment.assert_called_once_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")
        mock_get_diff.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.os.getenv')
    @patch('pr_reviewer.get_pr_diff')
    def test_main_merge_conflict(self, mock_get_diff, mock_getenv, mock_openai, mock_github):
        mock_getenv.side_effect = lambda k: {
            "PAT": "fake_pat",
            "OPENAI_API_KEY": "fake_key",
            "GITHUB_REPOSITORY": "fake_owner/fake_repo"
        }.get(k)

        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.number = 1

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_commit.get_statuses.return_value = []

        mock_pr.mergeable = False

        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        pr_reviewer.main()

        mock_pr.create_issue_comment.assert_called_once_with("⚠️ Merge conflict detected. Please rebase with main.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")
        mock_get_diff.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.os.getenv')
    @patch('pr_reviewer.get_pr_diff')
    def test_main_large_scope(self, mock_get_diff, mock_getenv, mock_openai, mock_github):
        mock_getenv.side_effect = lambda k: {
            "PAT": "fake_pat",
            "OPENAI_API_KEY": "fake_key",
            "GITHUB_REPOSITORY": "fake_owner/fake_repo"
        }.get(k)

        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.number = 1
        mock_pr.mergeable = True

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_commit.get_statuses.return_value = []

        mock_file = MagicMock()
        mock_file.filename = "Dockerfile"
        mock_pr.get_files.return_value = [mock_file]

        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        pr_reviewer.main()

        mock_pr.create_issue_comment.assert_called_once_with("🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")
        mock_get_diff.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.os.getenv')
    @patch('pr_reviewer.get_pr_diff')
    def test_main_successful_review_and_merge(self, mock_get_diff, mock_getenv, mock_openai, mock_github):
        mock_getenv.side_effect = lambda k: {
            "PAT": "fake_pat",
            "OPENAI_API_KEY": "fake_key",
            "GITHUB_REPOSITORY": "fake_owner/fake_repo"
        }.get(k)

        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo
        mock_repo.full_name = "fake_owner/fake_repo"

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.number = 1
        mock_pr.mergeable = True
        mock_pr.head.repo.full_name = "fake_owner/fake_repo"
        mock_pr.head.ref = "feature-branch"

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_commit.get_statuses.return_value = []

        mock_file = MagicMock()
        mock_file.filename = "app.py"
        mock_pr.get_files.return_value = [mock_file]

        mock_get_diff.return_value = "diff data"

        mock_client = MagicMock()
        mock_openai.return_value = mock_client
        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = json.dumps({
            "approved": True,
            "summary": "- Fixed bug",
            "feedback": ""
        })
        mock_client.chat.completions.create.return_value = mock_completion

        # Simulate sequential merging loop logic
        # Loop 1: returns PR, it gets merged. Loop breaks.
        # Outer while loop restarts. Loop 2: returns empty list. Loop breaks.
        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        mock_head_ref = MagicMock()
        mock_repo.get_git_ref.return_value = mock_head_ref

        pr_reviewer.main()

        mock_pr.create_issue_comment.assert_called_once()
        self.assertIn("Autonomous Review Passed", mock_pr.create_issue_comment.call_args[0][0])
        mock_pr.merge.assert_called_once_with(merge_method="squash")
        mock_head_ref.delete.assert_called_once()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    @patch('pr_reviewer.os.getenv')
    @patch('pr_reviewer.get_pr_diff')
    def test_main_rejected_review(self, mock_get_diff, mock_getenv, mock_openai, mock_github):
        mock_getenv.side_effect = lambda k: {
            "PAT": "fake_pat",
            "OPENAI_API_KEY": "fake_key",
            "GITHUB_REPOSITORY": "fake_owner/fake_repo"
        }.get(k)

        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo
        mock_repo.full_name = "fake_owner/fake_repo"

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.number = 1
        mock_pr.mergeable = True

        mock_commit = MagicMock()
        mock_repo.get_commit.return_value = mock_commit

        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_commit.get_statuses.return_value = []

        mock_file = MagicMock()
        mock_file.filename = "app.py"
        mock_pr.get_files.return_value = [mock_file]

        mock_get_diff.return_value = "diff data"

        mock_client = MagicMock()
        mock_openai.return_value = mock_client
        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = json.dumps({
            "approved": False,
            "summary": "",
            "feedback": "Needs changes on line 10"
        })
        mock_client.chat.completions.create.return_value = mock_completion

        mock_repo.get_pulls.side_effect = [[mock_pr], []]

        pr_reviewer.main()

        mock_pr.create_issue_comment.assert_called_once_with("❌ Automated Review Failed.\n\nNeeds changes on line 10")
        mock_pr.add_to_labels.assert_called_once_with("changes-requested")
        mock_pr.merge.assert_not_called()

if __name__ == '__main__':
    unittest.main()
