import unittest
from unittest.mock import patch, MagicMock
import os
import json

from pr_reviewer import perform_code_review, generate_summary, main

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.requests.post')
    def test_perform_code_review_pass(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            'choices': [{
                'message': {
                    'content': '{"result": "pass"}'
                }
            }]
        }
        mock_post.return_value = mock_response

        result, comment = perform_code_review("diff", "fake_key")
        self.assertEqual(result, "pass")

    @patch('pr_reviewer.requests.post')
    def test_perform_code_review_fail(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            'choices': [{
                'message': {
                    'content': '{"result": "fail", "comment": "Failed due to security issue"}'
                }
            }]
        }
        mock_post.return_value = mock_response

        result, comment = perform_code_review("diff", "fake_key")
        self.assertEqual(result, "fail")
        self.assertEqual(comment, "Failed due to security issue")

    @patch('pr_reviewer.requests.post')
    def test_generate_summary(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            'choices': [{
                'message': {
                    'content': '- Fixed bug'
                }
            }]
        }
        mock_post.return_value = mock_response

        summary = generate_summary("diff", "fake_key")
        self.assertEqual(summary, "- Fixed bug")

    @patch.dict(os.environ, {"PAT": "fake_pat", "GITHUB_REPOSITORY": "repo", "OPENAI_API_KEY": "fake_key"})
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.perform_code_review')
    @patch('pr_reviewer.generate_summary')
    def test_main_skip_draft(self, mock_generate_summary, mock_perform_code_review, mock_requests_get, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = True
        mock_pr.number = 1

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_repo.get_pull.return_value = mock_pr

        main()

        mock_pr.create_issue_comment.assert_not_called()

    @patch.dict(os.environ, {"PAT": "fake_pat", "GITHUB_REPOSITORY": "repo", "OPENAI_API_KEY": "fake_key"})
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.perform_code_review')
    @patch('pr_reviewer.generate_summary')
    def test_main_large_scope(self, mock_generate_summary, mock_perform_code_review, mock_requests_get, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []

        mock_file = MagicMock()
        mock_file.filename = "file"
        mock_pr.get_files.return_value = [mock_file] * 31

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_repo.get_pull.return_value = mock_pr

        main()

        mock_pr.create_issue_comment.assert_called_with("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")

    @patch.dict(os.environ, {"PAT": "fake_pat", "GITHUB_REPOSITORY": "repo", "OPENAI_API_KEY": "fake_key"})
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.perform_code_review')
    @patch('pr_reviewer.generate_summary')
    def test_main_ci_failed(self, mock_generate_summary, mock_perform_code_review, mock_requests_get, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_file = MagicMock()
        mock_file.filename = "file"
        mock_pr.get_files.return_value = [mock_file]
        mock_pr.mergeable = True

        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "failure"
        mock_commit.get_statuses.return_value = [mock_status]
        mock_commit.get_check_runs.return_value = []
        mock_repo.get_commit.return_value = mock_commit

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_repo.get_pull.return_value = mock_pr

        main()

        mock_pr.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")

    @patch.dict(os.environ, {"PAT": "fake_pat", "GITHUB_REPOSITORY": "repo", "OPENAI_API_KEY": "fake_key"})
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.perform_code_review')
    @patch('pr_reviewer.generate_summary')
    def test_main_success_merge(self, mock_generate_summary, mock_perform_code_review, mock_requests_get, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g
        mock_repo = MagicMock()
        mock_g.get_repo.return_value = mock_repo

        mock_pr = MagicMock()
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_file = MagicMock()
        mock_file.filename = "file"
        mock_pr.get_files.return_value = [mock_file]
        mock_pr.mergeable = True
        mock_pr.diff_url = "http://diff"
        mock_pr.head.ref = "feature"

        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "success"
        mock_commit.get_statuses.return_value = [mock_status]
        mock_commit.get_check_runs.return_value = []
        mock_repo.get_commit.return_value = mock_commit

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_repo.get_pull.return_value = mock_pr

        mock_diff_resp = MagicMock()
        mock_diff_resp.status_code = 200
        mock_diff_resp.text = "diff text"
        mock_requests_get.return_value = mock_diff_resp

        mock_perform_code_review.return_value = ("pass", "")
        mock_generate_summary.return_value = "Summary"

        main()

        mock_pr.create_issue_comment.assert_called_with("Summary\n\n✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.")
        mock_pr.merge.assert_called_with(merge_method='squash')
        mock_repo.get_git_ref.assert_called_with("heads/feature")

if __name__ == '__main__':
    unittest.main()
