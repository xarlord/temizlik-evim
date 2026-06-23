import unittest
from unittest.mock import MagicMock, patch
import os
import sys

# Add the current directory to sys.path so we can import pr_reviewer
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# Need to set these before importing PRReviewer
os.environ["GITHUB_TOKEN"] = "fake_token"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"

from pr_reviewer import PRReviewer

class TestPRReviewerSetup(unittest.TestCase):
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    def setUp(self, MockOpenAI, MockGithub):
        self.reviewer = PRReviewer()
        self.mock_github = MockGithub.return_value
        self.mock_repo = MagicMock()
        self.mock_github.get_repo.return_value = self.mock_repo
        self.reviewer._github_client = self.mock_github
        self.reviewer._repo = self.mock_repo
        self.mock_openai = MockOpenAI.return_value
        self.reviewer.openai_client = self.mock_openai

    def test_setup(self):
        self.assertIsNotNone(self.reviewer)

    def test_pr_filtering_draft(self):
        mock_pr = MagicMock()
        mock_pr.draft = True
        self.assertFalse(self.reviewer.process_pr(mock_pr))

    def test_pr_filtering_labels(self):
        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_label = MagicMock()
        mock_label.name = 'wip'
        mock_pr.get_labels.return_value = [mock_label]
        self.assertFalse(self.reviewer.process_pr(mock_pr))

    def test_ci_check_blocks_pending(self):
        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.get_files.return_value = []
        mock_pr.mergeable_state = 'clean'
        mock_pr.mergeable = True

        mock_commit = MagicMock()
        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "in_progress"
        mock_commit.get_check_runs.return_value = [mock_check]

        mock_pr.get_commits().reversed = [mock_commit]

        self.assertFalse(self.reviewer.process_pr(mock_pr))
        mock_pr.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")

    @patch('pr_reviewer.requests.get')
    def test_openai_json_handling_approved(self, mock_get):
        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.get_files.return_value = []
        mock_pr.mergeable_state = 'clean'
        mock_pr.mergeable = True

        mock_commit = MagicMock()
        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_pr.get_commits().reversed = [mock_commit]

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "diff"
        mock_get.return_value = mock_response

        mock_ai_response = MagicMock()
        mock_ai_response.choices[0].message.content = '{"approved": true, "summary": "Looks good."}'
        self.mock_openai.chat.completions.create.return_value = mock_ai_response

        self.assertTrue(self.reviewer.process_pr(mock_pr))
        mock_pr.merge.assert_called_with(merge_method='squash')

    @patch('pr_reviewer.requests.get')
    def test_openai_json_handling_rejected(self, mock_get):
        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.get_files.return_value = []
        mock_pr.mergeable_state = 'clean'
        mock_pr.mergeable = True

        mock_commit = MagicMock()
        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_pr.get_commits().reversed = [mock_commit]

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "diff"
        mock_get.return_value = mock_response

        mock_ai_response = MagicMock()
        mock_ai_response.choices[0].message.content = '{"approved": false, "issues": [{"file": "f", "line": "1", "description": "bad"}]}'
        self.mock_openai.chat.completions.create.return_value = mock_ai_response

        self.assertFalse(self.reviewer.process_pr(mock_pr))
        mock_pr.add_to_labels.assert_called_with("changes-requested")

    @patch('pr_reviewer.requests.get')
    def test_merge_and_branch_deletion(self, mock_get):
        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.get_files.return_value = []
        mock_pr.mergeable_state = 'clean'
        mock_pr.mergeable = True

        # Branch deletion config
        mock_pr.head.repo.full_name = "fake_owner/fake_repo"
        mock_pr.base.repo.full_name = "fake_owner/fake_repo"
        mock_pr.head.ref = "feature-branch"

        mock_commit = MagicMock()
        mock_check = MagicMock()
        mock_check.name = "tests"
        mock_check.status = "completed"
        mock_check.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_check]
        mock_pr.get_commits().reversed = [mock_commit]

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "diff"
        mock_get.return_value = mock_response

        mock_ai_response = MagicMock()
        mock_ai_response.choices[0].message.content = '{"approved": true}'
        self.mock_openai.chat.completions.create.return_value = mock_ai_response

        # Test branch deletion exception doesn't fail everything
        mock_ref = MagicMock()
        mock_ref.delete.side_effect = Exception("Delete failed")
        self.mock_repo.get_git_ref.return_value = mock_ref

        self.assertTrue(self.reviewer.process_pr(mock_pr))
        mock_pr.merge.assert_called_with(merge_method='squash')
        mock_ref.delete.assert_called_once()

if __name__ == '__main__':
    unittest.main()
