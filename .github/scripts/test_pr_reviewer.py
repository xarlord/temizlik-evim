import unittest
from unittest.mock import patch, MagicMock
import os
import json

# Set environment variables BEFORE importing the script
os.environ["PAT"] = "fake_pat"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.Github')
    def test_get_repo_initializes_once(self, mock_github):
        mock_gh_instance = mock_github.return_value
        mock_repo = MagicMock()
        mock_gh_instance.get_repo.return_value = mock_repo

        pr_reviewer._repo = None # Reset global

        repo1 = pr_reviewer.get_repo()
        repo2 = pr_reviewer.get_repo()

        self.assertEqual(repo1, repo2)
        mock_github.assert_called_once_with("fake_pat")
        mock_gh_instance.get_repo.assert_called_once_with("fake_owner/fake_repo")

    @patch('pr_reviewer.OpenAI')
    def test_get_openai_client_initializes_once(self, mock_openai):
        mock_client = MagicMock()
        mock_openai.return_value = mock_client

        pr_reviewer._openai_client = None # Reset global

        client1 = pr_reviewer.get_openai_client()
        client2 = pr_reviewer.get_openai_client()

        self.assertEqual(client1, client2)
        mock_openai.assert_called_once_with(api_key="fake_openai_key")

    @patch('pr_reviewer.get_repo')
    def test_get_open_prs_to_review_filters_correctly(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        pr1 = MagicMock(draft=True)
        pr2 = MagicMock(draft=False)
        pr2.get_labels.return_value = [MagicMock(name='wip')]
        pr2.get_labels.return_value[0].name = 'wip'

        pr3 = MagicMock(draft=False)
        pr3.get_labels.return_value = [MagicMock(name='bug')]
        pr3.get_labels.return_value[0].name = 'bug'

        mock_repo.get_pulls.return_value = [pr1, pr2, pr3]

        prs = pr_reviewer.get_open_prs_to_review()

        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0], pr3)

    @patch('pr_reviewer.check_ci_status')
    @patch('pr_reviewer.check_scope_and_infrastructure')
    @patch('pr_reviewer.get_pr_diff')
    @patch('pr_reviewer.review_code_with_openai')
    @patch('pr_reviewer.get_repo')
    def test_process_pr_approves_and_merges(self, mock_get_repo, mock_review, mock_diff, mock_scope, mock_ci):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_ci.return_value = (True, "CI green")
        mock_scope.return_value = (True, "Scope good")
        mock_diff.return_value = "fake diff"

        mock_review.return_value = {
            "approved": True,
            "summary": "Great changes",
            "rejection_reasons": []
        }

        pr = MagicMock(number=1, mergeable=True)
        pr.head.repo.id = 123
        pr.base.repo.id = 123

        result = pr_reviewer.process_pr(pr)

        self.assertTrue(result)
        pr.merge.assert_called_once_with(merge_method='squash')
        pr.create_issue_comment.assert_called_once()
        mock_repo.get_git_ref.assert_called_once_with(f"heads/{pr.head.ref}")
        mock_repo.get_git_ref.return_value.delete.assert_called_once()

    @patch('pr_reviewer.check_ci_status')
    @patch('pr_reviewer.check_scope_and_infrastructure')
    @patch('pr_reviewer.get_pr_diff')
    @patch('pr_reviewer.review_code_with_openai')
    @patch('pr_reviewer.get_repo')
    def test_process_pr_rejects(self, mock_get_repo, mock_review, mock_diff, mock_scope, mock_ci):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        mock_ci.return_value = (True, "CI green")
        mock_scope.return_value = (True, "Scope good")
        mock_diff.return_value = "fake diff"

        mock_review.return_value = {
            "approved": False,
            "summary": "Bad changes",
            "rejection_reasons": ["Bad code"]
        }

        pr = MagicMock(number=2, mergeable=True)

        result = pr_reviewer.process_pr(pr)

        self.assertFalse(result)
        pr.merge.assert_not_called()
        pr.create_issue_comment.assert_called_once()
        pr.add_to_labels.assert_called_once_with("changes-requested")

if __name__ == '__main__':
    unittest.main()
