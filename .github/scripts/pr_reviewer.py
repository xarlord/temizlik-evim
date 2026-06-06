import os
import json
import logging
import requests
from github import Github, GithubException
from openai import OpenAI

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Constants
MAX_FILES_CHANGED = 30
SYSTEM_PROMPT = """You are a Senior Release Automation and Code Quality AI Agent. Your sole mandate is to act as an autonomous gatekeeper for the repository. Every morning, you execute a scheduled task to audit, review, verify, and safely merge open Pull Requests (PRs) targeting the 'main' branch.

You must prioritize system stability, security, and architectural alignment above velocity. If there is any ambiguity or risk, you must default to safety: block the merge and flag it for human intervention.

Analyze the diff files of the PR against the following strict quality criteria:
1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. Architectural Alignment: Ensure code patterns match established repository conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

Zero Hallucination Policy: Do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code within the diff.

Always output raw JSON.
You must return a JSON object with the following structure:
{
  "approved": boolean,
  "summary": "A concise, bulleted summary of the changes",
  "feedback": "Structural markdown comment detailing the exact files and lines where issues were found, or empty string if approved"
}
"""

def get_pr_diff(github_token, repo_full_name, pull_number):
    """Securely fetches the PR diff using an authenticated request."""
    url = f"https://api.github.com/repos/{repo_full_name}/pulls/{pull_number}"
    headers = {
        "Authorization": f"token {github_token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.text
    else:
        logger.error(f"Failed to fetch diff: {response.status_code} {response.text}")
        return None

def verify_ci_status(repo, commit_sha):
    """Verifies that all CI status checks are explicitly 'success'."""
    try:
        commit = repo.get_commit(commit_sha)

        # 1. Check newer "Check Runs" API
        check_runs = commit.get_check_runs()
        has_relevant_checks = False
        for run in check_runs:
            if run.name == "pr_reviewer" or run.name == "Automated PR Reviewer":
                continue # Skip the reviewer itself

            has_relevant_checks = True
            if run.status != "completed":
                return False, f"Check run '{run.name}' is {run.status}."
            if run.conclusion != "success":
                return False, f"Check run '{run.name}' concluded with {run.conclusion}."

        # 2. Check older "Statuses" API
        statuses = commit.get_statuses()
        for status in statuses:
            if status.context == "pr_reviewer" or status.context == "Automated PR Reviewer":
                continue

            has_relevant_checks = True
            if status.state == "pending":
                return False, f"Status '{status.context}' is pending."
            if status.state != "success":
                return False, f"Status '{status.context}' is {status.state}."

        return True, ""
    except Exception as e:
        logger.error(f"Error checking CI status: {e}")
        return False, str(e)

def analyze_diff_with_openai(diff, openai_client):
    """Uses OpenAI to analyze the diff and provide a review."""
    try:
        response = openai_client.chat.completions.create(
            model="gpt-4-1106-preview",
            response_format={ "type": "json_object" },
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Review this PR diff:\n\n{diff[:50000]}"} # truncate to avoid token limits if necessary
            ]
        )
        content = response.choices[0].message.content
        return json.loads(content)
    except Exception as e:
        logger.error(f"OpenAI API error: {e}")
        return {"approved": False, "summary": "Error during automated review.", "feedback": f"Failed to analyze diff: {str(e)}"}

