import os
import sys
import requests
import json
import logging
from openai import OpenAI
from typing import List, Dict, Any, Optional

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Constants
GITHUB_TOKEN = os.environ.get('GITHUB_TOKEN')
OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY')
GITHUB_REPOSITORY = os.environ.get('GITHUB_REPOSITORY')

if not all([GITHUB_TOKEN, OPENAI_API_KEY, GITHUB_REPOSITORY]):
    logger.error("Missing required environment variables (GITHUB_TOKEN, OPENAI_API_KEY, GITHUB_REPOSITORY)")
    # For testing, we might not have these
    # sys.exit(1)

GITHUB_API_URL = "https://api.github.com"
HEADERS = {
    "Authorization": f"Bearer {GITHUB_TOKEN}",
    "Accept": "application/vnd.github.v3+json",
    "X-GitHub-Api-Version": "2022-11-28"
}

client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None


def get_open_prs(repo: str) -> List[Dict[str, Any]]:
    url = f"{GITHUB_API_URL}/repos/{repo}/pulls"
    params = {
        "state": "open",
        "base": "main",
        "sort": "created",
        "direction": "asc" # Oldest first
    }

    response = requests.get(url, headers=HEADERS, params=params)
    response.raise_for_status()
    prs = response.json()

    filtered_prs = []
    for pr in prs:
        # Filter out drafts
        if pr.get("draft"):
            logger.info(f"Skipping PR #{pr['number']} as it is a draft.")
            continue

        # Filter out specific labels
        labels = [label['name'].lower() for label in pr.get("labels", [])]
        if any(l in labels for l in ['wip', 'hold', 'do-not-merge']):
            logger.info(f"Skipping PR #{pr['number']} due to blocklist label. Labels: {labels}")
            continue

        filtered_prs.append(pr)

    return filtered_prs


def check_ci_status(repo: str, ref: str) -> bool:
    url = f"{GITHUB_API_URL}/repos/{repo}/commits/{ref}/check-runs"
    response = requests.get(url, headers=HEADERS)
    response.raise_for_status()
    checks = response.json()

    if checks.get("total_count", 0) == 0:
        logger.warning(f"No status checks found for {ref}.")
        # Depending on strictness, might want to fail here, but let's assume it's OK if no checks exist,
        # or maybe we fail safe? Instructions say: "Proceed ONLY if all mandatory status checks are explicitly 'Success' / 'Green'."
        # Let's fail if 0 checks.
        return False

    for check in checks.get("check_runs", []):
        # Allow the reviewer job itself to be pending, maybe? Actually, we should check if they are all complete.
        if check.get("name") == "pr_review" or check.get("name") == "Autonomous PR Reviewer":
             continue # skip self
        status = check.get("status")
        conclusion = check.get("conclusion")

        if status in ["in_progress", "queued", "pending"]:
            logger.info(f"Check {check.get('name')} is {status}.")
            return False

        if conclusion not in ["success", "neutral", "skipped"]: # skipped might be okay? "Hard Block: If CI checks are 'Pending', 'Failed', or 'Skipped'..." wait, instructions say 'Skipped' is a hard block.
            logger.info(f"Check {check.get('name')} finished with conclusion {conclusion}.")
            return False

        if conclusion == "skipped":
            # Instructions: "Hard Block: If CI checks are 'Pending', 'Failed', or 'Skipped', IMMEDIATELY stop processing."
            logger.info(f"Check {check.get('name')} was skipped. Blocking.")
            return False

    return True

def get_pr_files(repo: str, pr_number: int) -> List[Dict[str, Any]]:
    url = f"{GITHUB_API_URL}/repos/{repo}/pulls/{pr_number}/files"
    response = requests.get(url, headers=HEADERS)
    response.raise_for_status()
    return response.json()

def check_scope_limit(repo: str, pr_number: int) -> bool:
    files = get_pr_files(repo, pr_number)

    if len(files) > 30:
        logger.info(f"PR #{pr_number} modifies {len(files)} files, which is > 30.")
        return False

    for f in files:
        filename = f.get("filename", "")
        if "Dockerfile" in filename or ".github/workflows/" in filename or "schema" in filename.lower() or "infra" in filename.lower():
            logger.info(f"PR #{pr_number} modifies infrastructure/core file: {filename}")
            return False

    return True



def fetch_pr_diff(repo: str, pr_number: int) -> str:
    url = f"{GITHUB_API_URL}/repos/{repo}/pulls/{pr_number}"
    headers = HEADERS.copy()
    headers["Accept"] = "application/vnd.github.v3.diff"
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text

def analyze_diff(diff: str) -> Dict[str, Any]:
    if not client:
        logger.warning("OpenAI client not initialized. Cannot perform review.")
        return {"approved": False, "comments": "OpenAI API Key not configured."}

    system_prompt = """
You are a Senior Release Automation and Code Quality AI Agent acting as an autonomous gatekeeper.
Review the provided Git diff for a Pull Request based strictly on the following criteria:
1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. Architectural Alignment: Ensure code patterns match established conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

IMPORTANT ZERO HALLUCINATION POLICY: Do not invent rules or vulnerabilities. Base rejection only on concrete, observable lines of code in the diff.

Return your analysis in JSON format with the following structure:
{
    "approved": boolean, // true if all criteria pass, false otherwise
    "comments": "String detailing specific issues found, file names, and line numbers, or a concise summary if approved."
}
"""
    try:
        response = client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": system_prompt},

                {"role": "user", "content": f"Review this diff:\n\n{diff}"}
            ],
            response_format={"type": "json_object"}
        )
        result = response.choices[0].message.content
        return json.loads(result)
    except Exception as e:
        logger.error(f"Error calling OpenAI API: {e}")
        return {"approved": False, "comments": f"Failed to analyze diff: {e}"}


