import os
import json
import logging
import requests
from github import Github, GithubException
from openai import OpenAI

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def get_repo():
    """Lazy load the GitHub repository object."""
    github_token = os.environ.get("GITHUB_TOKEN")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not github_token or not repo_name:
        raise ValueError("GITHUB_TOKEN or GITHUB_REPOSITORY environment variable not set.")
    g = Github(github_token)
    return g.get_repo(repo_name)

def check_ci_status(repo, pr):
    """
    Check if CI is green by combining commit statuses and check runs.
    Excludes the 'Automated PR Reviewer' action.
    """
    last_commit = pr.get_commits().reversed[0]

    # Check combined status
    combined_status = last_commit.get_combined_status()
    if combined_status.state != "success":
        logger.info(f"PR {pr.number}: Combined status is {combined_status.state}")
        # Need to verify if it's pending/failure based on non-reviewer checks
        has_failure = False
        has_pending = False
        for status in combined_status.statuses:
            if "Automated PR Reviewer" in status.context:
                continue
            if status.state == "failure" or status.state == "error":
                has_failure = True
            elif status.state == "pending":
                has_pending = True

        if has_failure or has_pending:
            return "failed" if has_failure else "pending"

    # Check check runs
    check_runs = last_commit.get_check_runs()
    has_failure = False
    has_pending = False

    for check in check_runs:
        if "Automated PR Reviewer" in check.name:
            continue
        if check.status != "completed":
            has_pending = True
        elif check.conclusion not in ["success", "neutral"]:
            has_failure = True

    if has_pending:
        return "pending"
    if has_failure:
        return "failed"

    return "success"

def check_infrastructure_changes(pr):
    """Route PRs to a human engineer if they modify >30 files or update core infrastructure."""
    if pr.changed_files > 30:
        return True

    files = pr.get_files()
    for file in files:
        filename = file.filename.lower()
        if "dockerfile" in filename or ".github/workflows" in filename or "schema" in filename:
            return True

    return False

def get_pr_diff(repo, pr):
    """Securely fetch PR diffs."""
    github_token = os.environ.get("GITHUB_TOKEN")
    headers = {
        "Authorization": f"token {github_token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    url = f"https://api.github.com/repos/{repo.full_name}/pulls/{pr.number}"
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff):
    """Perform an automated code review using gpt-4-1106-preview and JSON mode."""
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    prompt = """
    You are a Senior Release Automation and Code Quality AI Agent.
    Review the following PR diff.
    Verify security, logic edge cases, architectural alignment, and test coverage based solely on the code diff (Zero Hallucination Policy).

    Always output raw JSON with the following schema:
    {
        "approved": boolean,
        "summary": "Concise, bulleted summary of changes",
        "comments": [
            {
                "file": "filename",
                "line": line_number,
                "message": "Detailed issue description"
            }
        ]
    }

    Diff:
    """ + diff

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": "Always output raw JSON."},
            {"role": "user", "content": prompt}
        ]
    )

    return json.loads(response.choices[0].message.content)

def has_blocked_comment(pr):
    """Check if we already posted a block comment."""
    comments = pr.get_issue_comments()
    for comment in comments:
        if "Merge blocked" in comment.body or "Merge conflict detected" in comment.body or "Large scope" in comment.body:
            return True
    return False

def process_prs():
    repo = get_repo()
    processed_prs = set()

    while True:
        # Fetch PRs sequentially
        pulls = repo.get_pulls(state='open', sort='created', direction='asc', base='main')

        merged_any = False

        for pr in pulls:
            if pr.number in processed_prs:
                continue

            logger.info(f"Processing PR #{pr.number}")

            # Filter skipped labels
            labels = [label.name.lower() for label in pr.labels]
            skip_labels = ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']
            if pr.draft or any(l in skip_labels for l in labels):
                logger.info(f"Skipping PR #{pr.number} due to draft status or labels")
                processed_prs.add(pr.number)
                continue

            # Check merge conflicts
            if pr.mergeable_state == "dirty":
                if not has_blocked_comment(pr):
                    pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                    pr.add_to_labels("needs-human-review")
                processed_prs.add(pr.number)
                continue

            # Check CI status
            ci_status = check_ci_status(repo, pr)
            if ci_status in ["pending", "failed"]:
                if not has_blocked_comment(pr):
                    pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                    pr.add_to_labels("needs-human-review")
                processed_prs.add(pr.number)
                continue

            # Check for large scope
            if check_infrastructure_changes(pr):
                if not has_blocked_comment(pr):
                    pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                    pr.add_to_labels("needs-human-review")
                processed_prs.add(pr.number)
                continue

            # Code Review
            try:
                diff = get_pr_diff(repo, pr)
                review = review_code_with_openai(diff)

                if review.get("approved"):
                    # Success
                    pr.create_issue_comment(
                        f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{review.get('summary')}"
                    )
                    pr.merge(merge_method='squash')

                    # Delete branch if in same repo
                    if pr.head.repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            ref.delete()
                        except GithubException as e:
                            logger.error(f"Failed to delete branch: {e}")

                    merged_any = True
                    break # Break inner loop to re-fetch queue

                else:
                    # Failed Review
                    comment_body = "The automated review found issues that need to be addressed:\n\n"
                    for comment in review.get("comments", []):
                        comment_body += f"- **{comment.get('file')}** (Line {comment.get('line')}): {comment.get('message')}\n"
                    pr.create_issue_comment(comment_body)
                    pr.add_to_labels("changes-requested")
                    processed_prs.add(pr.number)

            except Exception as e:
                logger.error(f"Error reviewing PR #{pr.number}: {e}")
                processed_prs.add(pr.number)

        if not merged_any:
            break

if __name__ == "__main__":
    process_prs()
