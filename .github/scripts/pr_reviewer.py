import os
import sys
import json
import logging
from typing import Optional, List, Dict
from github import Github, PullRequest, Repository
import requests
from openai import OpenAI

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

class PRReviewer:
    def __init__(self):
        self.github_token = os.environ.get("GITHUB_TOKEN")
        self.openai_api_key = os.environ.get("OPENAI_API_KEY")
        self.repo_name = os.environ.get("GITHUB_REPOSITORY")

        if not all([self.github_token, self.openai_api_key, self.repo_name]):
            logger.error("Missing required environment variables.")
            sys.exit(1)

        self.openai_client = OpenAI(api_key=self.openai_api_key)
        self._github_client: Optional[Github] = None
        self._repo: Optional[Repository.Repository] = None

    def get_repo(self) -> Repository.Repository:
        """Lazy load the GitHub repository object."""
        if not self._github_client:
            self._github_client = Github(self.github_token)
        if not self._repo:
            self._repo = self._github_client.get_repo(self.repo_name)
        return self._repo

    def run(self):
        """Main execution loop for PR processing."""
        repo = self.get_repo()

        while True:
            logger.info("Fetching open pull requests...")
            prs = list(repo.get_pulls(state='open', sort='created', direction='asc', base=repo.default_branch))

            processed_any = False
            for pr in prs:
                if self.process_pr(pr):
                    processed_any = True
                    break # Break to re-fetch queue after a successful merge

            if not processed_any:
                logger.info("No more actionable PRs found. Exiting.")
                break

    def has_spam_comment(self, pr: PullRequest.PullRequest, match_string: str) -> bool:
        for comment in pr.get_issue_comments():
            if match_string in comment.body:
                return True
        return False

    def process_pr(self, pr: PullRequest.PullRequest) -> bool:
        """Process a single PR. Returns True if a merge happened."""
        logger.info(f"Processing PR #{pr.number}: {pr.title}")

        # 1. Filter out PRs
        if pr.draft:
            logger.info(f"Skipping draft PR #{pr.number}")
            return False

        labels = [label.name for label in pr.get_labels()]
        skip_labels = ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']
        if any(label in skip_labels for label in labels):
            logger.info(f"Skipping PR #{pr.number} due to labels: {labels}")
            return False

        # 2. Scope constraints
        files = list(pr.get_files())
        if len(files) > 30:
            if not self.has_spam_comment(pr, "Large scope / infrastructure change detected"):
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
            return False

        infrastructure_keywords = ["Dockerfile", ".github/workflows", "schema"]
        is_infrastructure = False
        for f in files:
            if any(keyword in f.filename for keyword in infrastructure_keywords):
                is_infrastructure = True
                break

        if is_infrastructure:
            if not self.has_spam_comment(pr, "Large scope / infrastructure change detected"):
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
            return False

        # 3. Merge conflict detection
        if pr.mergeable_state == 'dirty' or (pr.mergeable is False):
            if not self.has_spam_comment(pr, "Merge conflict detected"):
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
            return False

        # 4. CI check
        last_commit = pr.get_commits().reversed[0]
        check_runs = list(last_commit.get_check_runs())
        statuses = list(last_commit.get_statuses())

        # Determine if any checks are pending or failed
        # Excluding the 'Automated PR Reviewer' check
        all_checks_passed = True
        has_ci_checks = False

        for check in check_runs:
            if check.name == "review": # Exclude itself
                continue
            has_ci_checks = True
            if check.status != "completed" or check.conclusion != "success":
                all_checks_passed = False
                break

        if not has_ci_checks: # Try status check
            combined_status = last_commit.get_combined_status()
            if combined_status.statuses:
                has_ci_checks = True
                if combined_status.state != "success":
                    all_checks_passed = False

        # If CI checks failed/pending
        if not all_checks_passed:
            if not self.has_spam_comment(pr, "Merge blocked: CI/CD pipeline must pass completely"):
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
            return False

        # 5. Get Diff securely
        headers = {
            "Authorization": f"token {self.github_token}",
            "Accept": "application/vnd.github.v3.diff"
        }
        diff_url = pr.url
        response = requests.get(diff_url, headers=headers)
        if response.status_code != 200:
            logger.error(f"Failed to fetch diff for PR #{pr.number}")
            return False
        diff_content = response.text

        # 6. OpenAI Analysis
        system_prompt = """You are a strict, autonomous code quality agent. Review the following code diff.
Focus on:
1. Security Vulnerabilities
2. Logic & Edge Cases
3. Architectural Alignment
4. Test Coverage
You must evaluate ONLY the code provided in the diff (Zero Hallucination Policy).

Always output raw JSON with the following structure:
{
    "approved": true/false,
    "issues": [
        {
            "file": "filename",
            "line": "line number or description",
            "description": "description of the issue"
        }
    ],
    "summary": "Concise bulleted summary of the changes"
}
"""
        try:
            ai_response = self.openai_client.chat.completions.create(
                model="gpt-4-1106-preview",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"Review this diff:\n{diff_content}"}
                ],
                response_format={"type": "json_object"}
            )

            result = json.loads(ai_response.choices[0].message.content)

            if result.get("approved"):
                pr.create_issue_comment(
                    "✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n" +
                    result.get("summary", "")
                )
                pr.merge(merge_method='squash')

                # Try to delete branch
                if pr.head.repo.full_name == pr.base.repo.full_name:
                    try:
                        branch_ref = self.get_repo().get_git_ref(f"heads/{pr.head.ref}")
                        branch_ref.delete()
                    except Exception as e:
                        logger.warning(f"Failed to delete branch {pr.head.ref}: {e}")
                return True
            else:
                issues = result.get("issues", [])
                comment_body = "❌ Code Review Failed. The following issues must be addressed:\n\n"
                for issue in issues:
                    comment_body += f"- **{issue.get('file', 'Unknown')}** (Line {issue.get('line', 'Unknown')}): {issue.get('description', '')}\n"

                if not self.has_spam_comment(pr, "Code Review Failed"):
                    pr.create_issue_comment(comment_body)
                    pr.add_to_labels("changes-requested")
                return False

        except Exception as e:
            logger.error(f"OpenAI API request failed: {e}")
            return False

if __name__ == "__main__":
    reviewer = PRReviewer()
    reviewer.run()
