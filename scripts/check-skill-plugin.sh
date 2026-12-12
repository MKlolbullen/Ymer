#!/usr/bin/env bash
# Check that Claude Code and Codex both discover every skill in plugins/ymer-skills
# (roadmap YM-06-02), with the client versions pinned in plugins/clients/package-lock.json,
# each in a clean, throwaway home folder. Needs no API key: it only installs the plugin
# and lists what the client would show the model.
#
#   (cd plugins/clients && npm ci) && scripts/check-skill-plugin.sh
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
plugins="$root/plugins"
bin="$plugins/clients/node_modules/.bin"
claude="${CLAUDE_BIN:-$bin/claude}"
codex="${CODEX_BIN:-$bin/codex}"
skills=$(cd "$plugins/ymer-skills/skills" && ls)

work="$(mktemp -d "${RUNNER_TEMP:-$HOME}/ymer-skill-check.XXXXXX")"
trap 'rm -rf "$work"' EXIT
fail=0

echo "== Claude Code $("$claude" --version)"
"$claude" plugin validate --strict "$plugins/ymer-skills"
"$claude" plugin validate --strict "$plugins"
details=$(
  HOME="$work/claude" CLAUDE_CONFIG_DIR="$work/claude/.claude" bash -c '
    mkdir -p "$HOME"
    "$0" plugin marketplace add "$1" >/dev/null
    "$0" plugin install ymer-skills@ymer >/dev/null
    "$0" plugin details ymer-skills@ymer
  ' "$claude" "$plugins"
)
for s in $skills; do
  if grep -qw -- "$s" <<<"$details"; then echo "claude: found $s"; else echo "claude: MISSING $s"; fail=1; fi
done

echo "== $("$codex" --version)"
mkdir -p "$work/codex-home" "$work/repo" "$work/marketplace"
# Codex adds a marketplace from a git repository; copy the plugins folder into one.
cp -R "$plugins/." "$work/marketplace/"
rm -rf "$work/marketplace/clients"
git -C "$work/marketplace" init -q
git -C "$work/marketplace" add -A
git -C "$work/marketplace" -c user.name=ymer -c user.email=ymer@localhost commit -qm plugin
git -C "$work/repo" init -q
export CODEX_HOME="$work/codex-home"
"$codex" plugin marketplace add "$work/marketplace" >/dev/null 2>&1
"$codex" plugin add ymer-skills@ymer >/dev/null 2>&1
prompt=$(cd "$work/repo" && "$codex" debug prompt-input "list your skills" 2>/dev/null)
for s in $skills; do
  # Listed as "- ymer-skills:<name>: (file: r1/<name>/SKILL.md)".
  if grep -q -- "ymer-skills:$s: (file: [^)]*/$s/SKILL.md)" <<<"$prompt"; then
    echo "codex: found $s"
  else
    echo "codex: MISSING $s"
    fail=1
  fi
done

if [ "$fail" -ne 0 ]; then
  echo "A client did not discover every skill." >&2
  exit 1
fi
echo "Both clients discover all $(wc -w <<<"$skills") skills."
