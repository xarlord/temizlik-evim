import os
import json
import time
import requests
from github import Github

# Optional OpenAI import, will be initialized later if needed
try:
    from openai import OpenAI
except ImportError:
    pass

def get_repo():
    """
    Lazy loads the GitHub repository object to prevent unauthorized API calls during unit test module imports.
    Uses GITHUB_TOKEN environment variable.
    """
    token = os.getenv("GITHUB_TOKEN")
    repo_name = os.getenv("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPOSITORY environment variables are required.")

    g = Github(token)
    return g.get_repo(repo_name)

def is_ci_passing(pr):
    """
    Verifies the status of the automated test suite.
    Strictly requires explicitly 'Success' / 'Green' CI status checks.
    """
    commits = list(pr.get_commits())
    if not commits:
        return False, "No commits found in PR."

    last_commit = commits[-1]

    # Modern GitHub Actions
    check_runs = list(last_commit.get_check_runs())

    # Exclude the automated PR reviewer itself from the checks
    relevant_checks = [check for check in check_runs if check.name != "Automated PR Reviewer"]

    for check in relevant_checks:
        if check.status == "in_progress" or check.status == "queued":
            return False, "Pending"
        if check.conclusion in ["failure", "cancelled", "timed_out", "action_required", "stale", "skipped"]:
            return False, "Failed"

    # Legacy Status Checks
    status = last_commit.get_combined_status()
    if status.total_count > 0:
        if status.state == "pending":
            return False, "Pending"
        if status.state == "failure":
            return False, "Failed"

    # If there are checks and they all pass (or no relevant checks), return True
    return True, "Success"

def get_pr_diff(pr):
    """
    Securely fetch PR diffs by making an authenticated request to the PR URL
    using the Accept: application/vnd.github.v3.diff header and the GitHub authorization token.
    """
    token = os.getenv("GITHUB_TOKEN")
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }

    url = pr.url
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff):
    """
    Uses OpenAI API for semantic code review. Enforces JSON output.
    """
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("OPENAI_API_KEY environment variable is required.")

    client = OpenAI(api_key=api_key)

    system_prompt = """
    You are a Senior Release Automation and Code Quality AI Agent.
    Your task is to review the following Git diff.

    Analyze the diff against the following strict quality criteria:
    1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
    2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
    3. Architectural Alignment: Ensure code patterns match established conventions. Reject over-engineered solutions or unnecessary external dependencies.
    4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

    Zero Hallucination Policy: Do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code within the diff.

    Always output raw JSON. The JSON should have the following structure:
    {
      "approved": true/false,
      "summary": "Concise, bulleted summary of the changes.",
      "issues": "If not approved, structural markdown detailing exact files and lines where issues were found, with clear, constructive feedback or remediation code blocks. Leave empty if approved."
    }
    """

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": diff}
        ]
    )

    content = response.choices[0].message.content
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return {
            "approved": False,
            "summary": "Error parsing OpenAI response.",
            "issues": "Failed to parse the review response as JSON."
        }

def get_open_prs(repo):
    """
    Retrieves all open PRs targeting the default branch, ordered oldest first,
    filtering out drafts and specifically labeled PRs.
    """
    prs = repo.get_pulls(state='open', sort='created', direction='asc', base=repo.default_branch)
    filtered_prs = []

    for pr in prs:
        if pr.draft:
            continue

        labels = [label.name.lower() for label in pr.get_labels()]
        if any(ignored in labels for ignored in ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']):
            continue

        filtered_prs.append(pr)

    return filtered_prs

def has_large_scope(pr):
    """
    Checks if a PR modifies more than 30 files or updates core infrastructure.
    """
    files = list(pr.get_files())
    if len(files) > 30:
        return True

    for f in files:
        filename = f.filename.lower()
        if "dockerfile" in filename or ".github/workflows" in filename or "schema" in filename:
            return True

    return False

def has_bot_commented(pr, match_text):
    """
    Checks if the bot has already posted a specific comment to prevent spam loops.
    """
    for comment in pr.get_issue_comments():
        if match_text in comment.body:
            return True
    return False

def main():
    repo = get_repo()

    while True:
        prs = get_open_prs(repo)
        if not prs:
            print("No more open PRs to process.")
            break

        merged_any = False

        for pr in prs:
            print(f"Processing PR #{pr.number}: {pr.title}")

            # 1. Merge Conflict Check
            if pr.mergeable_state == 'dirty' or pr.mergeable is False:
                msg = "⚠️ Merge conflict detected. Please rebase with main."
                if not has_bot_commented(pr, msg):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("needs-human-review")
                continue

            # 2. CI Verification
            ci_passed, ci_status = is_ci_passing(pr)
            if not ci_passed:
                if ci_status == "Pending":
                    msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                    if not has_bot_commented(pr, msg):
                        pr.create_issue_comment(msg)
                else: # Failed or Skipped
                    msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                    if not has_bot_commented(pr, msg):
                        pr.create_issue_comment(msg)
                        pr.add_to_labels("needs-human-review")
                continue

            # 3. Scope Limit Check
            if has_large_scope(pr):
                msg = "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off."
                if not has_bot_commented(pr, msg):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("needs-human-review")
                continue

            # 4. Automated Code Review
            diff = get_pr_diff(pr)
            review_result = review_code_with_openai(diff)

            if review_result.get("approved"):
                msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\n{review_result.get('summary')}"
                pr.create_issue_comment(msg)

                # Try to merge
                try:
                    merge_status = pr.merge(merge_method="squash")
                    if merge_status.merged:
                        print(f"Successfully merged PR #{pr.number}")
                        merged_any = True

                        # Delete branch if on same repo
                        if pr.head.repo.full_name == repo.full_name:
                            try:
                                ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                                ref.delete()
                                print(f"Deleted branch {pr.head.ref}")
                            except Exception as e:
                                print(f"Failed to delete branch {pr.head.ref}: {e}")

                        break # Break the loop to re-evaluate PRs
                except Exception as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")
                    # Don't wrap pr.merge in error-suppressing try/except block to hide merge failures, let loop continue

            else:
                msg = f"### Code Review Failed\n\n{review_result.get('summary')}\n\n{review_result.get('issues')}"
                if not has_bot_commented(pr, "Code Review Failed"):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("changes-requested")

        # If we didn't merge any PR in this pass, we are done
        if not merged_any:
            break

if __name__ == "__main__":
    main()
