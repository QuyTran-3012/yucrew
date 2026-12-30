#!/usr/bin/env bash
set +x
set -u
export LC_ALL=C

fail() { printf '%s\n' "$1" >&2; exit 2; }
command -v jq >/dev/null 2>&1 || fail 'Install jq before committing (install jq).'
input=$(cat) || fail 'input-read-error'
printf '%s' "$input" | jq -e -s 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1 \
    || fail 'invalid-json'
cmd=$(printf '%s' "$input" | jq -er '.tool_input.command | strings') || fail 'invalid-command'
cwd=$(printf '%s' "$input" | jq -er '.cwd // "." | strings') || fail 'invalid-cwd'

# Broad detection includes absolute executables, subshells and quoted shell commands.
# Aliases, scripts that call git, and commits outside Claude Code are not seen.
# This hook is not a replacement for gitleaks.
git_word='(^|[^[:alnum:]_])git(\.exe)?([^[:alnum:]_]|$)'
commit_word='(^|[^[:alnum:]_])commit([^[:alnum:]_]|$)'
[[ "$cmd" =~ $git_word ]] || exit 0
rest=" ${cmd#*"${BASH_REMATCH[0]}"}"
[[ "$rest" =~ $commit_word ]] || exit 0

directories=("$cwd")
previous=$cwd
add_directory() {
    local argument=$1 base resolved last=$previous
    case "$argument" in
        '~') argument=$HOME ;;
        '~/'*) argument="$HOME/${argument:2}" ;;
        '$HOME') argument=$HOME ;;
        '$HOME/'*) argument="$HOME/${argument:6}" ;;
        '${HOME}') argument=$HOME ;;
        '${HOME}/'*) argument="$HOME/${argument:8}" ;;
    esac
    case "$argument" in
        *'$'*|*'`'*|'~'?*|*'*'*|*'?'*|*'['*|*']'*) fail 'use a literal path for repository discovery' ;;
    esac
    for base in "$cwd" "$last"; do
        case "$argument" in
            /*|[A-Za-z]:/*) resolved=$argument ;;
            *) resolved="$base/$argument" ;;
        esac
        [[ -d "$resolved" ]] || continue
        resolved=$(cd -- "$resolved" 2>/dev/null && pwd -P) || fail 'directory-resolution-error'
        directories+=("$resolved")
        previous=$resolved
        # An explicit --git-dir commonly names .git, which has no worktree top level.
        if [[ "$resolved" == */.git ]]; then
            directories+=("${resolved%/.git}")
        fi
    done
}

