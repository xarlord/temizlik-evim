import os
import json
import logging
import requests
from github import Github, GithubException
from openai import OpenAI

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

def get_pr_diff(pr, token):
    """Securely fetch PR diffs."""
    url = pr.url
    headers = {
        "Accept": "application/vnd.github.v3.diff",
        "Authorization": f"token {token}"
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.text
    else:
        logging.error(f"Failed to fetch diff: {response.status_code}")
        return None

def main():
    token = os.getenv("PAT")
    openai_key = os.getenv("OPENAI_API_KEY")
    repo_name = os.getenv("GITHUB_REPOSITORY")

    if not all([token, openai_key, repo_name]):
        logging.error("Missing required environment variables (PAT, OPENAI_API_KEY, GITHUB_REPOSITORY)")
        return

    g = Github(token)
    repo = g.get_repo(repo_name)
    openai_client = OpenAI(api_key=openai_key)

    while True:
        # Fetch open PRs targeting main branch, oldest first
        pull_requests = list(repo.get_pulls(state='open', base='main', sort='created', direction='asc'))

        # Filter PRs
        prs_to_process = []
        for pr in pull_requests:
            if pr.draft:
                continue
            labels = [label.name.lower() for label in pr.get_labels()]
            if any(l in labels for l in ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']):
                continue
            prs_to_process.append(pr)

        if not prs_to_process:
            logging.info("No more pull requests to process.")
            break

        merged_any = False

        for pr in prs_to_process:
            logging.info(f"Processing PR #{pr.number}: {pr.title}")

            # 1. CI Status Verification
            head_sha = pr.head.sha
            commits = repo.get_commit(head_sha)
            check_runs = commits.get_check_runs()
            statuses = commits.get_statuses()

            ci_failed = False
            ci_pending = False
            ci_checked = False

            for check in check_runs:
                if check.name == 'Automated PR Reviewer':
                    continue
                ci_checked = True
                if check.status != 'completed':
                    ci_pending = True
                elif check.conclusion not in ['success', 'neutral']:
                    ci_failed = True

            for status in statuses:
                if status.context == 'Automated PR Reviewer':
                    continue
                ci_checked = True
                if status.state == 'pending':
                    ci_pending = True
                elif status.state not in ['success']:
                    ci_failed = True

            if ci_pending or ci_failed:
                logging.info(f"PR #{pr.number} CI checks are Pending/Failed/Skipped.")
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                try:
                    pr.add_to_labels("needs-human-review")
                except GithubException as e:
                    logging.warning(f"Could not add label to PR #{pr.number}: {e}")
                continue

            # Check Merge Conflicts
            if pr.mergeable is False:
                logging.info(f"PR #{pr.number} has merge conflicts.")
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                try:
                    pr.add_to_labels("needs-human-review")
                except GithubException as e:
                    logging.warning(f"Could not add label to PR #{pr.number}: {e}")
                continue

            # Scope Limit Check
            files = pr.get_files()
            file_count = 0
            is_infra_change = False

            for f in files:
                file_count += 1
                fname = f.filename.lower()
                if "dockerfile" in fname or ".github/workflows" in fname or "schema" in fname:
                    is_infra_change = True

            if file_count > 30 or is_infra_change:
                logging.info(f"PR #{pr.number} exceeds scope limits.")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off.")
                try:
                    pr.add_to_labels("needs-human-review")
                except GithubException as e:
                    logging.warning(f"Could not add label to PR #{pr.number}: {e}")
                continue

            # Fetch Diff
            diff_text = get_pr_diff(pr, token)
            if not diff_text:
                continue

            # Automated Code Review via OpenAI
            system_prompt = """You are a Senior Release Automation and Code Quality AI Agent.
Analyze the following pull request diff and strictly output valid JSON. Always output raw JSON.
Your JSON must have this schema:
{
  "approved": boolean,
  "summary": "Concise summary of changes as bullet points.",
  "feedback": "Structural markdown detailing exact files and lines with issues. If approved, leave empty."
}
Criteria:
1. Security Vulnerabilities: Hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.
2. Logic & Edge Cases: Unhandled exceptions, resource leaks, infinite loops, race conditions.
3. Architectural Alignment: Match established conventions. Reject over-engineered solutions or unnecessary dependencies.
4. Test Coverage: New features/fixes must have appropriate unit/integration tests within the diff.

Zero Hallucination Policy: Base rejections ONLY on concrete, observable lines in the diff.
"""
            try:
                response = openai_client.chat.completions.create(
                    model="gpt-4-1106-preview",
                    response_format={ "type": "json_object" },
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": diff_text}
                    ]
                )

                review_result = json.loads(response.choices[0].message.content)
            except Exception as e:
                logging.error(f"Error calling OpenAI API: {e}")
                continue

            if review_result.get("approved"):
                summary = review_result.get("summary", "No summary provided.")
                comment_body = f"{summary}\n\n✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge."
                pr.create_issue_comment(comment_body)

                try:
                    pr.merge(merge_method="squash")
                    # Delete branch if on base repo
                    if pr.head.repo.full_name == repo.full_name:
                        head_ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        head_ref.delete()
                    merged_any = True
                    break # Break out to sequential merging
                except GithubException as e:
                    logging.error(f"Failed to merge PR #{pr.number}: {e}")
            else:
                feedback = review_result.get("feedback", "No feedback provided.")
                pr.create_issue_comment(f"❌ Automated Review Failed.\n\n{feedback}")
                try:
                    pr.add_to_labels("changes-requested")
                except GithubException as e:
                    logging.warning(f"Could not add label to PR #{pr.number}: {e}")

        if not merged_any:
            # If we looped through all PRs and didn't merge any, we are done
            break

if __name__ == "__main__":
    main()
