import os
import sys
import requests
import json
from github import Github, PullRequest
from openai import OpenAI

def get_env_var(name):
    value = os.environ.get(name)
    if not value:
        print(f"Error: Environment variable {name} is not set.")
        sys.exit(1)
    return value

def get_github_repo():
    token = get_env_var("GITHUB_TOKEN")
    repo_name = get_env_var("GITHUB_REPOSITORY")
    g = Github(token)
    return g.get_repo(repo_name), token

def get_open_prs(repo):
    """
    Fetch all open PRs targeting main, filter out drafts and specific labels,
    and return them sorted chronologically (oldest first).
    """
    prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')
    valid_prs = []

    ignore_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

    for pr in prs:
        if pr.draft:
            continue

        pr_labels = {label.name.lower() for label in pr.get_labels()}
        if ignore_labels.intersection(pr_labels):
            continue

        valid_prs.append(pr)

    return valid_prs

def main():
    repo, token = get_github_repo()

    # Simple loop to process queue sequentially.
    # A while loop is used because merging a PR changes the repository state,
    # requiring us to re-fetch and re-evaluate the queue.
    processed_prs = set()

    while True:
        queue = get_open_prs(repo)

        # Filter out PRs we've already processed in this run to avoid infinite loops
        # in case we can't merge them.
        queue = [pr for pr in queue if pr.number not in processed_prs]

        if not queue:
            print("No more PRs to process.")
            break

        current_pr = queue[0]
        processed_prs.add(current_pr.number)

        print(f"Processing PR #{current_pr.number} - {current_pr.title}")

        if not check_ci_status(repo, current_pr):
            print(f"CI failed or pending for PR #{current_pr.number}. Moving to next.")
            continue

        # Check mergeability and scope limits
        if not check_mergeability_and_scope(repo, current_pr):
            continue

        print(f"Reviewing PR #{current_pr.number}...")
        review_result = perform_openai_review(token, current_pr)

        if review_result['passed']:
            print(f"PR #{current_pr.number} passed review. Merging...")
            current_pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\n{review_result['summary']}")
            try:
                current_pr.merge(merge_method='squash')
                # Delete feature branch gracefully
                try:
                    head_repo = current_pr.head.repo
                    head_ref = head_repo.get_git_ref(f"heads/{current_pr.head.ref}")
                    head_ref.delete()
                except Exception as e:
                    print(f"Could not delete feature branch: {e}")

                print(f"PR #{current_pr.number} successfully merged.")
                # We merged a PR, so the codebase state changed.
                # Break out of the inner loop to re-fetch the queue sequentially.
                continue
            except Exception as e:
                print(f"Merge failed: {e}")
                current_pr.create_issue_comment(f"❌ Automated merge failed: {e}")
                current_pr.add_to_labels("needs-human-review")
        else:
            print(f"PR #{current_pr.number} failed review.")
            current_pr.create_issue_comment(f"❌ Automated Review Failed.\n\n{review_result['feedback']}")
            current_pr.add_to_labels("changes-requested")


def check_mergeability_and_scope(repo, pr):
    # Check merge conflict status
    if pr.mergeable_state == 'dirty' or pr.mergeable is False:
        pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
        pr.add_to_labels("needs-human-review")
        return False

    # Check scope limit (files and core infrastructure)
    files = pr.get_files()
    file_list = list(files)

    if len(file_list) > 30:
        pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        pr.add_to_labels("needs-human-review")
        return False

    core_files = ['Dockerfile', '.github/workflows/', 'schema.sql'] # Examples
    for f in file_list:
        if any(core in f.filename for core in core_files):
            pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
            pr.add_to_labels("needs-human-review")
            return False

    return True

def perform_openai_review(github_token, pr):
    # Fetch diff using authenticated request
    headers = {
        "Authorization": f"token {github_token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    if response.status_code != 200:
        return {"passed": False, "feedback": "Failed to fetch PR diff."}

    diff_text = response.text

    # Prompt for OpenAI
    system_prompt = """You are a Senior Release Automation and Code Quality AI Agent.
Review the provided code diff based strictly on these criteria (Zero Hallucination Policy):
1. Security Vulnerabilities: hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.
2. Logic & Edge Cases: unhandled exceptions, resource leaks, infinite loops, race conditions.
3. Architectural Alignment: reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: verify critical features/bugs have appropriate tests in the diff.

If all pass, return a JSON object with:
{"passed": true, "summary": "<concise bulleted summary of changes for the PR timeline>"}

If ANY criteria fails, return a JSON object with:
{"passed": false, "feedback": "<structural markdown detailing files, lines, and constructive feedback>"}
"""

    openai_client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    try:
        completion = openai_client.chat.completions.create(
            model="gpt-4",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Review this diff:\n{diff_text}"}
            ]
        )
        result_text = completion.choices[0].message.content
        # Remove markdown formatting if present
        if result_text.startswith("```json"):
            result_text = result_text[7:]
        if result_text.startswith("```"):
            result_text = result_text[3:]
        if result_text.endswith("```"):
            result_text = result_text[:-3]
        return json.loads(result_text.strip())
    except Exception as e:
        return {"passed": False, "feedback": f"OpenAI Review encountered an error: {e}"}

def check_ci_status(repo, pr):
    """
    Check the CI status of the PR. Returns True if all mandatory checks are success/green.
    Hard blocks and returns False if any checks are pending, failed, or skipped.
    """
    # Get the head commit of the PR
    head_commit = repo.get_commit(pr.head.sha)

    # Get combined status (this might not include all check runs from GitHub Actions)
    status = head_commit.get_combined_status()

    # Also get check runs which are standard for GitHub Actions
    check_runs = head_commit.get_check_runs()

    # We must exclude the automated PR reviewer itself if it's running on the PR
    # But usually this runs on a schedule, so it's fine.

    has_checks = False
    all_success = True

    # First check traditional statuses
    for s in head_commit.get_statuses():
        has_checks = True
        if s.state in ['pending', 'failure', 'error']:
            pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
            pr.add_to_labels("needs-human-review")
            return False

    # Then check GitHub Actions check runs
    for run in check_runs:
        # Ignore our own action if it happens to be running on this commit
        if "Automated PR Reviewer" in run.name:
            continue

        has_checks = True
        if run.status != "completed":
            pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
            pr.add_to_labels("needs-human-review")
            return False

        if run.conclusion in ['failure', 'timed_out', 'action_required', 'cancelled', 'skipped']:
            pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
            pr.add_to_labels("needs-human-review")
            return False

        if run.conclusion != "success":
            all_success = False

    # If there are no checks at all, we shouldn't fail, but we should be cautious.
    # We'll assume success if there are no checks or if all checks passed.
    if has_checks and not all_success:
        return False

    return True

if __name__ == "__main__":
    main()
