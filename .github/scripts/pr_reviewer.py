import os
import json
import requests
from github import Github, GithubException

APPROVAL_MSG = '✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.'
CONFLICT_MSG = '⚠️ Merge conflict detected. Please rebase with main.'
LARGE_SCOPE_MSG = '🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.'
CI_BLOCK_MSG = '❌ Merge blocked: CI/CD pipeline must pass completely before automated review.'

IGNORE_LABELS = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

def get_repo():
    token = os.getenv('PAT')
    repo_name = os.getenv('GITHUB_REPOSITORY')
    if not token or not repo_name:
        raise ValueError("Missing PAT or GITHUB_REPOSITORY environment variable")
    g = Github(token)
    return g.get_repo(repo_name)

def get_diff(pr, token):
    headers = {
        'Authorization': f'token {token}',
        'Accept': 'application/vnd.github.v3.diff'
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff):
    from openai import OpenAI
    client = OpenAI(api_key=os.getenv('OPENAI_API_KEY'))

    system_prompt = (
        "You are a Senior Release Automation and Code Quality AI Agent. "
        "Review the provided PR diff. "
        "Evaluate strictly based on the following criteria: "
        "1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies. "
        "2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions. "
        "3. Architectural Alignment: Ensure code patterns match established repository conventions. Reject over-engineered solutions or unnecessary external dependencies. "
        "4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff. "
        "Always output raw JSON with the following structure: "
        "{'approved': true/false, 'comments': 'Markdown formatted string detailing files and lines where issues were found, or a concise summary if approved'} "
        "Zero Hallucination Policy: Do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code."
    )

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Diff:\n{diff}"}
        ]
    )

    return json.loads(response.choices[0].message.content)

def check_ci_status(pr):
    commit = pr.get_commits().reversed[0]

    for check in commit.get_check_runs():
        if check.name == 'Automated PR Reviewer':
            continue
        if check.status != 'completed' or check.conclusion in ['failure', 'cancelled', 'skipped', 'action_required', 'timed_out']:
            return False

    combined_status = commit.get_combined_status()
    if combined_status.state in ['pending', 'error', 'failure']:
        return False

    return True

def has_posted_comment(pr, msg_snippet):
    for comment in pr.get_issue_comments():
        if msg_snippet in comment.body:
            return True
    return False

def check_infrastructure_or_large_scope(pr):
    files = list(pr.get_files())
    if len(files) > 30:
        return True

    for f in files:
        filename = f.filename.lower()
        if 'dockerfile' in filename or '.github/workflows' in filename or 'schema' in filename:
            return True
    return False

def process_queue():
    repo = get_repo()

    # Tracking processed PRs to avoid duplicate comments
    processed_prs = set()

    while True:
        prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')

        merged_any = False

        for pr in prs:
            if pr.number in processed_prs:
                continue

            if pr.draft:
                continue

            labels = {l.name.lower() for l in pr.get_labels()}
            if labels.intersection(IGNORE_LABELS):
                continue

            if pr.mergeable is False:
                if not has_posted_comment(pr, CONFLICT_MSG):
                    pr.create_issue_comment(CONFLICT_MSG)
                pr.add_to_labels('needs-human-review')
                processed_prs.add(pr.number)
                continue

            if check_infrastructure_or_large_scope(pr):
                if not has_posted_comment(pr, LARGE_SCOPE_MSG):
                    pr.create_issue_comment(LARGE_SCOPE_MSG)
                pr.add_to_labels('needs-human-review')
                processed_prs.add(pr.number)
                continue

            if not check_ci_status(pr):
                if not has_posted_comment(pr, 'Merge blocked: CI/CD pipeline must pass completely'):
                    pr.create_issue_comment(CI_BLOCK_MSG)
                pr.add_to_labels('needs-human-review')
                processed_prs.add(pr.number)
                continue

            token = os.getenv('PAT')
            diff = get_diff(pr, token)

            review_result = review_code_with_openai(diff)

            if review_result.get('approved'):
                # Add summary comment before approval message (requested in prompt: "Generate a concise, bulleted summary of the changes for the PR timeline.")
                summary = review_result.get('comments', '')
                pr.create_issue_comment(f"{summary}\n\n{APPROVAL_MSG}")

                pr.merge(merge_method='squash')

                if pr.head.repo.full_name == repo.full_name:
                    try:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                    except Exception:
                        pass

                merged_any = True
                break # Re-fetch queue sequentially
            else:
                pr.create_issue_comment(review_result.get('comments', 'Rejected based on code review.'))
                pr.add_to_labels('changes-requested')
                processed_prs.add(pr.number)

        if not merged_any:
            break

if __name__ == "__main__":
    process_queue()
