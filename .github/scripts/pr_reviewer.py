import os
import sys
import requests
import json
from github import Github, GithubException
from openai import OpenAI

IGNORE_LABELS = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

SYSTEM_PROMPT = """You are a Senior Release Automation and Code Quality AI Agent.
Your task is to review the following PR diff against strict quality criteria:
1. Security Vulnerabilities: Look for hardcoded secrets, injection vectors, etc.
2. Logic & Edge Cases: Unhandled exceptions, resource leaks, infinite loops, race conditions.
3. Architectural Alignment: Match established repo conventions. Reject over-engineering.
4. Test Coverage: Ensure new features or critical bug fixes have appropriate tests within the diff.

Zero Hallucination Policy: Base every rejection on concrete, observable lines of code within the diff.

Always output raw JSON. The response must be a JSON object with the following schema:
{
  "approved": boolean,
  "summary": "A concise, bulleted summary of the changes for the PR timeline if approved, or a summary of issues.",
  "issues": [
    {
      "file": "filename",
      "line": "line number or description",
      "description": "Constructive feedback or remediation code blocks"
    }
  ]
}
"""

def setup_clients():
    """Initializes and returns GitHub and OpenAI clients."""
    github_token = os.environ.get("PAT")
    openai_api_key = os.environ.get("OPENAI_API_KEY")
    github_repository = os.environ.get("GITHUB_REPOSITORY")

    if not github_token:
        print("Error: PAT environment variable is missing.")
        sys.exit(1)

    if not openai_api_key:
        print("Error: OPENAI_API_KEY environment variable is missing.")
        sys.exit(1)

    if not github_repository:
        print("Error: GITHUB_REPOSITORY environment variable is missing.")
        sys.exit(1)

    gh = Github(github_token)
    repo = gh.get_repo(github_repository)
    openai_client = OpenAI(api_key=openai_api_key)

    return gh, repo, openai_client

def check_ci_status(repo, pr):
    """Checks if CI is explicitly 'Success'/'Green'."""
    commit = repo.get_commit(pr.head.sha)

    # Check commit statuses
    statuses = commit.get_statuses()
    for status in statuses:
        if status.context == 'Automated PR Reviewer':
            continue
        if status.state in ['pending', 'failure', 'error']:
            return False, status.state

    # Check check runs
    check_suites = commit.get_check_suites()
    for suite in check_suites:
        for run in suite.get_check_runs():
            if run.name == 'Automated PR Reviewer' or run.app.name == 'Automated PR Reviewer':
                continue
            if run.status != 'completed' or run.conclusion not in ['success', 'neutral']:
                if run.status != 'completed' or run.conclusion in ['failure', 'cancelled', 'timed_out', 'action_required', 'stale', 'startup_failure', 'skipped']:
                    return False, f"{run.status}/{run.conclusion}"

    return True, "success"

def check_scope(pr):
    """Checks if PR is too large or modifies core infrastructure."""
    files = list(pr.get_files())

    if len(files) > 30:
        return False, "Modifies more than 30 files"

    for f in files:
        filename = f.filename.lower()
        if "dockerfile" in filename or ".github/workflows" in filename or "schema" in filename:
            return False, f"Modifies core infrastructure ({f.filename})"

    return True, "Scope is acceptable"

def fetch_pr_diff(pr, token):
    """Securely fetches PR diff."""
    url = pr.url
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code(diff, openai_client):
    """Uses OpenAI to review the diff."""
    response = openai_client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Review this PR diff:\n\n{diff}"}
        ]
    )
    return json.loads(response.choices[0].message.content)

def get_prs_to_review(repo):
    """Fetches and filters PRs to review, sorted oldest first."""
    open_prs = repo.get_pulls(state='open', sort='created', direction='asc')
    default_branch = repo.default_branch

    prs_to_review = []
    for pr in open_prs:
        if pr.base.ref != default_branch:
            continue

        if pr.draft:
            continue

        labels = {label.name.lower() for label in pr.get_labels()}
        if labels.intersection(IGNORE_LABELS):
            continue

        prs_to_review.append(pr)

    return prs_to_review

def main():
    gh, repo, openai_client = setup_clients()
    print("Clients initialized successfully.")

    while True:
        prs = get_prs_to_review(repo)
        if not prs:
            print("No PRs to review. Exiting.")
            break

        pr_merged_in_this_loop = False

        for pr in prs:
            print(f"Processing PR #{pr.number}: {pr.title}")

            # 1. CI checks
            ci_passed, ci_state = check_ci_status(repo, pr)
            if not ci_passed:
                print(f"PR #{pr.number} failed CI check ({ci_state}). Blocking.")

                # Prevent spam loops by checking if we already commented this
                existing_comments = [c.body for c in pr.get_issue_comments()]
                already_commented = any("Merge blocked: CI/CD pipeline must pass completely" in body for body in existing_comments)

                if not already_commented:
                    pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")

                pr.add_to_labels("needs-human-review")
                continue

            # 2. Scope/Conflict Checks
            if pr.mergeable_state == "dirty":
                print(f"PR #{pr.number} has merge conflicts.")
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            scope_passed, scope_reason = check_scope(pr)
            if not scope_passed:
                print(f"PR #{pr.number} failed scope check: {scope_reason}")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            # 3. Review
            try:
                diff = fetch_pr_diff(pr, os.environ.get("PAT"))
            except Exception as e:
                print(f"Failed to fetch diff for PR #{pr.number}: {e}")
                continue

            try:
                review_result = review_code(diff, openai_client)
            except Exception as e:
                print(f"Failed to get review for PR #{pr.number}: {e}")
                continue

            # 4. Decision & Execution
            if review_result.get("approved"):
                summary = review_result.get("summary", "No summary provided.")
                comment_body = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\n{summary}"
                pr.create_issue_comment(comment_body)

                try:
                    pr.merge(merge_method="squash")
                    print(f"Merged PR #{pr.number}")

                    # Delete branch if on base repo
                    if pr.head.repo.full_name == repo.full_name:
                        try:
                            head_ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            head_ref.delete()
                            print(f"Deleted branch {pr.head.ref}")
                        except GithubException as e:
                            print(f"Failed to delete branch {pr.head.ref}: {e}")

                    pr_merged_in_this_loop = True
                    break # Break to re-fetch the list
                except GithubException as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")
            else:
                issues = review_result.get("issues", [])
                comment_body = "❌ **Automated Review Failed**\n\nThe following issues were found:\n"
                for issue in issues:
                    comment_body += f"\n- **File:** `{issue.get('file', 'N/A')}`\n  **Line:** {issue.get('line', 'N/A')}\n  **Issue:** {issue.get('description', 'N/A')}\n"

                pr.create_issue_comment(comment_body)
                pr.add_to_labels("changes-requested")

        if not pr_merged_in_this_loop:
            # No PRs were merged in this iteration, so we are done
            break

if __name__ == "__main__":
    main()
