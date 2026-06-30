import os
import json
import requests
from github import Github, GithubException
from openai import OpenAI

def get_repo():
    token = os.environ.get("GITHUB_TOKEN")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPOSITORY must be set.")
    g = Github(token)
    return g.get_repo(repo_name)

def get_pr_diff(pr):
    """Securely fetches the PR diff using an authenticated request."""
    token = os.environ.get("GITHUB_TOKEN")
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def check_ci_status(pr):
    """Checks the CI status of the most recent commit in the PR."""
    commits = pr.get_commits()
    last_commit = commits.reversed[0]
    status = last_commit.get_combined_status()
    return status.state

def review_code(diff):
    """Uses OpenAI to review the code diff against strict criteria."""
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    prompt = """
    You are an automated PR Reviewer. Analyze the diff and evaluate against the following quality criteria:
    1. Security Vulnerabilities: Look for hardcoded secrets, injection vectors, unauthenticated endpoints, or insecure dependencies.
    2. Logic & Edge Cases: Check for unhandled exceptions, memory leaks, infinite loops, and race conditions.
    3. Architectural Alignment: Ensure code patterns match conventions. No over-engineered solutions.
    4. Test Coverage: Verify new features/bug fixes have appropriate tests.

    Zero Hallucination Policy: Do not invent issues. Base rejections strictly on the code diff.

    Always output raw JSON.
    Format your response as a JSON object:
    {
        "approved": true/false,
        "summary": "Concise summary of changes",
        "comments": "Detailed structural markdown comment with files/lines where issues were found, and constructive feedback/remediation blocks."
    }
    """

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Review this diff:\n{diff}"}
        ],
        response_format={"type": "json_object"}
    )

    return json.loads(response.choices[0].message.content)

def check_block_comment_exists(pr, text):
    """Checks if a specific block comment already exists on the PR."""
    comments = pr.get_issue_comments()
    for comment in comments:
        if text in comment.body:
            return True
    return False

def check_infrastructure_files(diff_files):
    """Checks if the PR modifies infrastructure files."""
    infrastructure_keywords = ["Dockerfile", ".github/workflows", "schema"]
    for file in diff_files:
        for keyword in infrastructure_keywords:
            if keyword in file.filename:
                return True
    return False

def process_pr(pr, repo):
    print(f"Processing PR #{pr.number}: {pr.title}")

    # Check mergeability
    if pr.mergeable_state == "dirty":
        print(f"PR #{pr.number} has a merge conflict.")
        pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
        pr.add_to_labels("needs-human-review")
        return False

    # Check file limit
    diff_files = list(pr.get_files())
    if len(diff_files) > 30 or check_infrastructure_files(diff_files):
        print(f"PR #{pr.number} has large scope or infrastructure changes.")
        pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        pr.add_to_labels("needs-human-review")
        return False

    # Check CI status
    ci_status = check_ci_status(pr)
    if ci_status in ["pending", "failure", "error"]:
        print(f"PR #{pr.number} CI status is {ci_status}.")
        block_text = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
        if not check_block_comment_exists(pr, block_text):
            pr.create_issue_comment(block_text)
        pr.add_to_labels("needs-human-review")
        return False

    if ci_status != "success":
        print(f"PR #{pr.number} CI status is {ci_status}, not success. Skipping.")
        return False

    # Perform code review
    diff = get_pr_diff(pr)
    review_result = review_code(diff)

    if review_result.get("approved"):
        # Approve and merge
        pr.create_issue_comment(f"{review_result.get('summary')}\n\n✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.")

        try:
            pr.merge(merge_method="squash")
            print(f"Merged PR #{pr.number}")

            # Delete branch post-merge
            if not pr.head.repo.fork:
                branch_name = pr.head.ref
                try:
                    ref = repo.get_git_ref(f"heads/{branch_name}")
                    ref.delete()
                    print(f"Deleted branch {branch_name}")
                except Exception as e:
                    print(f"Failed to delete branch {branch_name}: {e}")

            return True # Indicate a merge happened so we can break the loop
        except GithubException as e:
            print(f"Failed to merge PR #{pr.number}: {e}")
            return False

    else:
        # Reject with comments
        pr.create_issue_comment(review_result.get("comments"))
        pr.add_to_labels("changes-requested")
        return False

def main():
    repo = get_repo()

    while True:
        pulls = repo.get_pulls(state='open', sort='created', direction='asc', base='main')
        merged_any = False

        for pr in pulls:
            if pr.draft:
                continue

            labels = [label.name for label in pr.get_labels()]
            if any(l in labels for l in ["wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"]):
                continue

            merged = process_pr(pr, repo)
            if merged:
                merged_any = True
                break # Break out to restart the evaluation loop

        if not merged_any:
            break # No PRs merged in this iteration, we are done

if __name__ == "__main__":
    main()
