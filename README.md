# git-why

**git-why** is a reverse documentation tool for Git. Give it a file, a line range, or a function, and it collects the history that explains why that code looks the way it does: commits and their reasoning, reverts, renamed files, linked issues, blame, unresolved comments, and files that tend to change at the same time.

A [post by @sonuv_dev on X](https://x.com/sonuv_dev/status/2135764285959930360) described the need:

> Someone should build a reverse documentation tool
>
> Instead of asking Claude Opus 5.6 to explain what my code does, give it access to the commit history, old issues and abandoned pull requests

git-why gathers this evidence locally, without an LLM or an API key. Read the dossier yourself, attach it to a code review, or paste a size-limited prompt into the AI assistant of your choice.

## Install

Requires Python 3.9 or newer and Git 2.20 or newer.

```sh
pip install git+https://github.com/camdenbentley/git-why
```

To run from a checkout without installing:

```sh
PYTHONPATH=src python3 -m git_why src/client.py
```

## Quick start

The [examples](examples/) folder describes a synthetic history of a shipping client. Generate its Git repository with:

```sh
python3 examples/build_demo.py /tmp/git-why-demo
git-why -C /tmp/git-why-demo shop/shipping.py --list-symbols
```

Output:

```text
    9-9     variable  TIMEOUT_SECONDS
   12-32    function  get_shipping_rate
   35-36    function  normalize_currency
```

Find out why the timeout has its current value:

```sh
git-why -C /tmp/git-why-demo shop/shipping.py --symbol TIMEOUT_SECONDS --as-of 2026-12-30
```

Output:

````markdown
# Why: TIMEOUT_SECONDS (shop/shipping.py:9-9)

Revision: `4eb0f5556942` · Ages as of 2026-12-30. All dates are UTC.

## Summary

- **Changes:** 2 commit(s), +2 / -1 lines
- **Period:** 2025-03-04 to 2025-06-18
- **Authors:** Luis Ortega (1), Maya Chen (1)
- **Formatting or minor cleanup:** 0 commit(s)
- **Current lines:** 1

## File history

- 2025-11-20 `eccbe38b`: `shop/rates.py` → `shop/shipping.py` (rename, Priya Nair)

## Issues, pull requests and links

| Reference | Type | Relation | Sources | URL |
| --- | --- | --- | --- | --- |
| #42 | issue or pr | closes | 4618d1bb | https://github.com/acme/shop/issues/42 |
| SHOP-101 | ticket | mentions | d71754da |  |

## Files that change together

Based on 2 commit(s); excludes root commits and commits touching too many files.

| File | Shared commits | Share | Last shared change |
| --- | --- | --- | --- |
| tests/test_shipping.py | 2 | 100% | 2025-06-18 |
| config/shipping.ini | 1 | 50% | 2025-06-18 |

## Blame

| Author | Lines | Share | Oldest | Newest |
| --- | --- | --- | --- | --- |
| Luis Ortega | 1 | 100% | 2025-06-18 | 2025-06-18 |

Line ages: 0 under 30 days, 0 30–179 days, 0 180–364 days, 1 365 days or more.

| Lines | Commit | Author | Date | Age (days) | Subject |
| --- | --- | --- | --- | --- | --- |
| 9 | 4618d1bb | Luis Ortega | 2025-06-18 | 559 | Increase shipping timeout to 30 seconds |

## Churn by month

| Month | Commits | Added | Deleted |
| --- | --- | --- | --- |
| 2025-03 | 1 | 1 | 0 |
| 2025-06 | 1 | 1 | 1 |

## Commit history (newest first)

### 4618d1bb — Increase shipping timeout to 30 seconds

Luis Ortega · 2025-06-18 · `shop/rates.py` · +1 / -1 · priority 42

```
The carrier's rate API takes up to 22 seconds during warehouse cutoffs.
A 5-second timeout caused checkout failures every afternoon.

Fixes #42.
```

```diff
@@ -7,1 +7,1 @@
-TIMEOUT_SECONDS = 5
+TIMEOUT_SECONDS = 30
```

### d71754da — Add shipping rate lookup

Maya Chen · 2025-03-04 · `shop/rates.py` · +1 / -0 · priority 42

```
Checkout needs a shipping quote before showing the payment page. See SHOP-101.
```

```diff
@@ -0,0 +7,1 @@
+TIMEOUT_SECONDS = 5
```
````

Looking at the whole function also reveals an earlier, reverted attempt at retries:

```sh
git-why -C /tmp/git-why-demo shop/shipping.py::get_shipping_rate --as-of 2026-12-30
```

Excerpt:

```markdown
## File history

- 2025-11-20 `eccbe38b`: `shop/rates.py` → `shop/shipping.py` (rename, Priya Nair)

## Reverts and reintroductions

- c315634e reverts 695e457d (explicit commit message).
- eaa0e370 reintroduces 4 line(s), originally added in 695e457d, removed in c315634e.
```

See the complete [example dossier](examples/sample-dossier.md) and [example prompt](examples/sample-prompt.md).

## Usage

```sh
# Whole file, following renames
git-why src/client.py

# Selected lines (1-based and inclusive)
git-why src/client.py:10-40

# A function, method, class, or module-level variable
git-why src/client.py --symbol Client.fetch
git-why src/client.py::Client.fetch

# Prepare a prompt for an LLM, limited to 12,000 characters
git-why src/client.py --symbol Client.fetch --format prompt --max-chars 12000 > why-prompt.md

# Save machine-readable data
git-why src/client.py --format json --output why.json

# Include GitHub issue and pull request descriptions and comments
git-why src/client.py --symbol Client.fetch --format prompt --github --github-comments

# Investigate an older version, ignoring whitespace-only changes
git-why src/client.py --rev v1.4.0 --ignore-whitespace
```

Register it as a Git alias if you prefer:

```sh
git config --global alias.why '!git-why'
git why src/client.py:10-40
```

### What the dossier contains

| Section | Details |
| --- | --- |
| Summary and churn | Number of changes, added and deleted lines, authors, date range, and monthly activity. |
| File history | Every rename found while following the file backward. |
| Reverts and reintroductions | Reverts declared in commit messages, exact inversions of earlier changes, and lines removed and later restored. |
| Issues, pull requests and links | Referenced issues, tickets, and URLs, including references in merged pull request messages and current comments. |
| Unresolved comments | TODO, FIXME, HACK, XXX, WORKAROUND, and BUG comments in the selected code. |
| Files that change together | Other files changed in the same commits and the percentage of relevant commits they share. |
| Blame | Author and date for current lines, grouped into ranges, and the age of those lines. |
| Commit history | Author, date, full message, path at the time, and relevant diff for each change. |

### Selecting code

Paths are relative to the current directory, or to the directory passed with `-C`. If an existing filename contains a colon, that exact filename takes precedence. Use `--lines` or `--symbol` to disambiguate.

Python symbols are located with the Python AST and include decorators and nested classes. For JavaScript, TypeScript, Go, Rust, Java, C, C++, C#, and similar languages, git-why uses declaration patterns and brace matching. Ruby symbols are located using `end` blocks. Detection for non-Python languages is approximate; use a line range if a boundary is incorrect. Once a symbol is located, Git tracks those lines backward through history.

### References

git-why recognizes:

- GitHub references: `#123`, `Fixes #123`, `Closes #1, #2`, `GH-123`, `PR 12`, `owner/repo#123`, and GitHub issue, pull request, and discussion URLs.
- Jira-style tickets such as `PAY-42` and Jira browse URLs. Common standards such as `UTF-8` and `SHA-256` are ignored.
- GitLab issue and merge request URLs, and other HTTP or HTTPS URLs.

Local issue numbers link to the GitHub repository of `origin`, or to another GitHub remote. `--github-repo OWNER/REPO` overrides this.

### Offline discussions

Use `--discussions FILE` to include locally stored issues, tickets, comments, or decision records without making network requests:

```sh
git-why -C /tmp/git-why-demo shop/shipping.py --discussions examples/discussions.json
```

The [example archive](examples/discussions.json) has this structure:

```json
{
  "schema_version": 1,
  "discussions": [
    {
      "repo": "acme/shop",
      "number": 42,
      "title": "Checkout fails during warehouse cutoff",
      "state": "closed",
      "body": "Shipping requests time out before the carrier responds.",
      "comments": [
        {"author": "Luis Ortega", "body": "Increasing the timeout resolved the failures."}
      ]
    },
    {
      "ticket": "SHOP-101",
      "title": "Show shipping rates before payment"
    }
  ]
}
```

Each entry matches a referenced `number`, `ticket`, or exact `url`. Omit `repo` on a numbered entry to match the local repository. You can also attach a decision record directly with `"commits": ["4618d1bb"]`, using commit hashes of at least seven characters. Only discussions matching the selected code are included. Repeat `--discussions` to load several files. Archive and output paths are relative to the shell's current directory, even when `-C` is used.

To keep GitHub discussions for later offline use:

```sh
git-why src/client.py --github --github-comments --save-discussions discussions.json
git-why src/client.py --discussions discussions.json
```

Saving merges new discussions into an existing archive and preserves entries concerning other files. If both `--discussions` and `--github` are given, archived discussions are used first and only unmatched references are fetched. A previously saved JSON dossier can also be passed to `--discussions`. Review archives before committing or sharing them, because they can contain private discussion content.

### Output budget

`--max-chars N` limits the entire output, including formatting and the final newline. JSON remains valid when reduced. Prompts default to 24,000 characters; Markdown and JSON are unlimited by default. Set `--max-chars 0` to disable the limit.

When output is too large, git-why removes diff context, shortens details, and omits less informative commits. Commits receive higher priority when they explain a reason, reference issues, introduced the code, reverted or restored something, or still account for current lines. Formatting changes receive lower priority. Summary statistics continue to describe all collected commits. If even the minimal output cannot fit, the command exits with an error.

### GitHub lookup

Only `--github` makes network requests. It calls the GitHub REST API without authentication unless `GITHUB_TOKEN` is set. By default it fetches at most 20 referenced issues and pull requests. Closed pull requests that were never merged are labeled **closed without merging**, which can identify an abandoned approach.

If the network is unavailable, a reference is missing, or GitHub rate-limits requests, git-why still produces the local dossier and adds a warning.

## Options

| Option | Description | Default |
| --- | --- | --- |
| `-C, --directory DIR` | Run as if started in DIR. | Current directory |
| `-s, --symbol NAME` | Analyze a function, method, class, or module-level variable. | — |
| `-L, --lines START-END` | Analyze a line range; a single line number is also accepted. | — |
| `--rev REV` | Analyze a commit, branch, or tag. | `HEAD` |
| `-f, --format FORMAT` | `markdown`, `json`, or `prompt`. | `markdown` |
| `-o, --output FILE` | Write output to a file. | Standard output |
| `--max-chars N` | Maximum output characters; 0 means unlimited, otherwise at least 1000. | 24000 for prompt; otherwise unlimited |
| `-n, --limit N` | Number of recent changes to collect; 0 collects all. | 100 |
| `-U, --context N` | Lines of context around changes, from 0 to 20. | 3 |
| `--order ORDER` | Commit order: `newest`, `oldest`, or `priority`. | `newest`; `oldest` for prompt |
| `-w, --ignore-whitespace` | Ignore whitespace-only changes in history and blame. | Off |
| `--no-diff` | Omit diffs. | Off |
| `--include-code` | Include selected code in Markdown or JSON; prompts always include it. | Off |
| `--max-cochanged N` | Maximum number of co-changing files to show. | 15 |
| `--max-cochange-files N` | Ignore commits touching more than N files when counting co-changes. | 50 |
| `--as-of DATE` | Calculate ages relative to an ISO date or timestamp. | Now |
| `--github` | Fetch referenced GitHub issues and pull requests. | Off |
| `--github-repo OWNER/REPO` | Set the GitHub repository used for references. | Detected from remotes |
| `--github-limit N` | Maximum number of GitHub references to fetch. | 20 |
| `--github-comments` | Also fetch up to 30 conversation comments per GitHub reference; requires `--github`. | Off |
| `--discussions FILE` | Read offline discussions from a JSON archive or saved JSON dossier. Repeatable. | None |
| `--save-discussions FILE` | Save and merge discussions into a local JSON archive. | None |
| `--list-symbols` | List symbols in the file and exit. | Off |
| `-q, --quiet` | Hide warnings on standard error; they remain in the dossier. | Off |
| `--version` | Show the version. | — |

The exit status is 0 on success and 2 for invalid input or other errors.

## Library usage

```python
from git_why import analyze, render

dossier = analyze(
    "shop/shipping.py::get_shipping_rate",
    directory="/tmp/git-why-demo",
)
print(render(dossier, format="prompt", max_chars=12000))
```

`analyze` returns a dictionary with the same fields as the JSON export.

## Privacy and limitations

- git-why does not change commits, branches, the index, or working files.
- Dossiers include author names but not author email addresses. Commit messages and code may still contain sensitive information, so review a dossier before sharing it.
- Analysis uses committed content. Uncommitted changes produce a warning, and line numbers refer to the analyzed commit.
- A shallow clone produces an incomplete history and a warning. Use `git fetch --unshallow` to retrieve the rest.
- Git detects renames based on similarity. A manual revert that only partially undoes a change may go undetected unless its commit message identifies the revert.
- Co-change counts exclude the repository's initial commits and very large commits, because initial commits would make every file appear related.
- If the repository root contains `.git-blame-ignore-revs`, blame skips the revisions listed there.
- References from merge commits are collected from recent merges on the first-parent history. Changes made only while resolving a merge may not appear as separate history entries.

## Contributing

Bug reports and pull requests are welcome. Run the tests with:

```sh
python -m unittest discover -s tests -v
```

Tests create temporary Git repositories and do not access the network. Please keep the project compatible with Python 3.9 and dependent only on the standard library.

## License

[MIT](LICENSE) © 2026 Camden Bentley
