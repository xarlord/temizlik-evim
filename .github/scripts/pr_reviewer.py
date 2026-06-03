import os
import sys
import requests
from github import Github, GithubException
from openai import OpenAI

def setup_clients():
    github_token = os.environ.get("GITHUB_TOKEN")
    openai_api_key = os.environ.get("OPENAI_API_KEY")
    repo_name = os.environ.get("GITHUB_REPOSITORY")

    if not github_token:
        print("GITHUB_TOKEN is not set.")
        sys.exit(1)
    if not openai_api_key:
        print("OPENAI_API_KEY is not set.")
        sys.exit(1)
    if not repo_name:
        print("GITHUB_REPOSITORY is not set.")
        sys.exit(1)

    gh = Github(github_token)
    try:
        repo = gh.get_repo(repo_name)
    except GithubException as e:
        print(f"Failed to get repo {repo_name}: {e}")
        sys.exit(1)

    openai_client = OpenAI(api_key=openai_api_key)

    return repo, openai_client

def get_prs_to_review(repo):
    open_prs = repo.get_pulls(state="open", sort="created", direction="asc", base="main")

    prs_to_review = []
    ignore_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

    for pr in open_prs:
        if pr.draft:
            continue

        pr_labels = {label.name.lower() for label in pr.get_labels()}
        if ignore_labels.intersection(pr_labels):
            continue

        prs_to_review.append(pr)

    return prs_to_review

def check_ci_status(repo, pr):
    # Get the latest commit of the PR
    commits = pr.get_commits()
    if commits.totalCount == 0:
        return False, "No commits found in PR."
    last_commit = commits[commits.totalCount - 1]

    # Get statuses and check runs
    statuses = last_commit.get_statuses()
    check_runs = last_commit.get_check_runs()

    # We want to ignore "Automated PR Reviewer" check run itself
    # A PR might not have any statuses, but let's assume if it has none, it might be pending or not run.
    # However, to strictly require CI status to be success, we must have at least one successful check.
    has_checks = False
    all_success = True

    for status in statuses:
        if status.context == "Automated PR Reviewer":
            continue
        has_checks = True
        if status.state != "success":
            all_success = False
            break

    for check_run in check_runs:
        if check_run.name == "Automated PR Reviewer":
            continue
        has_checks = True
        if check_run.conclusion != "success" and check_run.status != "completed":
            all_success = False
            break
        if check_run.conclusion != "success":
            all_success = False
            break

    if not has_checks:
        return False, "❌ Merge blocked: No CI/CD pipeline checks found."

    if not all_success:
        return False, "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."

    return True, "CI checks passed."

def check_scope(pr):
    if pr.changed_files > 30:
        return False, "🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off."

    core_infra_files = ['Dockerfile', 'docker-compose.yml', '.github/workflows/', 'schema.sql']
    files = pr.get_files()
    for f in files:
        for infra_file in core_infra_files:
            if infra_file in f.filename:
                return False, "🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off."

    return True, "Scope is acceptable."

def check_mergeable(pr):
    if pr.mergeable is False:
        return False, "⚠️ Merge conflict detected. Please rebase with main."
    return True, "Mergeable."

def perform_openai_review(openai_client, pr, github_token):
    # Fetch diff securely
    headers = {
        'Authorization': f'token {github_token}',
        'Accept': 'application/vnd.github.v3.diff'
    }
    response = requests.get(pr.url, headers=headers)
    if response.status_code != 200:
        return False, "Failed to fetch PR diff."

    diff_text = response.text
    if not diff_text.strip():
        return True, "No changes in diff."

    prompt = f"""
    You are an automated PR reviewer. Review the following code diff against these criteria:
    1. Security Vulnerabilities: Look for hardcoded secrets, injection vectors, etc.
    2. Logic & Edge Cases: Check for exceptions, memory leaks, infinite loops.
    3. Architectural Alignment: Ensure no over-engineered solutions or unnecessary dependencies.
    4. Test Coverage: Verify new features/fixes have tests.

    If the code violates ANY of these criteria, respond exactly with "REJECT" on the first line, followed by a structural markdown comment detailing the files, lines, and constructive feedback on subsequent lines.
    If the code passes all criteria, respond exactly with "APPROVE" on the first line, followed by a bulleted summary of changes.

    Diff:
    {diff_text}
    """

    try:
        completion = openai_client.chat.completions.create(
            model="gpt-4",
            messages=[
                {"role": "system", "content": "You are a Senior Release Automation and Code Quality AI Agent."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.0
        )
        result = completion.choices[0].message.content.strip()
    except Exception as e:
        return False, f"Failed to call OpenAI API: {str(e)}"

    lines = result.split('\n')
    decision = lines[0].strip().upper()
    feedback = '\n'.join(lines[1:]).strip()

    if decision == "APPROVE":
        return True, feedback
    else:
        return False, feedback

def process_prs():
    repo, openai_client = setup_clients()
    github_token = os.environ.get("GITHUB_TOKEN")

    while True:
        prs = get_prs_to_review(repo)
        if not prs:
            print("No PRs left to review.")
            break

        merged_any = False

        for pr in prs:
            print(f"Processing PR #{pr.number}")

            ci_passed, ci_msg = check_ci_status(repo, pr)
            if not ci_passed:
                print(f"PR #{pr.number}: CI failed. {ci_msg}")
                pr.create_issue_comment(ci_msg)
                pr.add_to_labels("needs-human-review")
                continue

            mergeable, merge_msg = check_mergeable(pr)
            if not mergeable:
                print(f"PR #{pr.number}: Merge conflict. {merge_msg}")
                pr.create_issue_comment(merge_msg)
                pr.add_to_labels("needs-human-review")
                continue

            scope_ok, scope_msg = check_scope(pr)
            if not scope_ok:
                print(f"PR #{pr.number}: Scope issue. {scope_msg}")
                pr.create_issue_comment(scope_msg)
                pr.add_to_labels("needs-human-review")
                continue

            # Perform AI Review
            review_passed, review_feedback = perform_openai_review(openai_client, pr, github_token)

            if review_passed:
                approval_msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{review_feedback}"
                pr.create_issue_comment(approval_msg)

                try:
                    pr.merge(merge_method="squash")
                    print(f"Successfully merged PR #{pr.number}")
                    merged_any = True

                    # Delete branch
                    branch_name = pr.head.ref
                    if pr.head.repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{branch_name}")
                            ref.delete()
                            print(f"Deleted branch {branch_name}")
                        except GithubException as e:
                            print(f"Could not delete branch {branch_name}: {e}")
                except GithubException as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")
            else:
                rejection_msg = f"❌ Automated Review Failed.\n\n{review_feedback}"
                pr.create_issue_comment(rejection_msg)
                pr.add_to_labels("changes-requested")
                print(f"Rejected PR #{pr.number}")

            if merged_any:
                break

        # If we merged a PR, codebase state changed. We must re-fetch and evaluate remaining PRs.
        if not merged_any:
            break

if __name__ == "__main__":
    process_prs()