def post_comment(repo: str, pr_number: int, body: str):
    url = f"{GITHUB_API_URL}/repos/{repo}/issues/{pr_number}/comments"
    response = requests.post(url, headers=HEADERS, json={"body": body})
    response.raise_for_status()

def squash_and_merge(repo: str, pr_number: int, commit_title: str, commit_message: str):
    url = f"{GITHUB_API_URL}/repos/{repo}/pulls/{pr_number}/merge"
    data = {
        "commit_title": commit_title,
        "commit_message": commit_message,
        "merge_method": "squash"
    }
    response = requests.put(url, headers=HEADERS, json=data)
    response.raise_for_status()
    return response.json()

def delete_branch(repo: str, branch_name: str):
    url = f"{GITHUB_API_URL}/repos/{repo}/git/refs/heads/{branch_name}"
    response = requests.delete(url, headers=HEADERS)
    response.raise_for_status()


def add_label(repo: str, pr_number: int, label: str):
    url = f"{GITHUB_API_URL}/repos/{repo}/issues/{pr_number}/labels"
    response = requests.post(url, headers=HEADERS, json={"labels": [label]})
    try:
        response.raise_for_status()
    except Exception as e:
        logger.warning(f"Failed to add label {label} to PR #{pr_number}: {e}")


def main():
    repo = GITHUB_REPOSITORY
    if not repo:
        logger.error("GITHUB_REPOSITORY not set.")
        return

    logger.info(f"Starting autonomous PR review for {repo}")

    while True:
        open_prs = get_open_prs(repo)

        # We need a way to track which PRs we've already processed and rejected in this run so we don't loop forever
        # if there are no merged PRs.
        if not hasattr(main, "processed_prs"):
            main.processed_prs = set()

        unprocessed_prs = [pr for pr in open_prs if pr["number"] not in main.processed_prs]

        if not unprocessed_prs:
            logger.info("No more unprocessed PRs.")
            break

        pr = unprocessed_prs[0]
        pr_number = pr["number"]
        branch_name = pr["head"]["ref"]
        head_sha = pr["head"]["sha"]

        main.processed_prs.add(pr_number)

        logger.info(f"Processing PR #{pr_number} (branch: {branch_name})")

        # Merge Conflict Check
        if pr.get("mergeable_state") == "dirty" or pr.get("mergeable") is False:
            logger.info(f"PR #{pr_number} has merge conflicts.")
            post_comment(repo, pr_number, "⚠️ Merge conflict detected. Please rebase with main.")
            add_label(repo, pr_number, "needs-human-review")
            continue

        # CI Status Check
        if not check_ci_status(repo, head_sha):
            logger.info(f"CI failed or pending for PR #{pr_number}.")
            post_comment(repo, pr_number, "❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
            continue

        # Scope Limit
        if not check_scope_limit(repo, pr_number):
            logger.info(f"PR #{pr_number} exceeds scope limits.")
            post_comment(repo, pr_number, "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
            add_label(repo, pr_number, "needs-human-review")
            continue

        # Semantic Review
        diff = fetch_pr_diff(repo, pr_number)
        review_result = analyze_diff(diff)

        if review_result.get("approved"):
            logger.info(f"PR #{pr_number} approved.")
            summary = review_result.get("comments", "Code review passed.")
            body = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n**Summary of changes:**\n{summary}"

            post_comment(repo, pr_number, body)

            try:
                # Merge
                commit_title = f"Auto-merge PR #{pr_number}: {pr.get('title')}"
                squash_and_merge(repo, pr_number, commit_title, summary)
                logger.info(f"Merged PR #{pr_number}.")

                # Delete Branch
                try:
                    delete_branch(repo, branch_name)
                    logger.info(f"Deleted branch {branch_name}.")
                except Exception as e:
                    logger.warning(f"Failed to delete branch {branch_name}: {e}")

                # Sequential merging requirement: Re-fetch open PRs and evaluate again since repo state changed
                logger.info("PR merged. Re-fetching PRs to evaluate subsequent PRs sequentially.")
                # We reset processed_prs so if a previously processed PR was failing CI, we can recheck it?
                # Wait, if we processed and rejected a PR, we probably shouldn't re-process it in the SAME cron run unless its head_sha changed.
                # Let's keep `processed_prs` as is. We just `continue` the while loop to fetch PRs again.
                continue

            except Exception as e:
                logger.error(f"Failed to merge PR #{pr_number}: {e}")

        else:
            logger.info(f"PR #{pr_number} rejected.")
            rejection_comments = review_result.get("comments", "Unknown issues found.")
            body = f"❌ Autonomous Review Failed.\n\n{rejection_comments}"

            post_comment(repo, pr_number, body)
            add_label(repo, pr_number, "changes-requested")
            continue

if __name__ == "__main__":
    main()
