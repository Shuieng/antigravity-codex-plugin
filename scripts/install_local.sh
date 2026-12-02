#!/usr/bin/env bash
set -euo pipefail

# Preserve trailing newlines in directory names across command substitutions.
resolve_physical_dir() {
  local target="$1" out
  out="$(cd -P "${target}" && pwd -P && printf x)" || return
  PHYSICAL_DIR_OUT="${out%$'\n'x}"
}

parent_dir_preserve_newlines() {
  local raw="$1"
  while [[ "${raw}" != "/" && "${raw}" == */ ]]; do
    raw="${raw%/}"
  done
  if [[ "${raw}" == "/" ]]; then
    DIRNAME_OUT="/"
  elif [[ "${raw}" == */* ]]; then
    DIRNAME_OUT="${raw%/*}"
    DIRNAME_OUT="${DIRNAME_OUT:-/}"
  else
    DIRNAME_OUT="."
  fi
}

readlink_preserve_newlines() {
  local out
  out="$(readlink "$1" && printf x)" || return
  READLINK_OUT="${out%$'\n'x}"
}

SCRIPT_SOURCE="${BASH_SOURCE[0]}"
while [[ -L "${SCRIPT_SOURCE}" ]]; do
  parent_dir_preserve_newlines "${SCRIPT_SOURCE}"
  resolve_physical_dir "${DIRNAME_OUT}"
  SCRIPT_DIR="${PHYSICAL_DIR_OUT}"
  readlink_preserve_newlines "${SCRIPT_SOURCE}"
  SCRIPT_SOURCE="${READLINK_OUT}"
  [[ "${SCRIPT_SOURCE}" != /* ]] && SCRIPT_SOURCE="${SCRIPT_DIR}/${SCRIPT_SOURCE}"
done
parent_dir_preserve_newlines "${SCRIPT_SOURCE}"
resolve_physical_dir "${DIRNAME_OUT}/.."
REPO_ROOT="${PHYSICAL_DIR_OUT}"

GEMINI_CONFIG_DIR="${GEMINI_CONFIG_DIR:-${HOME}/.gemini/config}"
CACHE_BASE="${XDG_CACHE_HOME:-${HOME}/.cache}"
CODEX_DELEGATE_CACHE_DIR="${CODEX_DELEGATE_CACHE_DIR:-${CACHE_BASE}/codex-delegate}"

PLUGIN_NAME="antigravity-codex-plugin"
PLUGIN_DIR="${GEMINI_CONFIG_DIR}/plugins/${PLUGIN_NAME}"
STANDALONE_SKILL_NAMES=("codex-roundtable" "codex-delegate")
STANDALONE_SKILL_PATH="${GEMINI_CONFIG_DIR}/skills/codex-roundtable"
BACKUP_ROOT="${CODEX_DELEGATE_CACHE_DIR}/backup"
BACKUP_SKILL_PATH="${BACKUP_ROOT}/codex-roundtable"
BACKUP_MANIFEST="${BACKUP_ROOT}/manifest.json"
RUNTIME_ITEMS=(
  "plugin.json"
  "README.md"
  "assets"
  "rules"
  "skills"
)

json_escape() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"
  s="${s//$'\r'/\\r}"
  s="${s//$'\t'/\\t}"
  printf '%s' "${s}"
}

usage() {
  cat <<'EOF'
Usage: install_local.sh [install|uninstall|status|--help] [--copy|--link] [--json]

Manage local installation of the antigravity-codex-plugin Antigravity plugin.

Subcommands:
  install     Copy clean runtime plugin assets and back up standalone skills (default)
  uninstall   Remove installed plugin directory and restore backed-up standalone skills
  status      Show plugin directory, install mode, runtime assets, and backup state
  -h, --help  Show this help message

Install Options:
  --copy      Install clean standalone copies of runtime assets (default)
  --link      Symlink runtime assets directly to this checkout for live development

Status Options:
  --json      Print machine-readable JSON status output

Environment Variables:
  GEMINI_CONFIG_DIR         Antigravity config root (default: $HOME/.gemini/config)
  CODEX_DELEGATE_CACHE_DIR  Plugin cache/backup root (default: ${XDG_CACHE_HOME:-$HOME/.cache}/codex-delegate)
EOF
}

slot_exists() {
  [[ -e "$1" || -L "$1" ]]
}

# Set CANON_DIR_OUT to canonical slot path preserving trailing newlines and
# normalizing '.' / '..' even across non-existent components.
resolve_canonical_dir_slot() {
  local raw="$1"
  if [[ "${raw}" != /* ]]; then
    resolve_physical_dir "." || return
    raw="${PHYSICAL_DIR_OUT}/${raw}"
  fi

  local remaining="${raw#/}" resolved="/" part
  while [[ -n "${remaining}" ]]; do
    part="${remaining%%/*}"
    if [[ "${remaining}" == */* ]]; then
      remaining="${remaining#*/}"
    else
      remaining=""
    fi
    case "${part}" in
      ""|.) continue ;;
      ..)
        resolved="${resolved%/*}"
        resolved="${resolved:-/}"
        if [[ -d "${resolved}" ]]; then
          resolve_physical_dir "${resolved}" || return
          resolved="${PHYSICAL_DIR_OUT}"
        fi
        ;;
      *)
        resolved="${resolved%/}/${part}"
        # Follow parent symlinks, but keep the destination slot itself replaceable.
        if [[ -n "${remaining}" && -L "${resolved}" && -d "${resolved}" ]]; then
          resolve_physical_dir "${resolved}" || return
          resolved="${PHYSICAL_DIR_OUT}"
        fi
        ;;
    esac
  done
  CANON_DIR_OUT="${resolved}"
}

guard_repo_plugin_overlap() {
  local target_plugin="${1:-${PLUGIN_DIR}}"
  local canon_repo canon_plugin canon_backup
  resolve_physical_dir "${REPO_ROOT}"
  canon_repo="${PHYSICAL_DIR_OUT}"
  resolve_canonical_dir_slot "${target_plugin}"
  canon_plugin="${CANON_DIR_OUT}"
  resolve_canonical_dir_slot "${BACKUP_ROOT}/."
  canon_backup="${CANON_DIR_OUT}"
  if [[ "${canon_plugin}" == "${canon_repo}" || "${canon_plugin}" == "${canon_repo}/"* || "${canon_repo}" == "${canon_plugin%/}/"* ]]; then
    echo "Error: Refusing ${SUBCOMMAND}: plugin directory (${canon_plugin}) equals or overlaps repository root (${canon_repo}). Clone the repository outside ${GEMINI_CONFIG_DIR}/plugins/ first." >&2
    exit 1
  fi
  if [[ "${canon_plugin}" == "${canon_backup}" || "${canon_backup}" == "${canon_plugin%/}/"* || "${canon_plugin}" == "${canon_backup%/}/"* ]]; then
    echo "Error: Refusing ${SUBCOMMAND}: backup directory (${canon_backup}) overlaps plugin directory (${canon_plugin})." >&2
    exit 1
  fi
  if [[ ! -L "${target_plugin}" && -d "${target_plugin}" && -e "${target_plugin}/.git" ]]; then
    echo "Error: Refusing ${SUBCOMMAND}: ${target_plugin} contains an unmanaged .git checkout." >&2
    exit 1
  fi
}