# Tokenize literal shell words without eval. Quotes can join words (--git-dir="...").
# Only git's directory options are collected; -C in grep/tar or a message is data.
parse_command() {
    local text=$1 word='' quote='' char next token pending='' mode='' action='' skip=0 shell_arg=0
    local i started=0
    local -a tokens=()
    for ((i=0; i<${#text}; i++)); do
        char=${text:i:1}
        if [[ "$char" == '\' && "$quote" != "'" ]]; then
            i=$((i + 1))
            [[ $i -lt ${#text} ]] || fail 'use a literal path: incomplete escape'
            next=${text:i:1}
            word+=$next
            started=1
        elif [[ -n "$quote" ]]; then
            if [[ "$char" == "$quote" ]]; then quote=''; else word+=$char; fi
        elif [[ "$char" == '"' || "$char" == "'" ]]; then
            quote=$char
            started=1
        elif [[ ( "$char" == '{' || "$char" == '}' ) && $started == 0 ]]; then
            tokens+=(';')
        elif [[ "$char" == [$' \t\r\n;&|()<>'] ]]; then
            if [[ $started == 1 ]]; then tokens+=("$word"); word=''; started=0; fi
            [[ "$char" == [$' \t\r'] ]] || tokens+=(';')
        else
            word+=$char
            started=1
        fi
    done
    [[ -z "$quote" ]] || fail 'use a literal path: incomplete quote'
    [[ $started == 0 ]] || tokens+=("$word")
    for token in "${tokens[@]}"; do
        if [[ -n "$pending" ]]; then
            if [[ "$pending" == cd || "$pending" == pushd ]]; then
                case "$token" in --|-L|-P|-e|-@|-n) continue ;; esac
            fi
            add_directory "$token"
            pending=''
            continue
        fi
        if [[ $shell_arg == 1 ]]; then
            parse_command "$token"
            shell_arg=0
            continue
        fi
        if [[ $skip == 1 ]]; then skip=0; continue; fi
        if [[ "$token" == ';' ]]; then mode=''; action=''; continue; fi
        if [[ "$token" =~ (^|/)git(\.exe)?$ ]]; then
            mode=git; action=''
        elif [[ "$mode" == git ]]; then
            if [[ "$action" == add ]]; then
                if [[ "$token" == --force || "$token" =~ ^-[^-]*f ]]; then
                    fail 'run git add separately first when using --force/-f'
                fi
            elif [[ -z "$action" ]]; then
                case "$token" in
                    -C|--git-dir|--work-tree) pending=$token ;;
                    -C?*) add_directory "${token:2}" ;;
                    --git-dir=*|--work-tree=*) add_directory "${token#*=}" ;;
                    -c|--config-env) skip=1 ;;
                    -*) ;;
                    *) action=$token ;;
                esac
            fi
        elif [[ "$token" == cd || "$token" == pushd ]]; then
            pending=$token
        elif [[ "$token" =~ (^|/)(bash|sh)(\.exe)?$ ]]; then
            mode=shell
        elif [[ "$mode" == shell && "$token" =~ ^-[^-]*c ]]; then
            shell_arg=1
        fi
    done
    [[ -z "$pending" ]] || fail 'use a literal path: missing directory argument'
}
parse_command "$cmd"

roots=()
declare -A seen_roots=()
for directory in "${directories[@]}"; do
    root=$(git -C "$directory" rev-parse --show-toplevel 2>/dev/null) || continue
    if [[ -z "${seen_roots[$root]+present}" ]]; then
        seen_roots["$root"]=1
        roots+=("$root")
    fi
done
[[ ${#roots[@]} -gt 0 ]] || fail 'git-scan-error'
scratch=$(mktemp -d) || fail 'scan-temp-error'
trap 'rm -rf "$scratch"' EXIT

name_rule='(^|/)(antigravity-oauth-toke[n]|google_accounts\.jso[n]|settings\.local\.jso[n]|\.en[v](\..*)?)$'
rules=(anthropic-key anthropic-auth private-key-json private-key-pem github-token google-key)
patterns=(
    'sk[-]ant-[A-Za-z0-9_-]{20,}'
    'ANTHROPIC_AUTH_TOKE[N]"?[[:space:]]*[:=][[:space:]]*"?[A-Za-z0-9_-]{20,}'
    '"private_ke[y]"[[:space:]]*:'
    'BEGIN [A-Z ]*PRIVATE KE[Y]'
    'gh[p]_[A-Za-z0-9]{30,}'
    'AIz[a][0-9A-Za-z_-]{35}'
)
combined=$(IFS='|'; printf '%s' "${patterns[*]}")
blocked=0
file_number=0
sensitive_name() { [[ "$1" =~ $name_rule && "${1##*/}" != .env.example ]]; }
scan_file() {
    local path=$1 source=$2 label match line line_number rule sensitive=0 status
    file_number=$((file_number + 1))
    sensitive_name "$path" && sensitive=1
    label=$(printf '%s' "$path" | tr -d '[:cntrl:]') || fail 'path-filter-error'
    sensitive_name "$label" && sensitive=1
    for rule in "${patterns[@]}"; do
        [[ "$path" =~ $rule || "$label" =~ $rule ]] && sensitive=1
    done
    [[ $sensitive == 1 ]] && label="file#$file_number"
    if sensitive_name "$path"; then
        printf 'sensitive-name %s:1\n' "$label" >&2
        blocked=1
    fi
    if [[ "$source" == index ]]; then
        git -C "$cwd" show ":$path" >"$scratch/content" 2>/dev/null || fail 'git-scan-error'
    else
        [[ -e "$cwd/$path" || -L "$cwd/$path" ]] || return 0
        if [[ -L "$cwd/$path" ]]; then
            readlink -n -- "$cwd/$path" >"$scratch/content" 2>/dev/null || fail 'symlink-read-error'
        elif [[ -f "$cwd/$path" ]]; then
            cat -- "$cwd/$path" >"$scratch/content" 2>/dev/null || fail 'file-read-error'
        else
            fail 'unsupported-worktree-entry'
        fi
    fi
    # Grep handles all file bytes once; Bash examines only matching lines, never logs them.
    grep -anE "$combined" "$scratch/content" >"$scratch/matches" 2>/dev/null
    status=$?
    [[ $status == 0 || $status == 1 ]] || fail 'grep-scan-error'
    while IFS= read -r match || [[ -n "$match" ]]; do
        line_number=${match%%:*}
        [[ "$line_number" =~ ^[0-9]+$ ]] || fail 'grep-output-error'
        line=${match#*:}
        for ((rule=0; rule<${#patterns[@]}; rule++)); do
            if [[ "$line" =~ ${patterns[rule]} ]]; then
                printf '%s %s:%s\n' "${rules[rule]}" "$label" "$line_number" >&2
                blocked=1
            fi
        done
    done <"$scratch/matches"
}
# Scan index AND all worktree changes, including untracked files. An unstaged secret
# can intentionally block a pathspec commit or an add-before-commit command.
for cwd in "${roots[@]}"; do
    git -C "$cwd" diff --cached --name-only --diff-filter=ACMRT -z >"$scratch/index" 2>/dev/null \
        || fail 'git-scan-error'
    git -C "$cwd" ls-files --modified --others --exclude-standard -z >"$scratch/worktree" 2>/dev/null \
        || fail 'git-scan-error'
    for source in index worktree; do
        while IFS= read -r -d '' path; do
            scan_file "$path" "$source"
        done <"$scratch/$source"
    done
done
[[ $blocked == 0 ]] || exit 2
exit 0
