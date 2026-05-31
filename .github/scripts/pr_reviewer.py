import os
import sys
import requests
from github import Github, PullRequest
from openai import OpenAI

# Initialize GitHub and OpenAI clients
GITHUB_TOKEN = os.getenv("PAT")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
REPO_NAME = os.getenv("GITHUB_REPOSITORY")

g = None
openai_client = None
repo = None

if GITHUB_TOKEN and OPENAI_API_KEY and REPO_NAME:
    g = Github(GITHUB_TOKEN)
    openai_client = OpenAI(api_key=OPENAI_API_KEY)
    # Only get the repo if we are not running tests, avoiding real API calls with fake credentials
    if REPO_NAME != "fake_owner/fake_repo":
        repo = g.get_repo(REPO_NAME)
else:
    print("Missing required environment variables. Ensure PAT, OPENAI_API_KEY, and GITHUB_REPOSITORY are set.")
    if REPO_NAME != "fake_owner/fake_repo": # don't exit if testing
        sys.exit(1)

def get_prs_to_review(repo):
    """Retrieves and filters PRs to review."""
    open_prs = repo.get_pulls(state="open", base="main", sort="created", direction="asc")
    prs_to_review = []

    for pr in open_prs:
        if pr.draft:
            continue

        labels = [label.name.lower() for label in pr.get_labels()]
        if any(label in labels for label in ["wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"]):
            continue

        prs_to_review.append(pr)

    return prs_to_review

def check_ci_status(repo, pr):
    """Checks the CI status of the PR."""
    commit = repo.get_commit(pr.head.sha)
    statuses = commit.get_statuses()
    check_runs = commit.get_check_runs()

    all_success = True
    has_checks = False

    # Check classic statuses - we must only check the latest status per context
    latest_statuses = {}
    for status in statuses:
        if status.context not in latest_statuses:
            latest_statuses[status.context] = status

    for context, status in latest_statuses.items():
        has_checks = True
        if status.state in ["pending", "failure", "error"]:
            all_success = False
            break

    # Check GitHub Actions check runs
    for run in check_runs:
        has_checks = True
        # Exclude this action itself from failing the CI check if it's currently running
        if run.name == "Automated PR Reviewer":
            continue

        if run.status != "completed" or run.conclusion != "success":
            # If status is pending or failed or skipped
            all_success = False
            break

    return all_success and has_checks

def check_scope_limit(pr):
    """Checks if the PR exceeds the scope limit or touches core infrastructure."""
    files = pr.get_files()
    if files.totalCount > 30:
        return True, "PR modifies more than 30 files."

    core_infrastructure = ["Dockerfile", ".github/workflows/", "schema", "docker-compose"]
    for f in files:
        if any(core in f.filename for core in core_infrastructure):
            return True, f"PR modifies core infrastructure: {f.filename}"

    return False, ""

def review_code(pr):
    """Uses OpenAI to review the code."""
    files = pr.get_files()
    diff = ""
    for f in files:
        if f.patch:
            diff += f"--- {f.filename}\n+++ {f.filename}\n{f.patch}\n\n"

    if not diff:
        return True, "No code changes found."

    prompt = """
    You are an automated PR reviewer. Review the code diff provided by the user for a Pull Request.
    Adhere to a Zero Hallucination Policy: Do not invent linting rules or security vulnerabilities.
    Base every rejection on concrete, observable lines of code within the diff.

    Check for:
    1. Security Vulnerabilities: hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, insecure dependencies.
    2. Logic & Edge Cases: unhandled exceptions, resource/memory leaks, infinite loops, race conditions.
    3. Architectural Alignment: reject over-engineered solutions or unnecessary external dependencies.
    4. Test Coverage: verify new features or critical bug fixes are accompanied by tests in the diff.

    Respond with exactly two parts separated by '---':
    Part 1: The decision, either 'PASS' or 'FAIL'.
    Part 2: If PASS, a concise bulleted summary of changes for the PR timeline. If FAIL, a structural markdown comment detailing exact files/lines with issues and constructive feedback/remediation.
    """

    response = openai_client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": f"You are a Senior Release Automation and Code Quality AI Agent.\n{prompt}"},
            {"role": "user", "content": f"Diff to review:\n```diff\n{diff}\n```"}
        ],
        temperature=0.0
    )

    content = response.choices[0].message.content.strip()
    parts = content.split("---", 1)

    if len(parts) != 2:
        return False, "Failed to parse OpenAI response.\n\n" + content

    decision = parts[0].strip()
    feedback = parts[1].strip()

    return decision == "PASS", feedback

def handle_merge_conflict(pr):
    """Checks for merge conflicts."""
    if pr.mergeable_state == "dirty":
        return True
    return False

def main():
    prs = get_prs_to_review(repo)

    for pr in prs:
        print(f"Processing PR #{pr.number}: {pr.title}")

        # Check merge conflict
        if handle_merge_conflict(pr):
            pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
            continue

        # Check CI Status
        if not check_ci_status(repo, pr):
            pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
            continue

        # Check Scope Limit
        is_large, scope_msg = check_scope_limit(pr)
        if is_large:
            pr.create_issue_comment(f"🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.\n\nReason: {scope_msg}")
            pr.add_to_labels("needs-human-review")
            continue

        # Automated Code Review
        passed, feedback = review_code(pr)

        if passed:
            pr.create_issue_comment("✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n" + feedback)
            # Squash and Merge
            pr.merge(merge_method="squash")

            # Delete branch
            try:
                head_ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                head_ref.delete()
            except Exception as e:
                print(f"Failed to delete branch {pr.head.ref}: {e}")

            # Re-fetch PRs because branch state has changed and sequential processing is required
            print(f"Merged PR #{pr.number}. Re-evaluating queue...")
            main()
            return # Exit current loop to restart processing

        else:
            pr.create_issue_comment(feedback)
            pr.add_to_labels("changes-requested")
            continue

if __name__ == "__main__":
    main()
