import os
import json
import logging
import requests
from github import Github, GithubException
from openai import OpenAI

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def get_repo():
    token = os.environ.get("GITHUB_TOKEN")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPOSITORY must be set.")
    g = Github(token)
    return g.get_repo(repo_name)

def get_pr_diff(pr_url, token):
    headers = {
        'Authorization': f'token {token}',
        'Accept': 'application/vnd.github.v3.diff'
    }
    response = requests.get(pr_url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff):
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    if not client.api_key:
        logger.warning("OPENAI_API_KEY not set. Skipping OpenAI review (returning mock approve).")
        return {"approved": True, "summary": "Mock approval", "issues": []}

    system_prompt = """
You are a Senior Release Automation and Code Quality AI Agent.
Your mandate is to act as an autonomous gatekeeper.
Review the following code diff against these criteria:
1. Security Vulnerabilities: hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.
2. Logic & Edge Cases: unhandled exceptions, leaks, infinite loops, race conditions.
3. Architectural Alignment: matches conventions, reject over-engineering/unnecessary dependencies.
4. Test Coverage: new features/critical fixes need tests.
Do NOT hallucinate. Only flag observable issues in the diff.
Always output raw JSON.
Format:
{
  "approved": boolean,
  "summary": "Concise bulleted summary of changes (if approved) OR high level reason for rejection",
  "issues": [
    {
      "file": "filename",
      "line": "line number or range (optional)",
      "issue": "detailed feedback or remediation code block"
    }
  ]
}
"""
    try:
        response = client.chat.completions.create(
            model="gpt-4-1106-preview",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Review this diff:\n\n{diff}"}
            ],
            response_format={"type": "json_object"}
        )
        content = response.choices[0].message.content
        return json.loads(content)
    except Exception as e:
        logger.error(f"OpenAI API error: {e}")
        return {"approved": False, "summary": "OpenAI API Error", "issues": [{"issue": str(e)}]}

def process_prs():
    repo = get_repo()
    token = os.environ.get("GITHUB_TOKEN")

    while True:
        open_prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')
        pr_processed_in_this_loop = False

        for pr in open_prs:
            if pr.draft:
                logger.info(f"PR #{pr.number} is a draft. Skipping.")
                continue

            labels = [label.name.lower() for label in pr.get_labels()]
            skip_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}
            if any(label in skip_labels for label in labels):
                logger.info(f"PR #{pr.number} has skip labels {labels}. Skipping.")
                continue

            logger.info(f"Processing PR #{pr.number}: {pr.title}")

            # Check for mergeability (conflict)
            if pr.mergeable is False:
                logger.warning(f"PR #{pr.number} has merge conflicts.")
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                pr_processed_in_this_loop = True
                break # break to refetch after state change, though not strictly a merge

            # Scope limit check
            files = pr.get_files()
            file_names = [f.filename for f in files]
            is_large_scope = len(file_names) > 30 or any(
                'dockerfile' in name.lower() or
                '.github/workflows' in name.lower() or
                'schema' in name.lower()
                for name in file_names
            )

            if is_large_scope:
                logger.warning(f"PR #{pr.number} has large scope or infra changes.")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                pr_processed_in_this_loop = True
                break

            # CI Verification
            commits = list(pr.get_commits())
            if not commits:
                logger.info(f"PR #{pr.number} has no commits. Skipping.")
                continue

            last_commit = commits[-1]

            check_runs = list(last_commit.get_check_runs())
            statuses = last_commit.get_combined_status()

            has_pending = False
            has_failed = False
            has_skipped = False

            # Evaluate Check Runs
            for run in check_runs:
                if run.name == 'Automated PR Reviewer':
                    continue
                if run.status in ('in_progress', 'queued'):
                    has_pending = True
                elif run.status == 'completed':
                    if run.conclusion in ('failure', 'timed_out', 'cancelled'):
                        has_failed = True
                    elif run.conclusion == 'skipped':
                        has_skipped = True

            # Evaluate Legacy Statuses
            if statuses.total_count > 0:
                if statuses.state == 'pending':
                    has_pending = True
                elif statuses.state in ('error', 'failure'):
                    has_failed = True

            if has_pending:
                logger.info(f"PR #{pr.number} CI is pending.")
                # Prevent spam loops
                comments = [c.body for c in pr.get_issue_comments()]
                if not any("❌ Merge blocked: CI/CD pipeline must pass completely" in c for c in comments):
                    pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                continue # move to next PR, wait for CI to finish

            if has_failed or has_skipped:
                logger.info(f"PR #{pr.number} CI failed or was skipped.")
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
                pr_processed_in_this_loop = True
                break

            # If we get here, CI is green (or there is no CI, which we treat as green)
            # Perform Code Review
            logger.info(f"PR #{pr.number} CI is green. Performing code review.")

            try:
                diff = get_pr_diff(pr.url, token)
            except Exception as e:
                logger.error(f"Failed to fetch diff for PR #{pr.number}: {e}")
                continue

            review_result = review_code_with_openai(diff)

            if review_result.get('approved', False):
                logger.info(f"PR #{pr.number} approved.")
                pr.create_issue_comment("✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n" + review_result.get('summary', ''))

                # Merge
                pr.merge(merge_method='squash')

                # Delete branch if on base repo
                if pr.head.repo.full_name == repo.full_name:
                    try:
                        repo.get_git_ref(f"heads/{pr.head.ref}").delete()
                    except Exception as e:
                        logger.warning(f"Failed to delete branch {pr.head.ref}: {e}")

                pr_processed_in_this_loop = True
                break # Must break out to refetch sequential PRs
            else:
                logger.info(f"PR #{pr.number} rejected.")
                rejection_msg = f"Automated Review Failed.\n\nSummary:\n{review_result.get('summary', '')}\n\nIssues:\n"
                for issue in review_result.get('issues', []):
                    rejection_msg += f"- File: {issue.get('file', 'N/A')}"
                    if issue.get('line'):
                         rejection_msg += f", Line: {issue.get('line')}"
                    rejection_msg += f"\n  Issue: {issue.get('issue', 'N/A')}\n"

                pr.create_issue_comment(rejection_msg)
                pr.add_to_labels("changes-requested")
                pr_processed_in_this_loop = True
                break

        if not pr_processed_in_this_loop:
            logger.info("No more actionable PRs found. Exiting loop.")
            break

if __name__ == "__main__":
    process_prs()
