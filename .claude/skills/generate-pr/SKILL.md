---
name: generate-pr
description: Draft or create a pull request for CS-Job-Poster using the repository contribution docs and PR template. Use when asked to generate, write, or open a PR.
user-invocable: true
---

# Generate Pull Request

Generate a PR title and description from the current branch's changes. If asked only for a draft or description, return the text; create the PR on GitHub when opening it is authorized.

## Steps

### 1. Gather context

Before drafting, read these files from the repository root:

- `docs/CONTRIBUTING.md`, especially “Pull requests and issues”, for the current writing requirements.
- `.github/pull_request_template.md` for the current description structure.
- Relevant guides in `docs/` for behavior affected by the branch.

Treat the contribution docs and template as the source of truth; do not substitute
an older or generic PR format. If either required file is unavailable, report the
missing file before creating a PR rather than silently guessing its requirements.

Run these commands to understand the branch:

```
git branch --show-current
git log main..HEAD --oneline
git diff main..HEAD --stat
git diff main..HEAD
```

If the branch has no commits ahead of main, tell the user there's nothing to PR.

### 2. Generate the PR title

- Under 70 characters
- Use conventional style: `Add ...`, `Fix ...`, `Update ...`, `Remove ...`
- Describe the user-facing change, not implementation details

### 3. Generate the PR description

Fill the repository template using the diff and current docs as evidence.

- Always include `## Why` and `## What changed`, each with meaningful content.
- Explain the problem or motivation under Why and the actual change and resulting behavior under What changed.
- Prefer a short sentence or a few plain-language bullets per section. Add longer explanations only when needed for understanding.
- Do not invent a cause or claim tests passed without evidence. Add concise verification details when relevant.
- Before returning a draft or creating a PR, check the final body against the contribution docs and template. Remove template guidance comments and empty placeholders.

### 4. Create the PR

When opening a PR is authorized, check `gh pr view --json url` first to avoid creating a duplicate. If one exists, report its URL; edit it only when requested. Otherwise, save the exact description to a temporary Markdown file and create the PR:

```
gh pr create --title "<title>" --body-file <description-file>
```

Preserve actual newlines in the description file. Target `main` by default.

If `gh` is not available or not authenticated, output the title and description as markdown so the user can copy-paste.

### 5. Report

Print the PR URL when done.
