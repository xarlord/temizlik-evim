import os
import re
import json
import requests
from github import Github, GithubException
from openai import OpenAI

def get_repo():
    """Lazy loads the GitHub repository object."""
    github_token = os.environ.get("GITHUB_TOKEN")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not github_token or not repo_name:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPOSITORY must be set")
    g = Github(github_token)
    return g.get_repo(repo_name)

def get_open_prs_chronological(repo):
    """Fetches open PRs chronologically targeting the default branch, filtering out drafts and specific labels."""
    open_prs = repo.get_pulls(state='open', base=repo.default_branch, sort='created', direction='asc')

    ignore_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

    filtered_prs = []
    for pr in open_prs:
        if pr.draft:
            continue

        pr_labels = {label.name.lower() for label in pr.get_labels()}
        if pr_labels.intersection(ignore_labels):
            continue

        filtered_prs.append(pr)

    return filtered_prs

def check_ci_status(repo, pr):
    """
    Checks the CI status of the PR.
    Returns True if all checks pass, False if pending/failed/skipped.
    """
    commit = repo.get_commit(pr.head.sha)

    # Check commit statuses
    statuses = commit.get_statuses()
    for status in statuses:
        # Assuming the reviewer action might have a specific context,
        # but standard CI statuses matter.
        if "automated pr reviewer" in status.context.lower():
            continue
        if status.state in ["pending", "error", "failure"]:
            return False, f"Status check {status.context} is {status.state}."

    # Check check runs
    check_suites = commit.get_check_suites()
    for suite in check_suites:
        if suite.app and "automated pr reviewer" in suite.app.name.lower():
            continue

        for run in suite.get_check_runs():
            if run.name and "automated pr reviewer" in run.name.lower():
                continue

            if run.status != "completed":
                return False, f"Check run {run.name} is {run.status}."
            if run.conclusion in ["failure", "cancelled", "timed_out", "action_required", "stale", "skipped"]:
                return False, f"Check run {run.name} conclusion is {run.conclusion}."

    return True, "CI checks passed."

def check_scope_and_infra(pr):
    """
    Checks if the PR modifies >30 files or touches core infra.
    Returns True if scope is OK, False if it exceeds limits.
    """
    files = pr.get_files()
    num_files = 0

    infra_keywords = ['dockerfile', '.github/workflows', 'schema', 'docker-compose']

    for f in files:
        num_files += 1
        filename = f.filename.lower()
        if any(keyword in filename for keyword in infra_keywords):
            return False, f"Modifies infrastructure file: {f.filename}"

    if num_files > 30:
        return False, f"Modifies {num_files} files, which is > 30."

    return True, "Scope check passed."

def has_merge_conflicts(pr):
    """
    Checks if the PR has merge conflicts.
    """
    return pr.mergeable is False

def fetch_pr_diff(pr):
    """
    Fetches the PR diff securely using the API.
    """
    github_token = os.environ.get("GITHUB_TOKEN")
    headers = {
        'Authorization': f'token {github_token}',
        'Accept': 'application/vnd.github.v3.diff'
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def analyze_with_openai(diff):
    """
    Analyzes the diff using OpenAI API and returns JSON result.
    """
    openai_api_key = os.environ.get("OPENAI_API_KEY")
    if not openai_api_key:
        raise ValueError("OPENAI_API_KEY must be set")

    client = OpenAI(api_key=openai_api_key)

    system_prompt = """You are a Senior Release Automation and Code Quality AI Agent.
    Review the provided code diff based on:
    1. Security Vulnerabilities
    2. Logic & Edge Cases
    3. Architectural Alignment
    4. Test Coverage

    Always output raw JSON.
    Use the following JSON format:
    {
      "approved": true/false,
      "summary": "Concise bulleted summary of changes (if approved) OR structural markdown detailing files/lines with issues (if not approved)"
    }
    """

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Here is the diff:\n\n{diff}"}
        ]
    )

    result = response.choices[0].message.content
    return json.loads(result)

def main():
    try:
        repo = get_repo()
    except Exception as e:
        print(f"Error initializing repo: {e}")
        return

    processed_prs = set()

    while True:
        prs = get_open_prs_chronological(repo)

        # Filter out PRs we've already processed in this run to avoid duplicate comments
        prs_to_process = [pr for pr in prs if pr.number not in processed_prs]

        if not prs_to_process:
            print("No more PRs to process. Exiting.")
            break

        pr_merged = False

        for pr in prs_to_process:
            print(f"Processing PR #{pr.number}: {pr.title}")
            processed_prs.add(pr.number)

            ci_passed, ci_msg = check_ci_status(repo, pr)
            if not ci_passed:
                print(f"CI failed for PR #{pr.number}: {ci_msg}")
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
                continue

            if has_merge_conflicts(pr):
                print(f"Merge conflicts in PR #{pr.number}")
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            scope_ok, scope_msg = check_scope_and_infra(pr)
            if not scope_ok:
                print(f"Scope check failed for PR #{pr.number}: {scope_msg}")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            try:
                diff = fetch_pr_diff(pr)
                review_result = analyze_with_openai(diff)
            except Exception as e:
                print(f"Error during diff fetch or OpenAI analysis for PR #{pr.number}: {e}")
                continue

            if review_result.get("approved"):
                summary = review_result.get("summary", "Changes approved.")
                comment_body = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary\n{summary}"
                pr.create_issue_comment(comment_body)

                try:
                    pr.merge(merge_method='squash')
                    print(f"Merged PR #{pr.number}")
                    pr_merged = True

                    # Delete the feature branch if it's on the same repo
                    if pr.head.repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            ref.delete()
                            print(f"Deleted branch {pr.head.ref}")
                        except Exception as e:
                            print(f"Failed to delete branch {pr.head.ref}: {e}")

                    # Break out of the loop to re-fetch PRs sequentially
                    break
                except Exception as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")
                    pr.create_issue_comment(f"⚠️ Failed to merge PR: {e}")
            else:
                feedback = review_result.get("summary", "Review failed without providing specific feedback.")
                pr.create_issue_comment(f"❌ Automated Review Failed. Please address the following issues:\n\n{feedback}")
                pr.add_to_labels("changes-requested")

        if not pr_merged:
            # If we went through all PRs and didn't merge any, we are done
            break

if __name__ == "__main__":
    main()
