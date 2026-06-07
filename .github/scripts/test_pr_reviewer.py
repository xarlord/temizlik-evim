import unittest
from unittest.mock import MagicMock, patch

import os
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
os.environ["PAT"] = "fake_pat"
os.environ["OPENAI_API_KEY"] = "fake_key"

from pr_reviewer import (
    get_open_prs,
    check_ci_status,
    check_scope_and_conflicts,
    get_pr_diff,
    analyze_code_with_openai,
    process_queue,
    NEEDS_HUMAN_REVIEW_LABEL
)

class TestPRReviewer(unittest.TestCase):

    def test_get_open_prs_filters_correctly(self):
        repo = MagicMock()

        pr1 = MagicMock()
        pr1.draft = False
        pr1.get_labels.return_value = []

        pr2 = MagicMock()
        pr2.draft = True
        pr2.get_labels.return_value = []

        pr3 = MagicMock()
        pr3.draft = False
        label_mock = MagicMock()
        label_mock.name = "wip"
        pr3.get_labels.return_value = [label_mock]

        repo.get_pulls.return_value = [pr1, pr2, pr3]

        filtered = get_open_prs(repo)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0], pr1)

    def test_check_ci_status_pass(self):
        repo = MagicMock()
        pr = MagicMock()
        commit = MagicMock()
        repo.get_commit.return_value = commit

        status = MagicMock()
        status.context = "ci"
        status.state = "success"
        commit.get_statuses.return_value = [status]

        run = MagicMock()
        run.name = "tests"
        run.status = "completed"
        run.conclusion = "success"
        commit.get_check_runs.return_value = [run]

        self.assertTrue(check_ci_status(repo, pr))

    def test_check_ci_status_fail_pending(self):
        repo = MagicMock()
        pr = MagicMock()
        commit = MagicMock()
        repo.get_commit.return_value = commit

        status = MagicMock()
        status.context = "ci"
        status.state = "pending"
        commit.get_statuses.return_value = [status]

        commit.get_check_runs.return_value = []

        self.assertFalse(check_ci_status(repo, pr))

    def test_check_scope_and_conflicts_conflict(self):
        pr = MagicMock()
        pr.mergeable_state = "dirty"
        blocked, reason = check_scope_and_conflicts(pr)
        self.assertTrue(blocked)
        self.assertIn("Merge conflict", reason)

    def test_check_scope_and_conflicts_large_scope(self):
        pr = MagicMock()
        pr.mergeable_state = "clean"
        pr.mergeable = True

        files_mock = MagicMock()
        files_mock.totalCount = 35
        pr.get_files.return_value = files_mock

        blocked, reason = check_scope_and_conflicts(pr)
        self.assertTrue(blocked)
        self.assertIn("Large scope", reason)

    def test_check_scope_and_conflicts_infrastructure(self):
        pr = MagicMock()
        pr.mergeable_state = "clean"
        pr.mergeable = True

        files_mock = MagicMock()
        files_mock.totalCount = 5
        file_mock = MagicMock()
        file_mock.filename = ".github/workflows/main.yml"

        # We must support iteration over files_mock
        files_mock.__iter__.return_value = [file_mock]
        pr.get_files.return_value = files_mock

        blocked, reason = check_scope_and_conflicts(pr)
        self.assertTrue(blocked)
        self.assertIn("infrastructure", reason)

    @patch("pr_reviewer.requests.get")
    def test_get_pr_diff(self, mock_get):
        pr = MagicMock()
        pr.url = "http://fake.url"

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "fake diff"
        mock_get.return_value = mock_resp

        diff = get_pr_diff(pr)
        self.assertEqual(diff, "fake diff")

    @patch("pr_reviewer.client.chat.completions.create")
    def test_analyze_code_with_openai_approved(self, mock_create):
        mock_resp = MagicMock()
        mock_resp.choices[0].message.content = '{"approved": true, "summary": "Great PR"}'
        mock_create.return_value = mock_resp

        result = analyze_code_with_openai("diff")
        self.assertTrue(result["approved"])
        self.assertEqual(result["summary"], "Great PR")

    @patch("pr_reviewer.client.chat.completions.create")
    def test_analyze_code_with_openai_rejected(self, mock_create):
        mock_resp = MagicMock()
        mock_resp.choices[0].message.content = '{"approved": false, "issues": "Bad code"}'
        mock_create.return_value = mock_resp

        result = analyze_code_with_openai("diff")
        self.assertFalse(result["approved"])
        self.assertEqual(result["issues"], "Bad code")

    @patch("pr_reviewer.g")
    @patch("pr_reviewer.get_open_prs")
    @patch("pr_reviewer.check_ci_status")
    @patch("pr_reviewer.check_scope_and_conflicts")
    @patch("pr_reviewer.get_pr_diff")
    @patch("pr_reviewer.analyze_code_with_openai")
    def test_process_queue_success(self, mock_analyze, mock_get_diff, mock_check_scope, mock_check_ci, mock_get_open_prs, mock_g):
        repo = MagicMock()
        repo.full_name = "fake_owner/fake_repo"
        mock_g.get_repo.return_value = repo

        pr1 = MagicMock()
        pr1.number = 1
        pr1.head.repo.full_name = "fake_owner/fake_repo"
        pr1.head.ref = "feature-branch"

        # First iteration returns 1 PR, next iteration returns empty list to break loop
        mock_get_open_prs.side_effect = [[pr1], []]
        mock_check_ci.return_value = True
        mock_check_scope.return_value = (False, "")
        mock_get_diff.return_value = "diff"
        mock_analyze.return_value = {"approved": True, "summary": "Looks good"}

        process_queue()

        pr1.create_issue_comment.assert_called_with("✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes:\nLooks good")
        pr1.merge.assert_called_with(merge_method="squash")
        repo.get_git_ref.assert_called_with("heads/feature-branch")
        repo.get_git_ref().delete.assert_called()

    @patch("pr_reviewer.g")
    @patch("pr_reviewer.get_open_prs")
    @patch("pr_reviewer.check_ci_status")
    @patch("pr_reviewer.check_scope_and_conflicts")
    def test_process_queue_ci_fail(self, mock_check_scope, mock_check_ci, mock_get_open_prs, mock_g):
        repo = MagicMock()
        mock_g.get_repo.return_value = repo

        pr1 = MagicMock()
        pr1.number = 1

        mock_get_open_prs.return_value = [pr1]
        mock_check_ci.return_value = False # CI blocked

        process_queue()

        pr1.create_issue_comment.assert_called()
        pr1.add_to_labels.assert_called_with(NEEDS_HUMAN_REVIEW_LABEL)

if __name__ == '__main__':
    unittest.main()
