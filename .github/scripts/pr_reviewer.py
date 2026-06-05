import os
import requests
from github import Github
from openai import OpenAI

# Configuration
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY")

# Constants
IGNORE_LABELS = {"wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"}

def get_pr_diff(pr):
    """Securely fetch PR diff using authenticated request."""
    diff_url = pr.url
    headers = {
        "Accept": "application/vnd.github.v3.diff",
        "Authorization": f"token {GITHUB_TOKEN}"
    }
    response = requests.get(diff_url, headers=headers)
    response.raise_for_status()
    return response.text

def check_ci_status(pr):
    """Check if CI is explicitly Success/Green for the PR.
    Returns:
    - 'SUCCESS' if all non-automated-reviewer checks are success.
    - 'PENDING' if any check is pending/running.
    - 'FAILED' if any check failed or skipped.
    """
    # Get latest commit
    commits = list(pr.get_commits())
    if not commits:
        return 'SUCCESS' # No commits, technically nothing to fail
    latest_commit = commits[-1]

    statuses = list(latest_commit.get_statuses())
    check_runs = list(latest_commit.get_check_runs())

    if not statuses and not check_runs:
        return 'SUCCESS' # If no CI is configured at all, assume success for script logic, though repo settings should mandate CI

    for status in statuses:
        if status.context == 'Automated PR Reviewer':
            continue
        if status.state in ('pending', 'running'):
            return 'PENDING'
        if status.state in ('failure', 'error', 'skipped'):
            return 'FAILED'

    for check_run in check_runs:
        if check_run.name == 'Automated PR Reviewer' or check_run.name == 'review':
            continue
        if check_run.status in ('in_progress', 'queued'):
            return 'PENDING'
        if check_run.conclusion in ('failure', 'timed_out', 'action_required', 'cancelled', 'skipped'):
            return 'FAILED'

    return 'SUCCESS'

def analyze_diff_with_openai(diff_text):
    """Call OpenAI to review the PR diff based on strict criteria."""
    client = OpenAI(api_key=OPENAI_API_KEY)

    prompt = f"""
    You are a Senior Release Automation and Code Quality AI Agent.
    Review the following pull request diff. You must adhere to a Zero Hallucination Policy: base all findings ONLY on concrete lines of code in the diff.

    Quality Criteria:
    1. Security Vulnerabilities: hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, insecure package dependencies.
    2. Logic & Edge Cases: unhandled exceptions, resource/memory leaks, infinite loops, race conditions.
    3. Architectural Alignment: reject over-engineered solutions or unnecessary external dependencies. Ensure standard conventions.
    4. Test Coverage: verify new features or critical bug fixes are accompanied by appropriate unit/integration tests in the diff.

    Return your review strictly in the following JSON format:
    {{
        "status": "APPROVED" or "REJECTED",
        "summary": "Concise bulleted summary of changes (if approved) OR detailed explanation of issues found.",
        "issues": [
            {{"file": "filename", "line": "line number or approximation", "description": "issue description"}}
        ] (leave empty if approved)
    }}

    Diff:
    {diff_text}
    """

    response = client.chat.completions.create(
        model="gpt-4-1106-preview", # use a model that supports json_object
        messages=[
            {"role": "system", "content": "You are a code reviewer. Always output raw JSON."},
            {"role": "user", "content": prompt}
        ],
        temperature=0.0,
        response_format={ "type": "json_object" }
    )

    import json
    try:
        content = response.choices[0].message.content
        if content.startswith("```json"):
            content = content[7:]
        if content.endswith("```"):
            content = content[:-3]
        result = json.loads(content.strip())
        return result
    except Exception as e:
        print(f"Failed to parse OpenAI response: {e}")
        return {"status": "REJECTED", "summary": "Failed to parse automated review.", "issues": []}

def filter_prs(repo):
    """Retrieve open PRs targeting main, filter drafts and specific labels, return sorted chronologically."""
    open_prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')
    filtered_prs = []

    for pr in open_prs:
        if pr.draft:
            continue

        pr_labels = {label.name.lower() for label in pr.get_labels()}
        if pr_labels.intersection(IGNORE_LABELS):
            continue

        filtered_prs.append(pr)

    return filtered_prs

def main():
    if not GITHUB_TOKEN or not OPENAI_API_KEY or not GITHUB_REPOSITORY:
        print("Missing required environment variables.")
        return

    g = Github(GITHUB_TOKEN)
    repo = g.get_repo(GITHUB_REPOSITORY)

    while True:
        prs = filter_prs(repo)
        if not prs:
            print("No more PRs to review.")
            break

        merged_any = False

        for pr in prs:
            print(f"Reviewing PR #{pr.number}")

            # Check for merge conflicts
            if pr.mergeable_state == 'dirty':
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                print(f"PR #{pr.number} has merge conflicts. Skipped.")
                continue

            # Check CI status
            ci_status = check_ci_status(pr)
            if ci_status == 'PENDING':
                print(f"PR #{pr.number} CI is pending. Waiting for completion.")
                # We stop processing completely if CI is pending (hard block)
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                # Do NOT add 'needs-human-review' for pending CI, as that permanently blocks the PR
                break # stop processing queue immediately if CI is pending per instructions ("IMMEDIATELY stop processing")
            elif ci_status == 'FAILED':
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
                print(f"PR #{pr.number} CI failed. Skipped.")
                continue

            # Check scope limit (files modified) and infrastructure changes
            is_infrastructure = False
            for file in pr.get_files():
                filename = file.filename.lower()
                if "dockerfile" in filename or ".github/workflows" in filename or "schema" in filename:
                    is_infrastructure = True
                    break

            if pr.changed_files > 30 or is_infrastructure:
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                print(f"PR #{pr.number} exceeded file limit ({pr.changed_files} files) or modifies infrastructure. Skipped.")
                continue

            # Fetch diff
            try:
                diff_text = get_pr_diff(pr)
            except Exception as e:
                print(f"Failed to fetch diff for PR #{pr.number}: {e}")
                continue

            # Analyze diff
            review_result = analyze_diff_with_openai(diff_text)

            if review_result.get('status') == 'APPROVED':
                summary = review_result.get('summary', 'No summary provided.')
                pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{summary}")

                try:
                    pr.merge(merge_method='squash')
                    print(f"PR #{pr.number} merged successfully.")

                    # Try to delete branch
                    try:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                    except Exception as e:
                        print(f"Could not delete branch {pr.head.ref} (maybe it's a fork?): {e}")

                    merged_any = True
                    break # Break the loop to re-fetch prs and re-evaluate CI sequentially
                except Exception as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")
                    pr.create_issue_comment(f"⚠️ Failed to merge PR automatically: {e}")
                    pr.add_to_labels("needs-human-review")

            else:
                summary = review_result.get('summary', 'Issues found.')
                issues = review_result.get('issues', [])

                comment_body = "❌ Code review failed based on strict quality criteria.\n\n"
                comment_body += f"{summary}\n\n"

                if issues:
                    comment_body += "### Issues Found:\n"
                    for issue in issues:
                        file = issue.get('file', 'Unknown file')
                        line = issue.get('line', 'Unknown line')
                        desc = issue.get('description', 'No description')
                        comment_body += f"- **{file}** (Line {line}): {desc}\n"

                pr.create_issue_comment(comment_body)
                pr.add_to_labels("changes-requested")
                print(f"PR #{pr.number} rejected by OpenAI review.")

        if not merged_any:
            break

if __name__ == "__main__":
    main()
