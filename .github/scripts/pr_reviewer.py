import os
import json
import logging
import requests
from github import Github, GithubException
from openai import OpenAI

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

def get_github_client():
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise ValueError("GITHUB_TOKEN environment variable is not set")
    return Github(token)

def get_repo():
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not repo_name:
        raise ValueError("GITHUB_REPOSITORY environment variable is not set")
    return get_github_client().get_repo(repo_name)

def get_openai_client():
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("OPENAI_API_KEY environment variable is not set")
    return OpenAI(api_key=api_key)

def check_ci_status(pr):
    last_commit = list(pr.get_commits())[-1]

    # Check modern GitHub Actions
    check_runs = last_commit.get_check_runs()
    for run in check_runs:
        if run.name == "Automated PR Reviewer":
            continue
        if run.status != "completed":
            return "pending"
        if run.conclusion in ["failure", "cancelled", "timed_out", "action_required", "stale"]:
            return "failed"
        if run.conclusion == "skipped":
            return "skipped"

    # Check legacy statuses only if total_count > 0
    status = last_commit.get_combined_status()
    if status.total_count > 0:
        if status.state == "pending":
            return "pending"
        if status.state == "failure" or status.state == "error":
            return "failed"

    return "success"

def has_bot_commented(pr, marker_text):
    for comment in pr.get_issue_comments():
        if marker_text in comment.body:
            return True
    return False

def get_pr_diff(pr):
    token = os.environ.get("GITHUB_TOKEN")
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def is_large_scope(pr):
    files = list(pr.get_files())
    if len(files) > 30:
        return True

    infra_keywords = ["Dockerfile", "docker-compose", ".github/workflows", "schema", "migrations"]
    for f in files:
        for keyword in infra_keywords:
            if keyword in f.filename:
                return True
    return False

def review_code_with_ai(diff):
    client = get_openai_client()

    system_prompt = """
    You are an expert AI code reviewer. Analyze the provided Git diff for:
    1. Security Vulnerabilities
    2. Logic & Edge Cases
    3. Architectural Alignment
    4. Test Coverage

    Always output raw JSON. Use the following format:
    {
        "pass": true | false,
        "summary": "Concise summary of changes",
        "feedback": "Detailed feedback with file and line references if pass is false"
    }
    """

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Review this diff:\n{diff}"}
        ]
    )

    try:
        content = response.choices[0].message.content
        return json.loads(content)
    except json.JSONDecodeError as e:
        logging.error(f"Failed to parse OpenAI response: {e}")
        return {"pass": False, "summary": "", "feedback": "Failed to parse automated review response."}

def process_pr(pr, repo):
    logging.info(f"Processing PR #{pr.number}: {pr.title}")

    # 1. Check for mergeability / conflicts
    if pr.mergeable is False:
        logging.info("PR has merge conflicts.")
        if not has_bot_commented(pr, "⚠️ Merge conflict detected."):
            pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
            pr.add_to_labels("needs-human-review")
        return False # move to next PR

    # 2. Check CI status
    ci_status = check_ci_status(pr)
    logging.info(f"CI Status: {ci_status}")
    if ci_status in ["pending", "failed", "skipped"]:
        if ci_status == "pending":
            if not has_bot_commented(pr, "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."):
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        else: # failed or skipped
            if not has_bot_commented(pr, "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."):
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
        return False

    # 3. Check for large scope
    if is_large_scope(pr):
        logging.info("PR is large scope / infrastructure.")
        if not has_bot_commented(pr, "🔍 Large scope / infrastructure change detected."):
            pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
            pr.add_to_labels("needs-human-review")
        return False

    # 4. Fetch diff and run AI review
    logging.info("Fetching diff and running AI review...")
    diff = get_pr_diff(pr)
    if not diff.strip():
        logging.info("Empty diff, skipping review.")
        return False

    review_result = review_code_with_ai(diff)

    # 5. Handle AI Review result
    if review_result.get("pass"):
        logging.info("AI Review passed. Approving and merging.")

        # Approve and merge
        pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{review_result.get('summary')}")

        try:
            merge_status = pr.merge(merge_method="squash")
            if merge_status.merged:
                logging.info(f"Successfully merged PR #{pr.number}")

                # Delete branch safely
                if pr.head.repo.full_name == repo.full_name:
                    try:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                        logging.info(f"Deleted branch {pr.head.ref}")
                    except Exception as e:
                        logging.warning(f"Failed to delete branch {pr.head.ref}: {e}")

                return True # merged, so restart queue
            else:
                logging.error(f"Merge failed for PR #{pr.number}")
                return False
        except GithubException as e:
             logging.error(f"Github API Exception during merge: {e}")
             return False
    else:
        logging.info("AI Review failed. Requesting changes.")
        if not has_bot_commented(pr, review_result.get('feedback', 'Automated code review failed.')):
             pr.create_issue_comment(f"❌ Automated Review Failed:\n\n{review_result.get('feedback')}")
             pr.add_to_labels("changes-requested")
        return False

def main():
    # Only execute logic if not imported as a module (e.g. for testing)
    if os.environ.get("GITHUB_REPOSITORY") == "fake_owner/fake_repo":
        return

    try:
        repo = get_repo()

        while True:
            # Re-fetch PRs every loop iteration
            open_prs = list(repo.get_pulls(state='open', sort='created', direction='asc'))

            # Filter
            valid_prs = []
            for pr in open_prs:
                if pr.draft:
                    continue

                labels = [l.name.lower() for l in pr.get_labels()]
                skip_labels = ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']
                if any(l in skip_labels for l in labels):
                    continue

                # Only check PRs targeting main (or the default branch)
                if pr.base.ref != repo.default_branch and pr.base.ref != 'main':
                    continue

                valid_prs.append(pr)

            if not valid_prs:
                logging.info("No more actionable PRs found.")
                break

            merged_a_pr = False
            for pr in valid_prs:
                merged = process_pr(pr, repo)
                if merged:
                    merged_a_pr = True
                    break # Break out of inner loop to re-fetch and evaluate CI for subsequent PRs

            if not merged_a_pr:
                # Reached end of queue without merging anything, we can stop
                logging.info("Processed queue without any merges. Exiting.")
                break

    except Exception as e:
        logging.error(f"An unexpected error occurred: {e}")
        raise

if __name__ == "__main__":
    main()
