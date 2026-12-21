"""Repo guardrails that bind every committer, not just Claude Code.

.claude/hooks/guard.py only runs inside Claude Code sessions. This script applies
the same commit rules to anyone (a person, Gemini in Antigravity, any other tool):

  python .githooks/check_commit.py          pre-commit mode: judge what is STAGED
  python .githooks/check_commit.py --ci     CI mode: judge the checked-out tree

Wired up by .githooks/pre-commit once `git config core.hooksPath .githooks` has
been run in the clone, and by .github/workflows/verify.yml on every push to master.

It blocks a commit that:
  - deletes or renames protocol-slugs.csv or generate-protocols.py
  - stages a --skip-pages build of protocols.js (strips every card link and badge)
  - touches pipeline files while rp_verify.py fails

What it cannot do: stop a delete before the commit, or tell a hand-edit of the
slug ledger from a generator run. rp_verify.py's ledger check is the backstop.
`git commit --no-verify` skips this hook; the CI workflow still reports it.
Exit code 0 = allowed, 1 = blocked.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.claude' / 'hooks'))
import guard  # noqa: E402  (shares the rule lists and checks with the Claude hook)


def git(*args):
    return subprocess.run(['git', *args], cwd=ROOT, text=True, capture_output=True,
                          encoding='utf-8', errors='replace')


def staged_changes():
    """[(status letter, path)] for the staged diff; renames report the old path."""
    out = git('diff', '--cached', '--name-status', '-M').stdout
    rows = []
    for line in out.splitlines():
        parts = line.split('\t')
        if len(parts) >= 2:
            rows.append((parts[0][:1], parts[1]))
    return rows


def run_verify(full):
    args = [sys.executable, 'rp_verify.py']
    if not full:
        args += ['--ledger', '--sitemap', '--jsonld', '--pages']
    r = subprocess.run(args, cwd=ROOT, text=True, capture_output=True,
                       encoding='utf-8', errors='replace')
    if r.returncode == 0:
        return None
    return '\n'.join(((r.stdout or '') + (r.stderr or '')).strip().splitlines()[-25:])


def block(message):
    print('\nCOMMIT BLOCKED by .githooks/check_commit.py\n', file=sys.stderr)
    print(message, file=sys.stderr)
    print('\nFix the problem and commit again. Rules: CLAUDE.md, '
          '"Guardrails for every committer".', file=sys.stderr)
    return 1


def pre_commit():
    changes = staged_changes()
    for status, path in changes:
        if path in guard.PRECIOUS and status in ('D', 'R'):
            return block('%s is being deleted or renamed. The slug ledger pins every '
                         'protocol URL and the generator is the only one; neither may '
                         'be removed. If this is truly intended, the site owner must '
                         'do it by hand.' % path)

    paths = [p for _, p in changes]
    if 'protocols.js' in paths:
        staged = git('show', ':protocols.js')
        if staged.returncode == 0 and guard.skip_pages_build(staged.stdout):
            return block('The staged protocols.js is a --skip-pages build (entries lack '
                         'their page path and tags). Committing it strips every card '
                         'link and badge. Run python generate-protocols.py (no flags) '
                         'and stage the result.')

    if any(p.startswith(guard.WATCHED) for p in paths):
        unstaged = git('diff', '--name-only').stdout.split()
        if any(p.startswith(guard.WATCHED) for p in unstaged):
            print('note: pipeline files also have unstaged changes; rp_verify.py checks '
                  'the working copy, so stage or stash them for an exact result.',
                  file=sys.stderr)
        tail = run_verify(full=False)
        if tail:
            return block('rp_verify.py fails:\n' + tail)
    return 0


def ci():
    for name in guard.PRECIOUS:
        if not (ROOT / name).exists():
            return block('%s is missing from the repository.' % name)
    if guard.skip_pages_build():
        return block('protocols.js is a --skip-pages build. Run python '
                     'generate-protocols.py (no flags), commit and push.')
    tail = run_verify(full=True)
    if tail:
        return block('rp_verify.py fails:\n' + tail)
    print('check_commit: all checks passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(ci() if '--ci' in sys.argv else pre_commit())