write_backup_manifest() {
  local entries=()
  local primary_json=""
  local skill_name meta_file content
  for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
    meta_file="${BACKUP_ROOT}/.meta.${skill_name}.json"
    if [[ -f "${meta_file}" ]]; then
      content="$(cat "${meta_file}")"
      if [[ -z "${primary_json}" ]]; then
        primary_json="${content}"
      fi
      entries+=("    \"$(json_escape "${skill_name}")\": ${content}")
    fi
  done

  if [[ ${#entries[@]} -eq 0 ]]; then
    rm -f "${BACKUP_MANIFEST}"
    return 0
  fi

  local primary_fields
  # Strip outer braces from primary_json so top-level legacy keys stay flat alongside "skills"
  primary_fields="${primary_json#\{}"
  primary_fields="${primary_fields%\}}"

  {
    printf '{%s,\n' "${primary_fields}"
    printf '  "skills": {\n'
    local idx total="${#entries[@]}" comma
    for ((idx = 0; idx < total; idx++)); do
      comma=","
      if ((idx == total - 1)); then
        comma=""
      fi
      printf '%s%s\n' "${entries[$idx]}" "${comma}"
    done
    printf '  }\n'
    printf '}\n'
  } > "${BACKUP_MANIFEST}"
}

remember_backup_file() {
  local file="$1" name="${1##*/}"
  if slot_exists "${file}"; then
    if [[ ! -f "${file}" && ! -L "${file}" ]]; then
      echo "Error: Expected a backup metadata file at ${file}" >&2
      return 1
    fi
    mv "${file}" "${backup_stage}/previous.${name}"
  else
    : > "${backup_stage}/absent.${name}"
  fi
}

restore_backup_file_from() {
  local bstage="$1" file="$2" name="${2##*/}"
  local previous="${bstage}/previous.${name}"
  if slot_exists "${previous}"; then
    rm -f "${file}" && mv "${previous}" "${file}"
  elif [[ -f "${bstage}/absent.${name}" ]]; then
    rm -f "${file}"
  fi
}

find_flock_bin() {
  if command -v flock >/dev/null 2>&1; then
    command -v flock
  elif [[ -x /usr/bin/flock ]]; then
    printf '%s' "/usr/bin/flock"
  elif [[ -x /bin/flock ]]; then
    printf '%s' "/bin/flock"
  else
    return 1
  fi
}

# Acquire a single unified atomic directory lock at <parent>/<lock_name>.
# Uses kernel flock on <lock_dir>/flock (inherited across child mv/cp) when available,
# while always using the exact same lock directory + owner.pid so PATH differences
# cannot split locking across two separate paths.
acquire_dir_lock() {
  local parent_dir="$1"
  local lock_name="$2"
  local fd_num="$3"
  local lock_dir="${parent_dir}/${lock_name}"
  local flock_bin=""
  flock_bin="$(find_flock_bin || true)"

  if [[ -L "${lock_dir}" || ( -e "${lock_dir}" && ! -d "${lock_dir}" ) ]]; then
    echo "Error: Refusing non-directory lock path at ${lock_dir}" >&2
    return 1
  fi

  local attempt
  for attempt in 1 2 3; do
    if mkdir "${lock_dir}" 2>/dev/null; then
      printf '%s\n' "$$" > "${lock_dir}/owner.pid"
      if [[ -n "${flock_bin}" ]]; then
        eval "exec ${fd_num}>>\"\${lock_dir}/flock\""
        if ! "${flock_bin}" -n "${fd_num}"; then
          eval "exec ${fd_num}>&-"
          return 1
        fi
      fi
      return 0
    fi

    if [[ -L "${lock_dir}" || ! -d "${lock_dir}" ]]; then
      echo "Error: Could not acquire lock at ${lock_dir}" >&2
      return 1
    fi

    local owner_pid=""
    if [[ -f "${lock_dir}/owner.pid" ]]; then
      IFS= read -r owner_pid < "${lock_dir}/owner.pid" || true
    fi
    # Never steal a lock whose owner is alive OR still initializing (owner.pid not yet written).
    if [[ ! "${owner_pid}" =~ ^[0-9]+$ ]] || kill -0 "${owner_pid}" 2>/dev/null; then
      echo "Error: Could not acquire installation lock at ${lock_dir}" >&2
      return 1
    fi

    # Owner PID is confirmed dead. Take over safely.
    if [[ -n "${flock_bin}" ]]; then
      if [[ -L "${lock_dir}/flock" ]]; then
        echo "Error: Refusing symlinked lock file inside ${lock_dir}" >&2
        return 1
      fi
      eval "exec ${fd_num}>>\"\${lock_dir}/flock\""
      if ! "${flock_bin}" -n "${fd_num}"; then
        # A live child process (e.g. mv) from a SIGKILLed owner still holds the kernel lock.
        eval "exec ${fd_num}>&-"
        echo "Error: Could not acquire installation lock at ${lock_dir}" >&2
        return 1
      fi
      if [[ -d "${lock_dir}" && ! -L "${lock_dir}" && -e "${lock_dir}/flock" && "${lock_dir}/flock" -ef "/dev/fd/${fd_num}" ]]; then
        owner_pid=""
        if [[ -f "${lock_dir}/owner.pid" ]]; then
          IFS= read -r owner_pid < "${lock_dir}/owner.pid" || true
        fi
        if [[ "${owner_pid}" =~ ^[0-9]+$ ]] && ! kill -0 "${owner_pid}" 2>/dev/null; then
          printf '%s\n' "$$" > "${lock_dir}/owner.pid"
          return 0
        fi
      fi
      eval "exec ${fd_num}>&-"
      continue
    fi

    # Portable fallback without flock: serialize stale takeover via <lock_dir>/takeover.
    local takeover_dir="${lock_dir}/takeover"
    if [[ -d "${takeover_dir}" && ! -L "${takeover_dir}" && -f "${takeover_dir}/owner.pid" ]]; then
      local t_pid=""
      IFS= read -r t_pid < "${takeover_dir}/owner.pid" || true
      if [[ "${t_pid}" =~ ^[0-9]+$ ]] && ! kill -0 "${t_pid}" 2>/dev/null; then
        rm -rf "${takeover_dir}" 2>/dev/null || true
      fi
    fi
    if mkdir "${takeover_dir}" 2>/dev/null; then
      printf '%s\n' "$$" > "${takeover_dir}/owner.pid"
      owner_pid=""
      if [[ -f "${lock_dir}/owner.pid" ]]; then
        IFS= read -r owner_pid < "${lock_dir}/owner.pid" || true
      fi
      if [[ "${owner_pid}" =~ ^[0-9]+$ ]] && ! kill -0 "${owner_pid}" 2>/dev/null; then
        printf '%s\n' "$$" > "${lock_dir}/owner.pid"
        rm -rf "${takeover_dir}"
        return 0
      fi
      rm -rf "${takeover_dir}"
    fi
    echo "Error: Could not acquire installation lock at ${lock_dir}" >&2
    return 1
  done
  echo "Error: Could not acquire installation lock at ${lock_dir}" >&2
  return 1
}

release_dir_lock() {
  local lock_dir="$1"
  local fd_num="$2"
  local releasing="${lock_dir}.releasing.$$"
  local rc=0
  if [[ -n "${lock_dir}" && -d "${lock_dir}" && ! -L "${lock_dir}" ]]; then
    local owner_pid=""
    if [[ -f "${lock_dir}/owner.pid" ]]; then
      IFS= read -r owner_pid < "${lock_dir}/owner.pid" || true
    fi
    if [[ "${owner_pid}" == "$$" ]]; then
      if mv "${lock_dir}" "${releasing}" 2>/dev/null; then
        rm -rf "${releasing}" || rc=1
      else
        rc=1
      fi
    fi
  fi
  eval "exec ${fd_num}>&-" 2>/dev/null || true
  return "${rc}"
}

persist_tx_state() {
  [[ -n "${install_dir}" && -d "${install_dir}" ]] || return 0
  local tmp_state="${install_dir}/state.nul.tmp.$$"
  local bstage_name="" shold_name=""
  [[ -n "${backup_stage}" ]] && bstage_name="${backup_stage##*/}"
  [[ -n "${standalone_hold}" ]] && shold_name="${standalone_hold##*/}"
  printf '%s\0%s\0%s\0%s\0%s\0%s\0' \
    "${tx_backup_root}" \
    "${tx_skills_dir}" \
    "${bstage_name}" \
    "${shold_name}" \
    "${publish_started}" \
    "${backup_root_created}" > "${tmp_state}"
  mv "${tmp_state}" "${install_dir}/state.nul"
}

is_safe_staged_dir() {
  local parent="$1" name="$2" prefix="$3"
  [[ -n "${parent}" && "${parent}" == /* && -n "${name}" ]] || return 1
  [[ "${name}" == "${prefix}"* && "${name}" != */* && "${name}" != ".." && "${name}" != "." ]] || return 1
  [[ -d "${parent}/${name}" && ! -L "${parent}/${name}" ]]
}

backup_single_standalone_skill() {
  local skill_name="$1"
  local standalone_path="${tx_skills_dir}/${skill_name}"
  local backup_path="${tx_backup_root}/${skill_name}"
  local meta_file="${tx_backup_root}/.meta.${skill_name}.json"
  local held="${standalone_hold}/${skill_name}"
  local pending="${backup_stage}/copy.${skill_name}"
  local destination="${backup_path}" stamp
  if slot_exists "${backup_path}"; then
    stamp="$(date -u +"%Y%m%dT%H%M%SZ")-$$"
    destination="${backup_path}.${stamp}"
    if slot_exists "${destination}"; then
      echo "Error: Duplicate skill backup slot already exists at ${destination}" >&2
      return 1
    fi
  fi

  local src_type="directory"
  if [[ -L "${standalone_path}" ]]; then
    src_type="symlink"
  elif [[ -f "${standalone_path}" ]]; then
    src_type="file"
  fi

  if [[ "${backup_same_fs}" == true ]]; then
    # Same filesystem: atomic lossless move preserves hardlinks and xattrs.
    printf 'same_fs\n' > "${backup_stage}/mode.${skill_name}"
    printf '%s\n' "${destination##*/}" > "${backup_stage}/destination.${skill_name}"
    mv "${standalone_path}" "${destination}"
  else
    # Cross-filesystem: hold original on source fs until copy to backup fs succeeds.
    printf 'cross_fs\n' > "${backup_stage}/mode.${skill_name}"
    mv "${standalone_path}" "${held}"
    cp -RPp "${held}" "${pending}"
    printf '%s\n' "${destination##*/}" > "${backup_stage}/destination.${skill_name}"
    mv "${pending}" "${destination}"
  fi

  if [[ "${destination}" == "${backup_path}" ]]; then
    local now_iso
    now_iso="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    remember_backup_file "${meta_file}"
    cat > "${meta_file}" <<EOF
{"backed_up_at": "$(json_escape "${now_iso}")", "original_path": "$(json_escape "${tx_skills_dir}/${skill_name}")", "backup_path": "$(json_escape "${tx_backup_root}/${skill_name}")", "source_type": "${src_type}"}
EOF
    BACKUP_MANIFEST_CHANGED="true"
    echo "[OK] Backed up standalone skill ${GEMINI_CONFIG_DIR}/skills/${skill_name} -> ${BACKUP_ROOT}/${skill_name}" >> "${install_dir}/messages"
  else
    echo "[OK] Preserved primary backup at ${BACKUP_ROOT}/${skill_name}; archived duplicate standalone skill -> ${BACKUP_ROOT}/${destination##*/}" >> "${install_dir}/messages"
  fi
}

has_foreign_pending_backup() {
  local b_root="$1" own_bstage="${2:-}" entry
  for entry in "${b_root}/.${PLUGIN_NAME}.backup."*; do
    [[ -e "${entry}" || -L "${entry}" ]] || continue
    [[ "${entry}" == "${b_root}/.${PLUGIN_NAME}.backup.lock" ]] && continue
    [[ "${entry}" == "${b_root}/.${PLUGIN_NAME}.backup.lock.releasing."* ]] && continue
    [[ -n "${own_bstage}" && "${entry}" == "${own_bstage}" ]] && continue
    # An empty staging directory (e.g. SIGKILL before any files were moved) holds no backup data; prune cleanly.
    if [[ -d "${entry}" && ! -L "${entry}" ]] && rmdir "${entry}" 2>/dev/null; then
      continue
    fi
    echo "Error: Another interrupted installation has a pending backup transaction (${entry}) in ${b_root}; recover it first." >&2
    return 1
  done
  return 0
}

backup_standalone_skills_if_present() {
  local skill_name standalone_path
  BACKUP_MANIFEST_CHANGED="false"
  backup_same_fs=false
  for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
    standalone_path="${GEMINI_CONFIG_DIR}/skills/${skill_name}"
    if slot_exists "${standalone_path}"; then
      if [[ -z "${backup_stage}" ]]; then
        if ! slot_exists "${BACKUP_ROOT}"; then
          backup_root_created=true
        fi
        mkdir -p "${BACKUP_ROOT}"
        resolve_physical_dir "${BACKUP_ROOT}"
        tx_backup_root="${PHYSICAL_DIR_OUT}"
        acquire_dir_lock "${tx_backup_root}" ".${PLUGIN_NAME}.backup.lock" 8 || return 1
        backup_lock_dir="${tx_backup_root}/.${PLUGIN_NAME}.backup.lock"
        has_foreign_pending_backup "${tx_backup_root}" "" || return 1
        resolve_physical_dir "${GEMINI_CONFIG_DIR}/skills"
        tx_skills_dir="${PHYSICAL_DIR_OUT}"
        backup_stage="$(mktemp -d "${tx_backup_root}/.${PLUGIN_NAME}.backup.XXXXXX")"
        standalone_hold="$(mktemp -d "${tx_skills_dir}/.${PLUGIN_NAME}.hold.XXXXXX")"
        persist_tx_state
        : > "${backup_stage}/.fsprobe"
        if ln "${backup_stage}/.fsprobe" "${standalone_hold}/.fsprobe" 2>/dev/null; then
          backup_same_fs=true
        fi
        rm -f "${backup_stage}/.fsprobe" "${standalone_hold}/.fsprobe"
      fi
      backup_single_standalone_skill "${skill_name}"
    fi
  done
  if [[ "${BACKUP_MANIFEST_CHANGED}" == "true" ]]; then
    remember_backup_file "${tx_backup_root}/manifest.json"
    write_backup_manifest
  fi
}

rollback_transaction() {
  local t_plugin_dir="$1"
  local t_install_dir="$2"
  local t_install_stage="$3"
  local t_backup_root="$4"
  local t_skills_dir="$5"
  local t_backup_stage="$6"
  local t_standalone_hold="$7"
  local t_publish_started="$8"
  local t_expected_bstage="$9"

  local failed=false skill_name held destination mode_val
  if [[ "${t_publish_started}" == true && ! -f "${t_install_dir}/plugin_restored" && -n "${t_install_stage}" ]] &&
      ! slot_exists "${t_install_stage}" && slot_exists "${t_plugin_dir}"; then
    mv "${t_plugin_dir}" "${t_install_stage}" || failed=true
  fi
  if [[ -n "${t_install_dir}" ]] && slot_exists "${t_install_dir}/previous"; then
    if slot_exists "${t_plugin_dir}" || ! mv "${t_install_dir}/previous" "${t_plugin_dir}"; then
      failed=true
    fi
  fi
  if [[ "${failed}" == false && -n "${t_install_dir}" && -d "${t_install_dir}" ]]; then
    : > "${t_install_dir}/plugin_restored" || failed=true
  fi

  # 1. Restore backup metadata and published backups if backup_stage is accessible.
  if [[ -n "${t_backup_stage}" && -d "${t_backup_stage}" && -n "${t_backup_root}" && -n "${t_skills_dir}" ]]; then
    restore_backup_file_from "${t_backup_stage}" "${t_backup_root}/manifest.json" || failed=true
    for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
      restore_backup_file_from "${t_backup_stage}" "${t_backup_root}/.meta.${skill_name}.json" || failed=true
      mode_val="cross_fs"
      if [[ -f "${t_backup_stage}/mode.${skill_name}" ]]; then
        IFS= read -r mode_val < "${t_backup_stage}/mode.${skill_name}" || true
      fi
      if [[ "${mode_val}" == "same_fs" ]]; then
        if [[ -s "${t_backup_stage}/destination.${skill_name}" ]]; then
          if IFS= read -r destination < "${t_backup_stage}/destination.${skill_name}" &&
              [[ "${destination}" == "${skill_name}" || "${destination}" == "${skill_name}."* ]] &&
              [[ "${destination}" != */* ]]; then
            if ! slot_exists "${t_skills_dir}/${skill_name}" && slot_exists "${t_backup_root}/${destination}"; then
              mv "${t_backup_root}/${destination}" "${t_skills_dir}/${skill_name}" || failed=true
            fi
          else
            failed=true
          fi
        fi
      else
        if ! slot_exists "${t_backup_stage}/copy.${skill_name}" &&
            [[ -s "${t_backup_stage}/destination.${skill_name}" ]]; then
          if IFS= read -r destination < "${t_backup_stage}/destination.${skill_name}" &&
              [[ "${destination}" == "${skill_name}" || "${destination}" == "${skill_name}."* ]] &&
              [[ "${destination}" != */* ]]; then
            if slot_exists "${t_backup_root}/${destination}"; then
              rm -rf "${t_backup_root}/${destination}" || failed=true
            fi
          else
            failed=true
          fi
        fi
      fi
    done
  elif [[ -n "${t_expected_bstage}" && ! -f "${t_install_dir}/backup_restored" ]]; then
    # Backup volume/directory is unavailable: still restore any held originals below,
    # and mark rollback incomplete so we do not discard the transaction log prematurely.
    failed=true
  fi

  # 2. ALWAYS restore any held originals from standalone_hold even when the backup volume is unmounted.
  if [[ -n "${t_standalone_hold}" && -d "${t_standalone_hold}" && -n "${t_skills_dir}" ]]; then
    for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
      held="${t_standalone_hold}/${skill_name}"
      if slot_exists "${held}"; then
        if slot_exists "${t_skills_dir}/${skill_name}" ||
            ! mv "${held}" "${t_skills_dir}/${skill_name}"; then
          failed=true
        fi
      fi
    done
  fi

  if [[ "${failed}" == false && -n "${t_install_dir}" && -d "${t_install_dir}" ]]; then
    : > "${t_install_dir}/backup_restored" || failed=true
  fi

  [[ "${failed}" == false ]]
}

cleanup_committed_tx_dir() {
  local t_dir="$1" t_shold="$2" t_bstage="$3"
  # Remove previous/staged/state FIRST and keep the committed marker until the very end,
  # so a SIGKILL mid-cleanup can never misclassify a committed transaction as uncommitted.
  local d
  for d in "${t_shold}" "${t_bstage}"; do
    if [[ -n "${d}" && -d "${d}" && ! -L "${d}" ]]; then
      rm -rf "${d}" || return 1
    fi
  done
  if [[ -n "${t_dir}" && -d "${t_dir}" && ! -L "${t_dir}" ]]; then
    rm -rf "${t_dir}/previous" "${t_dir}/staged" "${t_dir}/state.nul" "${t_dir}/messages" "${t_dir}/plugin_restored" || return 1
    rm -f "${t_dir}/committed" || return 1
    rm -rf "${t_dir}" || return 1
  fi
  return 0
}

recover_abandoned_transactions() {
  local parent_dir="$1"
  local target_plugin="${parent_dir}/${PLUGIN_NAME}"
  local stale_dir
  for stale_dir in "${parent_dir}/.${PLUGIN_NAME}.tx."*; do
    [[ -d "${stale_dir}" && ! -L "${stale_dir}" ]] || continue
    [[ "${stale_dir}" == "${install_dir}" ]] && continue
    [[ "${stale_dir}" == "${install_lock_dir}" || "${stale_dir}" == *.releasing.* ]] && continue

    local r_backup_root="" r_skills_dir="" r_bstage_name="" r_shold_name=""
    local r_publish_started=false r_backup_root_created=false
    if [[ -f "${stale_dir}/state.nul" ]]; then
      {
        IFS= read -r -d '' r_backup_root || true
        IFS= read -r -d '' r_skills_dir || true
        IFS= read -r -d '' r_bstage_name || true
        IFS= read -r -d '' r_shold_name || true
        IFS= read -r -d '' r_publish_started || true
        IFS= read -r -d '' r_backup_root_created || true
      } < "${stale_dir}/state.nul"
    fi

    local r_backup_stage="" r_standalone_hold="" r_backup_lock=""
    if is_safe_staged_dir "${r_backup_root}" "${r_bstage_name}" ".${PLUGIN_NAME}.backup."; then
      r_backup_stage="${r_backup_root}/${r_bstage_name}"
      acquire_dir_lock "${r_backup_root}" ".${PLUGIN_NAME}.backup.lock" 8 || return 1
      r_backup_lock="${r_backup_root}/.${PLUGIN_NAME}.backup.lock"
    fi
    if is_safe_staged_dir "${r_skills_dir}" "${r_shold_name}" ".${PLUGIN_NAME}.hold."; then
      r_standalone_hold="${r_skills_dir}/${r_shold_name}"
    fi

    local r_committed=false
    [[ -f "${stale_dir}/committed" ]] && r_committed=true

    local rb_ok=true
    if [[ "${r_committed}" == true ]]; then
      cleanup_committed_tx_dir "${stale_dir}" "${r_standalone_hold}" "${r_backup_stage}" || rb_ok=false
    else
      if ! rollback_transaction \
        "${target_plugin}" \
        "${stale_dir}" \
        "${stale_dir}/staged" \
        "${r_backup_root}" \
        "${r_skills_dir}" \
        "${r_backup_stage}" \
        "${r_standalone_hold}" \
        "${r_publish_started}" \
        "${r_bstage_name}"; then
        rb_ok=false
      fi
      if [[ "${rb_ok}" == true ]]; then
        # Delete staged backup/hold directories BEFORE state.nul so an interrupt mid-cleanup never orphans them.
        local d
        for d in "${r_standalone_hold}" "${r_backup_stage}"; do
          if [[ -n "${d}" && -d "${d}" && ! -L "${d}" ]]; then
            rm -rf "${d}" || rb_ok=false
          fi
        done
        if [[ "${rb_ok}" == true ]]; then
          rm -f "${stale_dir}/state.nul" 2>/dev/null || rb_ok=false
          rm -rf "${stale_dir}" || rb_ok=false
        fi
      fi
    fi

    if [[ -n "${r_backup_lock}" ]]; then
      release_dir_lock "${r_backup_lock}" 8 || rb_ok=false
    fi
    if [[ "${rb_ok}" == true && "${r_committed}" != true && "${r_backup_root_created}" == true && -n "${r_backup_root}" ]]; then
      rmdir "${r_backup_root}" 2>/dev/null || true
    fi
    [[ "${rb_ok}" == true ]] || return 1
  done
  return 0
}

acquire_install_lock() {
  local parent_dir="$1"
  resolve_physical_dir "${parent_dir}" || return 1
  lock_parent_dir="${PHYSICAL_DIR_OUT}"
  locked_plugin_dir="${lock_parent_dir}/${PLUGIN_NAME}"
  acquire_dir_lock "${lock_parent_dir}" ".${PLUGIN_NAME}.install.lock" 9 || return 1
  install_lock_dir="${lock_parent_dir}/.${PLUGIN_NAME}.install.lock"
  install_dir="$(mktemp -d "${lock_parent_dir}/.${PLUGIN_NAME}.tx.XXXXXX")" || return 1
  [[ -n "${install_dir}" && -d "${install_dir}" ]] || return 1
  recover_abandoned_transactions "${lock_parent_dir}" || return 1
  return 0
}

finish_install() {
  local status="$1" directory committed=false
  trap - EXIT
  trap '' HUP INT TERM
  [[ -n "${install_dir}" && -f "${install_dir}/committed" ]] && committed=true
  if [[ "${committed}" == true ]]; then
    if ! cleanup_committed_tx_dir "${install_dir}" "${standalone_hold}" "${backup_stage}"; then
      echo "Error: Could not clean up committed installation files at ${install_dir}" >&2
      [[ "${status}" != 0 ]] || status=1
    fi
  else
    if ! rollback_transaction "${locked_plugin_dir:-${PLUGIN_DIR}}" "${install_dir}" "${install_stage}" "${tx_backup_root}" "${tx_skills_dir}" "${backup_stage}" "${standalone_hold}" "${publish_started}" "${backup_stage:+${backup_stage##*/}}"; then
      echo "Error: Installation rollback incomplete. Recovery paths: ${install_dir} ${standalone_hold} ${backup_stage}" >&2
      if [[ -n "${backup_lock_dir}" ]]; then
        release_dir_lock "${backup_lock_dir}" 8 || true
      fi
      if [[ -n "${install_lock_dir}" ]]; then
        release_dir_lock "${install_lock_dir}" 9 || true
      fi
      exit 1
    fi
    local cleanup_ok=true
    for directory in "${standalone_hold}" "${backup_stage}"; do
      if [[ -n "${directory}" ]] && ! rm -rf "${directory}"; then
        echo "Error: Could not clean up installation files at ${directory}" >&2
        cleanup_ok=false
        [[ "${status}" != 0 ]] || status=1
      fi
    done
    if [[ "${cleanup_ok}" == true && -n "${install_dir}" ]]; then
      rm -f "${install_dir}/state.nul" 2>/dev/null || true
      if ! rm -rf "${install_dir}"; then
        echo "Error: Could not clean up installation files at ${install_dir}" >&2
        [[ "${status}" != 0 ]] || status=1
      fi
    fi
  fi
  if [[ -n "${backup_lock_dir}" ]] && ! release_dir_lock "${backup_lock_dir}" 8; then
    status=1
  fi
  if [[ "${committed}" == false && "${backup_root_created}" == true && -n "${tx_backup_root}" ]]; then
    rmdir "${tx_backup_root}" 2>/dev/null || true
  fi
  if [[ -n "${install_lock_dir}" ]] && ! release_dir_lock "${install_lock_dir}" 9; then
    status=1
  fi
  exit "${status}"
}

finish_uninstall() {
  local status="$1"
  trap - EXIT
  trap '' HUP INT TERM
  if [[ -n "${install_dir}" ]] && ! rm -rf "${install_dir}"; then
    [[ "${status}" != 0 ]] || status=1
  fi
  if [[ -n "${backup_lock_dir}" ]] && ! release_dir_lock "${backup_lock_dir}" 8; then
    status=1
  fi
  if [[ -n "${uninstall_backup_root}" ]]; then
    rmdir "${uninstall_backup_root}" 2>/dev/null || true
  fi
  if [[ -n "${install_lock_dir}" ]] && ! release_dir_lock "${install_lock_dir}" 9; then
    status=1
  fi
  if [[ "${uninstall_created_parent}" == true && -n "${lock_parent_dir}" ]]; then
    rmdir "${lock_parent_dir}" 2>/dev/null || true
  fi
  exit "${status}"
}

do_install() {
  local mode="$1"
  guard_repo_plugin_overlap

  local item dst plugin_parent
  for item in "${RUNTIME_ITEMS[@]}"; do
    if [[ ! -e "${REPO_ROOT}/${item}" ]]; then
      echo "Error: Missing required runtime asset: ${REPO_ROOT}/${item}" >&2
      exit 1
    fi
  done

  parent_dir_preserve_newlines "${PLUGIN_DIR}"
  plugin_parent="${DIRNAME_OUT}"
  mkdir -p "${plugin_parent}"
  guard_repo_plugin_overlap

  # The EXIT trap also runs when a signal unwinds this function.
  install_dir="" install_stage="" standalone_hold="" backup_stage=""
  install_lock_dir="" backup_lock_dir="" lock_parent_dir="" locked_plugin_dir=""
  tx_backup_root="" tx_skills_dir=""
  publish_started=false backup_root_created=false backup_same_fs=false
  trap 'finish_install "$?"' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  acquire_install_lock "${plugin_parent}" || exit 1
  guard_repo_plugin_overlap "${locked_plugin_dir}"
  install_stage="${install_dir}/staged"
  mkdir "${install_stage}"
  persist_tx_state

  for item in "${RUNTIME_ITEMS[@]}"; do
    dst="${install_stage}/${item}"
    if [[ "${mode}" == "link" ]]; then
      ln -snf "${REPO_ROOT}/${item}" "${dst}"
    else
      cp -RPp "${REPO_ROOT}/${item}" "${dst}"
    fi
  done

  if [[ "${mode}" == "copy" ]]; then
    find "${install_stage}" -depth \( -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' \) -exec rm -rf {} +
  fi
  for item in "${RUNTIME_ITEMS[@]}"; do
    dst="${install_stage}/${item}"
    if [[ "${mode}" == link ]]; then
      if [[ -e "${dst}" && -L "${dst}" ]]; then
        readlink_preserve_newlines "${dst}" || READLINK_OUT=""
        if [[ "${READLINK_OUT}" == "${REPO_ROOT}/${item}" ]]; then
          continue
        fi
      fi
    elif is_valid_copied_item "${dst}" "${REPO_ROOT}/${item}"; then
      continue
    fi
    echo "Error: Invalid staged runtime asset: ${item}" >&2
    exit 1
  done

  backup_standalone_skills_if_present
  if slot_exists "${locked_plugin_dir}"; then
    mv "${locked_plugin_dir}" "${install_dir}/previous"
  fi
  publish_started=true
  persist_tx_state
  mv "${install_stage}" "${locked_plugin_dir}"
  : > "${install_dir}/committed"
  if [[ -f "${install_dir}/messages" ]]; then
    cat "${install_dir}/messages"
  fi

  echo "[OK] Installed ${PLUGIN_NAME} (${mode} mode) at ${PLUGIN_DIR}"
}

do_uninstall() {
  guard_repo_plugin_overlap

  parent_dir_preserve_newlines "${PLUGIN_DIR}"
  uninstall_plugin_parent="${DIRNAME_OUT}"
  uninstall_created_parent=false
  uninstall_backup_root=""
  if [[ ! -d "${uninstall_plugin_parent}" ]]; then
    mkdir -p "${uninstall_plugin_parent}"
    uninstall_created_parent=true
    guard_repo_plugin_overlap
  fi

  install_dir="" install_lock_dir="" backup_lock_dir="" lock_parent_dir="" locked_plugin_dir=""
  trap 'finish_uninstall "$?"' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  acquire_install_lock "${uninstall_plugin_parent}" || exit 1
  guard_repo_plugin_overlap "${locked_plugin_dir}"

  # Acquire backup lock BEFORE removing the plugin so backup contention never leaves the plugin half-uninstalled.
  local uninstall_has_backup=false
  if [[ -d "${BACKUP_ROOT}" ]]; then
    resolve_physical_dir "${BACKUP_ROOT}"
    uninstall_backup_root="${PHYSICAL_DIR_OUT}"
    acquire_dir_lock "${uninstall_backup_root}" ".${PLUGIN_NAME}.backup.lock" 8 || exit 1
    backup_lock_dir="${uninstall_backup_root}/.${PLUGIN_NAME}.backup.lock"
    has_foreign_pending_backup "${uninstall_backup_root}" "" || exit 1
    uninstall_has_backup=true
  fi

  if [[ -L "${locked_plugin_dir}" ]]; then
    rm -f "${locked_plugin_dir}"
    echo "[OK] Removed plugin symlink ${PLUGIN_DIR}"
  elif [[ -d "${locked_plugin_dir}" ]]; then
    find "${locked_plugin_dir}" -mindepth 1 -maxdepth 1 -type l -exec rm -f {} +
    rm -rf "${locked_plugin_dir}"
    echo "[OK] Removed plugin directory ${PLUGIN_DIR}"
  elif [[ -e "${locked_plugin_dir}" ]]; then
    rm -f "${locked_plugin_dir}"
    echo "[OK] Removed ${PLUGIN_DIR}"
  else
    echo "[OK] Plugin ${PLUGIN_NAME} already absent at ${PLUGIN_DIR}"
  fi

  if [[ "${uninstall_has_backup}" != true ]]; then
    return 0
  fi

  local canon_skills_slot=""
  resolve_canonical_dir_slot "${GEMINI_CONFIG_DIR}/skills/."
  canon_skills_slot="${CANON_DIR_OUT}"

  local skill_name standalone_path backup_path meta_file restored_any="false" remaining_any="false"
  for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
    standalone_path="${GEMINI_CONFIG_DIR}/skills/${skill_name}"
    backup_path="${uninstall_backup_root}/${skill_name}"
    meta_file="${uninstall_backup_root}/.meta.${skill_name}.json"
    if [[ -e "${backup_path}" || -L "${backup_path}" ]]; then
      if [[ -f "${meta_file}" ]]; then
        local meta_raw canon_orig
        meta_raw="$(cat "${meta_file}")"
        canon_orig="\"original_path\": \"$(json_escape "${canon_skills_slot}/${skill_name}")\""
        if [[ "${meta_raw}" == *'"original_path": "'* && "${meta_raw}" != *"${canon_orig}"* ]]; then
          remaining_any="true"
          echo "[WARN] Backup at ${backup_path} belongs to a different config root; preserved without restoring to ${standalone_path}"
          continue
        fi
      fi
      if [[ ! -e "${standalone_path}" && ! -L "${standalone_path}" ]]; then
        parent_dir_preserve_newlines "${standalone_path}"
        mkdir -p "${DIRNAME_OUT}"
        mv "${backup_path}" "${standalone_path}"
        rm -f "${meta_file}"
        restored_any="true"
        echo "[OK] Restored standalone skill ${standalone_path}"
      else
        remaining_any="true"
        echo "[WARN] Standalone skill already exists at ${standalone_path}; preserved backup at ${backup_path}"
      fi
    fi
  done

  if [[ "${remaining_any}" == "true" ]]; then
    if [[ "${restored_any}" == "true" ]]; then
      write_backup_manifest
    fi
  else
    rm -f "${uninstall_backup_root}/manifest.json"
    for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
      rm -f "${uninstall_backup_root}/.meta.${skill_name}.json"
    done
  fi
}

resolve_symlink_target() {
  local link_path="$1"
  local raw_target link_dir
  raw_target="$(readlink "${link_path}")"
  if [[ "${raw_target}" != /* ]]; then
    link_dir="$(cd -P "$(dirname "${link_path}")" && pwd -P)"
    raw_target="${link_dir}/${raw_target}"
  fi
  printf '%s' "${raw_target}"
}

is_valid_copied_item() {
  local item_path="$1"
  local expected="$2"
  if [[ -L "${item_path}" ]]; then
    return 1
  fi
  if [[ -f "${expected}" ]]; then
    [[ -f "${item_path}" ]]
    return $?
  fi
  if [[ -d "${expected}" ]]; then
    if [[ ! -d "${item_path}" ]]; then
      return 1
    fi
    local src_file rel_path dst_file
    while IFS= read -r -d '' src_file; do
      rel_path="${src_file#"${expected}/"}"
      dst_file="${item_path}/${rel_path}"
      if [[ ! -f "${dst_file}" || -L "${dst_file}" ]]; then
        return 1
      fi
    done < <(find "${expected}" \( -name '__pycache__' -prune \) -o \( -type f ! -name '*.pyc' ! -name '*.pyo' -print0 \))
    return 0
  fi
  return 1
}

do_status() {
  local json_mode="$1"
  local plugin_dir_exists="false"
  local installed="false"
  local install_mode="none"
  local all_links_valid="true"
  local all_copies_valid="true"
  local standalone_present="false"
  local backup_present="false"
  local manifest_present="false"
  local item item_path resolved expected idx total val itype ipresent comma skill_name sp bp

  if [[ -d "${PLUGIN_DIR}" && ! -L "${PLUGIN_DIR}" ]]; then
    plugin_dir_exists="true"
  fi

  local standalone_states=()
  local backup_states=()
  for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
    sp="${GEMINI_CONFIG_DIR}/skills/${skill_name}"
    bp="${BACKUP_ROOT}/${skill_name}"
    if [[ -e "${sp}" || -L "${sp}" ]]; then
      standalone_present="true"
      standalone_states+=("true")
    else
      standalone_states+=("false")
    fi
    if [[ -e "${bp}" || -L "${bp}" ]]; then
      backup_present="true"
      backup_states+=("true")
    else
      backup_states+=("false")
    fi
  done

  if [[ -f "${BACKUP_MANIFEST}" ]]; then
    manifest_present="true"
  fi

  local link_targets=()
  local item_types=()
  local item_presents=()
  for item in "${RUNTIME_ITEMS[@]}"; do
    item_path="${PLUGIN_DIR}/${item}"
    expected="${REPO_ROOT}/${item}"
    if [[ "${plugin_dir_exists}" == "true" && -L "${item_path}" ]]; then
      resolved="$(resolve_symlink_target "${item_path}")"
      link_targets+=("${resolved}")
      item_types+=("symlink")
      all_copies_valid="false"
      if [[ -e "${item_path}" ]]; then
        item_presents+=("true")
      else
        item_presents+=("false")
      fi
      if [[ ! -e "${item_path}" || "${resolved}" != "${expected}" ]]; then
        all_links_valid="false"
      fi
    elif [[ "${plugin_dir_exists}" == "true" && -e "${item_path}" ]]; then
      link_targets+=("")
      item_presents+=("true")
      all_links_valid="false"
      if is_valid_copied_item "${item_path}" "${expected}"; then
        item_types+=("copy")
      else
        item_types+=("broken")
        all_copies_valid="false"
      fi
    else
      link_targets+=("")
      item_types+=("missing")
      item_presents+=("false")
      all_links_valid="false"
      all_copies_valid="false"
    fi
  done

  if [[ "${plugin_dir_exists}" == "true" ]]; then
    if [[ "${all_copies_valid}" == "true" ]]; then
      installed="true"
      install_mode="copy"
    elif [[ "${all_links_valid}" == "true" ]]; then
      installed="true"
      install_mode="link"
    else
      install_mode="broken"
    fi
  fi

  if [[ "${json_mode}" == "true" ]]; then
    printf '{\n'
    printf '  "installed": %s,\n' "${installed}"
    printf '  "install_mode": "%s",\n' "$(json_escape "${install_mode}")"
    printf '  "repo_root": "%s",\n' "$(json_escape "${REPO_ROOT}")"
    printf '  "gemini_config_dir": "%s",\n' "$(json_escape "${GEMINI_CONFIG_DIR}")"
    printf '  "plugin_dir": "%s",\n' "$(json_escape "${PLUGIN_DIR}")"
    printf '  "plugin_dir_exists": %s,\n' "${plugin_dir_exists}"
    printf '  "runtime_items": {\n'
    total="${#RUNTIME_ITEMS[@]}"
    for ((idx = 0; idx < total; idx++)); do
      comma=","
      if ((idx == total - 1)); then
        comma=""
      fi
      val="${link_targets[$idx]}"
      itype="${item_types[$idx]}"
      ipresent="${item_presents[$idx]}"
      if [[ -n "${val}" ]]; then
        printf '    "%s": {"present": %s, "type": "%s", "target": "%s"}%s\n' \
          "$(json_escape "${RUNTIME_ITEMS[$idx]}")" \
          "${ipresent}" \
          "$(json_escape "${itype}")" \
          "$(json_escape "${val}")" \
          "${comma}"
      else
        printf '    "%s": {"present": %s, "type": "%s", "target": null}%s\n' \
          "$(json_escape "${RUNTIME_ITEMS[$idx]}")" \
          "${ipresent}" \
          "$(json_escape "${itype}")" \
          "${comma}"
      fi
    done
    printf '  },\n'
    printf '  "symlinks": {\n'
    for ((idx = 0; idx < total; idx++)); do
      comma=","
      if ((idx == total - 1)); then
        comma=""
      fi
      val="${link_targets[$idx]}"
      if [[ -n "${val}" ]]; then
        printf '    "%s": "%s"%s\n' "$(json_escape "${RUNTIME_ITEMS[$idx]}")" "$(json_escape "${val}")" "${comma}"
      else
        printf '    "%s": null%s\n' "$(json_escape "${RUNTIME_ITEMS[$idx]}")" "${comma}"
      fi
    done
    printf '  },\n'
    printf '  "standalone_skill_path": "%s",\n' "$(json_escape "${STANDALONE_SKILL_PATH}")"
    printf '  "standalone_skill_present": %s,\n' "${standalone_present}"
    printf '  "standalone_skills": {\n'
    total="${#STANDALONE_SKILL_NAMES[@]}"
    for ((idx = 0; idx < total; idx++)); do
      comma=","
      if ((idx == total - 1)); then
        comma=""
      fi
      skill_name="${STANDALONE_SKILL_NAMES[$idx]}"
      printf '    "%s": {"path": "%s", "present": %s}%s\n' \
        "$(json_escape "${skill_name}")" \
        "$(json_escape "${GEMINI_CONFIG_DIR}/skills/${skill_name}")" \
        "${standalone_states[$idx]}" \
        "${comma}"
    done
    printf '  },\n'
    printf '  "backup_root": "%s",\n' "$(json_escape "${BACKUP_ROOT}")"
    printf '  "backup_path": "%s",\n' "$(json_escape "${BACKUP_SKILL_PATH}")"
    printf '  "backup_present": %s,\n' "${backup_present}"
    printf '  "backups": {\n'
    for ((idx = 0; idx < total; idx++)); do
      comma=","
      if ((idx == total - 1)); then
        comma=""
      fi
      skill_name="${STANDALONE_SKILL_NAMES[$idx]}"
      printf '    "%s": {"path": "%s", "present": %s}%s\n' \
        "$(json_escape "${skill_name}")" \
        "$(json_escape "${BACKUP_ROOT}/${skill_name}")" \
        "${backup_states[$idx]}" \
        "${comma}"
    done
    printf '  },\n'
    printf '  "backup_manifest_present": %s\n' "${manifest_present}"
    printf '}\n'
    return 0
  fi

  echo "installed: ${installed}"
  echo "install_mode: ${install_mode}"
  echo "repo_root: ${REPO_ROOT}"
  echo "gemini_config_dir: ${GEMINI_CONFIG_DIR}"
  echo "plugin_dir: ${PLUGIN_DIR}"
  echo "plugin_dir_exists: ${plugin_dir_exists}"
  for ((idx = 0; idx < ${#RUNTIME_ITEMS[@]}; idx++)); do
    val="${link_targets[$idx]}"
    itype="${item_types[$idx]}"
    if [[ "${itype}" == "symlink" ]]; then
      echo "item_${RUNTIME_ITEMS[$idx]}: symlink -> ${val}"
      echo "symlink_${RUNTIME_ITEMS[$idx]}: ${val}"
    elif [[ "${itype}" == "copy" ]]; then
      echo "item_${RUNTIME_ITEMS[$idx]}: copy"
      echo "symlink_${RUNTIME_ITEMS[$idx]}: none"
    elif [[ "${itype}" == "broken" ]]; then
      echo "item_${RUNTIME_ITEMS[$idx]}: broken"
      echo "symlink_${RUNTIME_ITEMS[$idx]}: none"
    else
      echo "item_${RUNTIME_ITEMS[$idx]}: missing"
      echo "symlink_${RUNTIME_ITEMS[$idx]}: missing"
    fi
  done
  echo "standalone_skill_path: ${STANDALONE_SKILL_PATH}"
  echo "standalone_skill_present: ${standalone_present}"
  for ((idx = 0; idx < ${#STANDALONE_SKILL_NAMES[@]}; idx++)); do
    skill_name="${STANDALONE_SKILL_NAMES[$idx]}"
    echo "standalone_${skill_name}_present: ${standalone_states[$idx]}"
  done
  echo "backup_root: ${BACKUP_ROOT}"
  echo "backup_path: ${BACKUP_SKILL_PATH}"
  echo "backup_present: ${backup_present}"
  for ((idx = 0; idx < ${#STANDALONE_SKILL_NAMES[@]}; idx++)); do
    skill_name="${STANDALONE_SKILL_NAMES[$idx]}"
    echo "backup_${skill_name}_present: ${backup_states[$idx]}"
  done
  echo "backup_manifest_present: ${manifest_present}"
}

SUBCOMMAND="install"
INSTALL_MODE="copy"
INSTALL_MODE_EXPLICIT=""
JSON_MODE="false"
if [[ $# -gt 0 ]]; then
  case "$1" in
    -h|--help|help)
      usage
      exit 0
      ;;
    install|uninstall|status)
      SUBCOMMAND="$1"
      shift
      ;;
    --copy|--link|--json)
      ;;
    *)
      echo "Error: Unknown subcommand or option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --copy|--link)
      if [[ "${SUBCOMMAND}" != "install" ]]; then
        echo "Error: $1 is only supported with the 'install' subcommand." >&2
        usage >&2
        exit 2
      fi
      if [[ -n "${INSTALL_MODE_EXPLICIT}" && "${INSTALL_MODE_EXPLICIT}" != "$1" ]]; then
        echo "Error: Cannot combine --copy and --link." >&2
        usage >&2
        exit 2
      fi
      INSTALL_MODE_EXPLICIT="$1"
      if [[ "$1" == "--link" ]]; then
        INSTALL_MODE="link"
      else
        INSTALL_MODE="copy"
      fi
      shift
      ;;
    --json)
      if [[ "${SUBCOMMAND}" != "status" ]]; then
        echo "Error: --json is only supported with the 'status' subcommand." >&2
        usage >&2
        exit 2
      fi
      JSON_MODE="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: Unexpected argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "${SUBCOMMAND}" in
  install)
    do_install "${INSTALL_MODE}"
    ;;
  uninstall)
    do_uninstall
    ;;
  status)
    do_status "${JSON_MODE}"
    ;;
esac
