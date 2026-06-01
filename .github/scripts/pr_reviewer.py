import os
import sys
import requests
from github import Github, GithubException
from openai import OpenAI

def get_open_prs(repo):
    """
    Retrieves all open PRs targeting 'main', filtering out drafts and specific labels,
    ordered chronologically (oldest first).
    """
    ignore_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}
    pulls = repo.get_pulls(state='open', sort='created', direction='asc', base='main')

    filtered_prs = []
    for pr in pulls:
        if pr.draft:
            continue

        pr_labels = {label.name.lower() for label in pr.get_labels()}
        if ignore_labels.intersection(pr_labels):
            continue

        filtered_prs.append(pr)

    return filtered_prs

def check_ci_status(repo, pr):
    """
    Checks the CI status of the PR's latest commit.
    Returns True if all explicit required checks (excluding 'Automated PR Reviewer') are successful.
    Returns False otherwise.
    """
    commit = repo.get_commit(pr.head.sha)
    statuses = commit.get_statuses()
    check_runs = commit.get_check_runs()

    # We will aggregate states
    states = []

    # Check statuses
    for status in statuses:
        if status.context != 'Automated PR Reviewer':
            states.append(status.state)

    # Check runs
    for run in check_runs:
        if run.name != 'Automated PR Reviewer':
            if run.status == 'completed':
                if run.conclusion == 'success':
                    states.append('success')
                else:
                    states.append('failure')
            else:
                states.append('pending')

    if not states:
        return True # If there are no checks at all, we'll allow it (could be a repo without CI configured)

    for state in states:
        if state != 'success':
            return False

    return True

def is_large_scope(pr):
    """
    Checks if PR modifies > 30 files or touches core infra.
    """
    if pr.changed_files > 30:
        return True

    core_infra_paths = ['dockerfile', '.github/workflows/', 'schema']

    for file in pr.get_files():
        filename = file.filename.lower()
        for path in core_infra_paths:
            if path in filename:
                return True

    return False

def fetch_pr_diff(pr, github_token):
    url = pr.url
    headers = {
        'Authorization': f'token {github_token}',
        'Accept': 'application/vnd.github.v3.diff'
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.text
    else:
        print(f"Failed to fetch diff for PR #{pr.number}")
        return None

def analyze_with_openai(diff, openai_client):
    prompt = f"""
You are a Senior Release Automation and Code Quality AI Agent acting as an autonomous gatekeeper.
Review the following PR diff against these strict criteria:
1. Security Vulnerabilities: hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, insecure dependencies.
2. Logic & Edge Cases: unhandled exceptions, resource/memory leaks, infinite loops, race conditions.
3. Architectural Alignment: code patterns match conventions, no over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: new features or critical bug fixes must be accompanied by appropriate unit or integration tests within the diff.

Zero Hallucination Policy: Do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code within the diff.

Diff:
```diff
{diff}
```

Respond STRICTLY in the following JSON format:
{{
  "pass": true or false,
  "summary": "Concise bulleted summary of the changes for the PR timeline (if pass=true) OR detailed structural markdown detailing exact files and lines where issues were found (if pass=false)"
}}
"""
    try:
        response = openai_client.chat.completions.create(
            model="gpt-4o",
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": "You are a Senior Release Automation and Code Quality AI Agent."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.0
        )
        content = response.choices[0].message.content
        import json
        return json.loads(content)
    except Exception as e:
        print(f"OpenAI API error: {e}")
        return None


def run_reviewer():
    github_token = os.environ.get('GITHUB_TOKEN')
    openai_api_key = os.environ.get('OPENAI_API_KEY')
    repo_name = os.environ.get('GITHUB_REPOSITORY')

    if not github_token:
        print("Error: GITHUB_TOKEN environment variable not set.")
        sys.exit(1)

    if not repo_name:
        print("Error: GITHUB_REPOSITORY environment variable not set.")
        sys.exit(1)

    g = Github(github_token)
    try:
        repo = g.get_repo(repo_name)
    except GithubException as e:
        print(f"Error accessing repository {repo_name}: {e}")
        sys.exit(1)

    openai_client = OpenAI(api_key=openai_api_key) if openai_api_key else None

    while True:
        prs = get_open_prs(repo)
        if not prs:
            print("No eligible open Pull Requests found.")
            break

        merged_any = False
        for pr in prs:
            print(f"Processing PR #{pr.number}: {pr.title}")

            # 1. CI Status checks
            if not check_ci_status(repo, pr):
                print(f"PR #{pr.number} CI is pending/failed/skipped. Blocking merge.")
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                continue

            # 2. Merge conflict detection
            if pr.mergeable is False:
                print(f"PR #{pr.number} has merge conflicts.")
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                continue

            # 3. Large scope detection
            if is_large_scope(pr):
                print(f"PR #{pr.number} is a large scope/infra change.")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
                try:
                    pr.add_to_labels("needs-human-review")
                except GithubException:
                    pass # Label might not exist, ignore
                continue

            # 4. Fetch diff and use OpenAI
            if not openai_client:
                print("Cannot analyze diff without OpenAI API Key.")
                continue

            diff = fetch_pr_diff(pr, github_token)
            if not diff:
                continue

            analysis = analyze_with_openai(diff, openai_client)
            if not analysis:
                print(f"Failed to get analysis for PR #{pr.number}")
                continue

            # 5. Comment/Merge/Label based on response
            passed = analysis.get("pass", False)
            summary = analysis.get("summary", "")

            if passed:
                print(f"PR #{pr.number} passed review. Merging.")
                pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary of changes:\n{summary}")

                try:
                    pr.merge(merge_method='squash')
                    print(f"Successfully merged PR #{pr.number}")

                    # Delete the feature branch post-merge
                    head_ref = pr.head.ref
                    try:
                        ref = repo.get_git_ref(f"heads/{head_ref}")
                        ref.delete()
                        print(f"Deleted branch {head_ref}")
                    except GithubException as e:
                        print(f"Failed to delete branch {head_ref}: {e}")

                    # Re-evaluate subsequent PRs sequentially
                    merged_any = True
                    break

                except GithubException as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")
                    pr.create_issue_comment(f"⚠️ Failed to merge automatically. Error: {e}")

            else:
                print(f"PR #{pr.number} failed review.")
                pr.create_issue_comment(f"❌ Automated Review Failed.\n\n{summary}")
                try:
                    pr.add_to_labels("changes-requested")
                except GithubException:
                    pass

        # If we didn't merge any PR in this pass, we are done
        if not merged_any:
            break

if __name__ == '__main__':
    run_reviewer()