def main():
    github_token = os.environ.get("GITHUB_TOKEN")
    openai_api_key = os.environ.get("OPENAI_API_KEY")
    repo_name = os.environ.get("GITHUB_REPOSITORY")

    if not all([github_token, openai_api_key, repo_name]):
        logger.error("Missing required environment variables (GITHUB_TOKEN, OPENAI_API_KEY, GITHUB_REPOSITORY).")
        return

    g = Github(github_token)
    try:
        repo = g.get_repo(repo_name)
    except Exception as e:
        logger.error(f"Failed to access repository {repo_name}: {e}")
        return

    openai_client = OpenAI(api_key=openai_api_key)

    while True:
        try:
            # 1. Ingestion & Triaging
            open_prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')

            pr_to_process = None
            for pr in open_prs:
                if pr.draft:
                    continue

                labels = [label.name.lower() for label in pr.get_labels()]
                ignore_labels = ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']
                if any(l in ignore_labels for l in labels):
                    continue

                pr_to_process = pr
                break # Process oldest valid PR

            if not pr_to_process:
                logger.info("No more eligible PRs to process.")
                break # Exit loop if no more PRs

            logger.info(f"Processing PR #{pr_to_process.number}: {pr_to_process.title}")

            # Merge Conflict Safety
            if pr_to_process.mergeable_state == 'dirty' or pr_to_process.mergeable is False:
                logger.warning(f"PR #{pr_to_process.number} has merge conflicts.")
                pr_to_process.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr_to_process.add_to_labels("needs-human-review")
                continue

            # Scope Limit
            has_infra_changes = False
            for file in pr_to_process.get_files():
                filename = file.filename.lower()
                if "dockerfile" in filename or filename.startswith(".github/workflows/") or "schema" in filename:
                    has_infra_changes = True
                    break

            if pr_to_process.changed_files > MAX_FILES_CHANGED or has_infra_changes:
                logger.warning(f"PR #{pr_to_process.number} changed {pr_to_process.changed_files} files (exceeds {MAX_FILES_CHANGED}) or has infra changes ({has_infra_changes}).")
                pr_to_process.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr_to_process.add_to_labels("needs-human-review")
                continue

            # 2. Continuous Integration (CI) Verification
            latest_commit_sha = pr_to_process.head.sha
            ci_passed, ci_msg = verify_ci_status(repo, latest_commit_sha)

            if not ci_passed:
                logger.warning(f"PR #{pr_to_process.number} CI verification failed: {ci_msg}")
                pr_to_process.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr_to_process.add_to_labels("needs-human-review")
                continue

            # 3. Automated Code Review
            diff = get_pr_diff(github_token, repo_name, pr_to_process.number)
            if not diff:
                logger.error(f"Could not fetch diff for PR #{pr_to_process.number}.")
                pr_to_process.add_to_labels("needs-human-review")
                continue

            review_result = analyze_diff_with_openai(diff, openai_client)

            # 4. Decision Matrix & Execution
            if review_result.get("approved"):
                logger.info(f"PR #{pr_to_process.number} approved by AI.")
                summary = review_result.get("summary", "Automated review passed.")
                pr_to_process.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\n{summary}")

                try:
                    pr_to_process.merge(merge_method='squash')
                    logger.info(f"Successfully merged PR #{pr_to_process.number}.")

                    # Delete the feature branch post-merge
                    if pr_to_process.head.repo and pr_to_process.head.repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{pr_to_process.head.ref}")
                            ref.delete()
                            logger.info(f"Deleted branch {pr_to_process.head.ref}.")
                        except GithubException as e:
                            if e.status == 404:
                                logger.info(f"Could not delete branch {pr_to_process.head.ref}.")
                            else:
                                logger.error(f"Error deleting branch {pr_to_process.head.ref}: {e}")
                    else:
                        logger.info(f"Branch {pr_to_process.head.ref} is from a fork, skipping deletion on base repo.")

                    # Sequential Merging: Break to re-evaluate from scratch
                    logger.info("PR merged successfully. Restarting loop to re-evaluate remaining PRs.")
                    continue # Re-fetch all PRs
                except Exception as e:
                    logger.error(f"Failed to merge PR #{pr_to_process.number}: {e}")
                    pr_to_process.create_issue_comment(f"⚠️ Merge failed due to an error: {e}")
                    pr_to_process.add_to_labels("needs-human-review")

            else:
                logger.info(f"PR #{pr_to_process.number} rejected by AI.")
                feedback = review_result.get("feedback", "Code quality standards not met.")
                pr_to_process.create_issue_comment(f"❌ Automated review failed.\n\n### Feedback\n{feedback}")
                pr_to_process.add_to_labels("changes-requested")

        except Exception as e:
            logger.error(f"An unexpected error occurred processing PRs: {e}")
            break # Avoid infinite error loops

if __name__ == "__main__":
    main()
