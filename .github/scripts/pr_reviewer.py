import os
import sys
import json
import openai
from github import Github

def get_pr_diff(pr):
    diff = ""
    for file in pr.get_files():
        diff += f"File: {file.filename}\n"
        if file.patch:
            diff += f"{file.patch}\n"
        diff += "="*40 + "\n"
    return diff

def perform_review(pr):
    diff = get_pr_diff(pr)
    prompt = f"""
You are a Senior Release Automation and Code Quality AI Agent.
Analyze the following PR diff against these strict quality criteria:
1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. Architectural Alignment: Ensure code patterns match established repository conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

Zero Hallucination Policy: Base every rejection on concrete, observable lines of code within the diff.

Return the result as a strictly valid JSON object in the following format:
{{
  "approved": true or false,
  "summary": "Concise, bulleted summary of changes for the PR timeline (if approved, else empty)",
  "issues": "Structural markdown comment detailing the exact files and lines where issues were found, and providing clear, constructive feedback or remediation code blocks. Empty if approved."
}}

Diff:
{diff}
"""
    client = openai.OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    response = client.chat.completions.create(
        model="gpt-4o",
        messages=[{"role": "user", "content": prompt}],
        response_format={ "type": "json_object" }
    )

    result = json.loads(response.choices[0].message.content)
    return result

def get_open_prs(repo):
    """
    Fetches open PRs targeting main, filters out drafts and specifically labeled PRs,
    and returns them ordered sequentially (oldest first).
    """
    prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')

    filtered_prs = []
    for pr in prs:
        if pr.draft:
            continue

        labels = [label.name.lower() for label in pr.get_labels()]
        if any(label in ['wip', 'hold', 'do-not-merge'] for label in labels):
            continue

        filtered_prs.append(pr)

    return filtered_prs

def check_ci_status(repo, pr):
    """
    Checks the latest commit status for a PR.
    Returns True if successful, False otherwise.
    If pending/failed/skipped, comments and returns False.
    """
    last_commit = pr.get_commits().reversed[0]

    # Check if we already commented
    comments = list(pr.get_issue_comments())
    blocked_comment = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
    already_commented = any(c.body == blocked_comment for c in comments)

    # Get combined status
    status = last_commit.get_combined_status()

    # We check if there are no statuses (maybe CI not configured), or if it's explicitly green
    if status.state == 'pending' or status.state == 'failure' or status.state == 'error': # 'error' maps to failed
         if not already_commented:
             pr.create_issue_comment(blocked_comment)
         return False

    # Check checks api (GitHub Actions uses Check Runs)
    check_suites = last_commit.get_check_suites()
    for suite in check_suites:
        if suite.status != 'completed':
            if not already_commented:
                pr.create_issue_comment(blocked_comment)
            return False
        if suite.conclusion in ['failure', 'cancelled', 'timed_out', 'action_required', 'stale', 'skipped']:
            # For this exercise, treating 'skipped' as failure per requirements
            if not already_commented:
                pr.create_issue_comment(blocked_comment)
            return False

    return True

def check_scope(pr):
    """
    Checks if PR scope is too large (>30 files) or modifies core infrastructure.
    Returns True if scope is safe to review, False otherwise.
    """
    files = list(pr.get_files())

    if len(files) > 30:
        pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        return False

    core_infrastructure_patterns = [
        "dockerfile", ".github/workflows/", "schema", "infrastructure/", "terraform/", "kubernetes/"
    ]

    for file in files:
        filename = file.filename.lower()
        for pattern in core_infrastructure_patterns:
            if pattern in filename:
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                return False

    return True

def main():
    pat = os.environ.get("PAT")
    if not pat:
        print("Error: PAT environment variable not set.")
        sys.exit(1)

    g = Github(pat)
    # Assuming GITHUB_REPOSITORY is available in Actions environment
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not repo_name:
        print("Error: GITHUB_REPOSITORY environment variable not set. (This is a dry run or local test if missing)")
        sys.exit(1)

    repo = g.get_repo(repo_name)

    prs = get_open_prs(repo)
    print(f"Found {len(prs)} PRs to process.")

    for pr in prs:
        print(f"Processing PR #{pr.number}: {pr.title}")

        # Check mergeability (conflicts)
        if pr.mergeable_state == 'dirty' or pr.mergeable is False:
            pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
            continue

        if not check_ci_status(repo, pr):
            continue

        if not check_scope(pr):
            continue

        print(f"Performing review for PR #{pr.number}...")
        try:
            review_result = perform_review(pr)

            if review_result.get("approved"):
                summary = review_result.get("summary", "")
                comment_body = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\n{summary}"
                pr.create_issue_comment(comment_body)
                pr.merge(merge_method='squash')

                # Try to delete branch
                try:
                    ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                    ref.delete()
                    print(f"Deleted branch {pr.head.ref}")
                except Exception as e:
                    print(f"Could not delete branch {pr.head.ref}: {e}")

                # Re-evaluate next PRs because we merged this one
                # Stop processing to let CI re-evaluate next PRs based on the new main commit
                # and let the next cron job or workflow dispatch handle it.
                print("Merge successful. Breaking out to allow CI to re-run on subsequent PRs.")
                break
            else:
                issues = review_result.get("issues", "Issues found.")
                pr.create_issue_comment(issues)
                pr.add_to_labels("changes-requested")

        except Exception as e:
            print(f"Error reviewing PR #{pr.number}: {e}")
            pr.create_issue_comment(f"⚠️ Error occurred during automated review: {e}")

if __name__ == "__main__":
    main()
