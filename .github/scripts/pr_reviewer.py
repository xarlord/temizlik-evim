import os
import sys
import time
import requests
import json
from github import Github, GithubException
from openai import OpenAI

# Configuration
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY")

IGNORE_LABELS = {"wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"}

PROMPT = """
You are a Senior Release Automation and Code Quality AI Agent.
Analyze the following pull request diff for:
1. Security Vulnerabilities (hardcoded secrets, injection, etc.)
2. Logic & Edge Cases (unhandled exceptions, memory leaks, race conditions, infinite loops)
3. Architectural Alignment (conventions, no over-engineering)
4. Test Coverage (ensure appropriate unit/integration tests exist if new features or critical bugs are fixed)

Always output raw JSON with the following structure:
{
  "approved": boolean,
  "summary": "Concise, bulleted summary of changes",
  "issues": [
    {
      "file": "filename",
      "line": "line number or range",
      "description": "description of the issue",
      "remediation": "constructive feedback or remediation code blocks"
    }
  ]
}

Only reject if there are concrete issues in the diff (Zero Hallucination Policy). Do not invent issues.
"""

def get_repo():
    g = Github(GITHUB_TOKEN)
    return g.get_repo(GITHUB_REPOSITORY)

def has_blocking_comment(pr, marker_text):
    for comment in pr.get_issue_comments():
        if marker_text in comment.body:
            return True
    return False

def check_ci_status(pr):
    commits = list(pr.get_commits())
    if not commits:
        return "pending"
    last_commit = commits[-1]

    # Check check runs
    check_runs = last_commit.get_check_runs()
    all_success = True
    for run in check_runs:
        if run.name == "Automated PR Reviewer":
            continue
        if run.status != "completed":
            return "pending"
        if run.conclusion in ["failure", "cancelled", "timed_out", "action_required", "stale"]:
            return "failed"
        if run.conclusion == "skipped":
            return "skipped"
        if run.conclusion != "success":
            all_success = False

    # Check combined status for legacy
    combined_status = last_commit.get_combined_status()
    if combined_status.total_count > 0:
        if combined_status.state == "pending":
            return "pending"
        elif combined_status.state == "failure":
            return "failed"
        elif combined_status.state != "success":
            return "failed"

    return "success" if all_success else "pending"

def get_diff(pr):
    headers = {
        "Authorization": f"token {GITHUB_TOKEN}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def evaluate_diff(diff):
    client = OpenAI(api_key=OPENAI_API_KEY)
    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": diff}
        ]
    )
    return json.loads(response.choices[0].message.content)

def check_infrastructure_or_large_changes(pr):
    files = list(pr.get_files())
    if len(files) > 30:
        return True
    for f in files:
        filename = f.filename.lower()
        if "dockerfile" in filename or ".github/workflows" in filename or "schema" in filename:
            return True
    return False

def process_prs():
    repo = get_repo()

    while True:
        prs = repo.get_pulls(state="open", sort="created", direction="asc")

        merged_any = False
        for pr in prs:
            if pr.base.ref != repo.default_branch and pr.base.ref != "main":
                continue

            if pr.draft:
                continue

            labels = {label.name.lower() for label in pr.get_labels()}
            if set(labels).intersection(IGNORE_LABELS):
                continue

            print(f"Processing PR #{pr.number}")

            if pr.mergeable_state == "dirty" or pr.mergeable is False:
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            ci_status = check_ci_status(pr)
            if ci_status in ["pending", "failed", "skipped"]:
                if ci_status in ["failed", "skipped"]:
                    pr.add_to_labels("needs-human-review")

                marker = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_blocking_comment(pr, marker):
                    pr.create_issue_comment(marker)
                continue

            if check_infrastructure_or_large_changes(pr):
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            diff = get_diff(pr)
            if not diff.strip():
                continue # empty diff

            review_result = evaluate_diff(diff)

            if review_result.get("approved"):
                summary = review_result.get("summary", "No summary provided.")
                pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\n{summary}")

                pr.merge(merge_method="squash")

                # Delete branch
                try:
                    head_repo = pr.head.repo
                    if head_repo and head_repo.full_name == repo.full_name:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                except Exception as e:
                    print(f"Failed to delete branch for PR #{pr.number}: {e}")

                merged_any = True
                break # Break out of loop and re-fetch
            else:
                issues = review_result.get("issues", [])
                comment_body = "The automated review found the following issues that must be addressed:\n\n"
                for issue in issues:
                    file_name = issue.get("file", "unknown file")
                    line = issue.get("line", "unknown line")
                    desc = issue.get("description", "")
                    remediation = issue.get("remediation", "")
                    comment_body += f"**File:** `{file_name}`, **Line:** {line}\n"
                    comment_body += f"**Issue:** {desc}\n"
                    comment_body += f"**Remediation:**\n```\n{remediation}\n```\n\n"
                pr.create_issue_comment(comment_body)
                pr.add_to_labels("changes-requested")

        if not merged_any:
            break

if __name__ == "__main__":
    process_prs()
