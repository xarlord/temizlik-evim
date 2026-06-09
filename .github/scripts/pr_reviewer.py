import os
import sys
import json
import requests
from github import Github
from openai import OpenAI

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
REPO_NAME = os.environ.get("GITHUB_REPOSITORY")

IGNORE_LABELS = {"wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"}

def check_ci_status(pr):
    """
    Returns (True, "Success") if CI is green.
    Returns (False, status) if blocked (Pending/Failed/Skipped).
    """
    last_commit = pr.get_commits().reversed[0]

    # Gather statuses and check runs
    statuses = list(last_commit.get_statuses())
    check_runs = list(last_commit.get_check_runs())

    for check_run in check_runs:
        if check_run.name == "Automated PR Reviewer":
            continue

        status = check_run.status
        conclusion = check_run.conclusion

        if status in ["queued", "in_progress"]:
            return False, "Pending"
        if conclusion in ["failure", "timed_out", "action_required"]:
            return False, "Failed"
        if conclusion in ["skipped", "cancelled"]:
            return False, "Skipped"

    for status in statuses:
        if status.context == "Automated PR Reviewer":
            continue

        state = status.state
        if state == "pending":
            return False, "Pending"
        if state in ["error", "failure"]:
            return False, "Failed"

    return True, "Success"

def get_pr_diff(pr_url, token):
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr_url, headers=headers)
    response.raise_for_status()
    return response.text

def analyze_diff(diff):
    client = OpenAI(api_key=OPENAI_API_KEY)

    system_prompt = """
You are a Senior Release Automation and Code Quality AI Agent.
Review the following diff based on these criteria:
1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. Architectural Alignment: Ensure code patterns match established repository conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

Always output raw JSON.
The JSON must follow this structure:
{
  "approved": true/false,
  "summary": "Concise bulleted summary of the changes.",
  "issues": [
    {
      "file": "filename",
      "line": 123,
      "description": "Description of the issue.",
      "remediation": "Constructive feedback or remediation code block."
    }
  ]
}
"""

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Here is the diff:\n{diff}"}
        ]
    )

    return json.loads(response.choices[0].message.content)

def main():
    if not GITHUB_TOKEN or not REPO_NAME:
        print("Missing environment variables.")
        sys.exit(1)

    g = Github(GITHUB_TOKEN)
    repo = g.get_repo(REPO_NAME)

    while True:
        prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')
        merged_any = False

        for pr in prs:
            if pr.draft:
                continue

            labels = {l.name for l in pr.get_labels()}
            if labels.intersection(IGNORE_LABELS):
                continue

            print(f"Processing PR #{pr.number}")

            # Step 2: CI Verification
            ci_passed, ci_status = check_ci_status(pr)
            if not ci_passed:
                print(f"PR #{pr.number} CI blocked: {ci_status}")
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
                continue

            print(f"PR #{pr.number} CI passed.")

            # Step 3: Fetch Diff & Check Merge Conflicts
            if not pr.mergeable:
                print(f"PR #{pr.number} has merge conflicts.")
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            files = list(pr.get_files())
            if len(files) > 30 or any("Dockerfile" in f.filename or ".github/workflows" in f.filename for f.filename in files):
                print(f"PR #{pr.number} is too large or modifies infra.")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            try:
                diff = get_pr_diff(pr.url, GITHUB_TOKEN)
            except Exception as e:
                print(f"Failed to fetch diff for PR #{pr.number}: {e}")
                continue

            # Step 4: AI Review
            try:
                review = analyze_diff(diff)
            except Exception as e:
                print(f"Failed to analyze diff for PR #{pr.number}: {e}")
                continue

            # Step 5: Decision Matrix
            if review.get("approved"):
                summary = review.get("summary", "No summary provided.")
                pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary\n{summary}")

                try:
                    pr.merge(merge_method='squash')
                    print(f"PR #{pr.number} merged successfully.")

                    # Delete branch if it belongs to the same repo
                    head = pr.head
                    if head.repo.full_name == repo.full_name:
                        head.repo.get_git_ref(f"heads/{head.ref}").delete()
                        print(f"Deleted branch {head.ref}")

                    merged_any = True
                    break # Break out to fetch from scratch to ensure sequential merging safety
                except Exception as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")
                    pr.create_issue_comment("⚠️ Failed to merge automatically. Needs human review.")
                    pr.add_to_labels("needs-human-review")
            else:
                issues = review.get("issues", [])
                comment_body = "❌ Automated Code Review failed. Please address the following issues:\n\n"
                for issue in issues:
                    comment_body += f"- **File**: `{issue.get('file', 'N/A')}`\n"
                    if issue.get('line'):
                        comment_body += f"  **Line**: {issue['line']}\n"
                    comment_body += f"  **Issue**: {issue.get('description', '')}\n"
                    if issue.get('remediation'):
                        comment_body += f"  **Remediation**: \n```\n{issue['remediation']}\n```\n"

                pr.create_issue_comment(comment_body)
                pr.add_to_labels("changes-requested")

        if not merged_any:
            break

if __name__ == "__main__":
    main()
