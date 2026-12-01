#!/usr/bin/env bash
set -euo pipefail

SCRIPT_SOURCE="${BASH_SOURCE[0]}"
while [[ -L "${SCRIPT_SOURCE}" ]]; do
  SCRIPT_DIR="$(cd -P "$(dirname "${SCRIPT_SOURCE}")" && pwd -P)"
  SCRIPT_SOURCE="$(readlink "${SCRIPT_SOURCE}")"
  [[ "${SCRIPT_SOURCE}" != /* ]] && SCRIPT_SOURCE="${SCRIPT_DIR}/${SCRIPT_SOURCE}"
done
REPO_ROOT="$(cd -P "$(dirname "${SCRIPT_SOURCE}")/.." && pwd -P)"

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

is_runtime_item() {
  local candidate="$1"
  local item
  for item in "${RUNTIME_ITEMS[@]}"; do
    if [[ "${candidate}" == "${item}" ]]; then
      return 0
    fi
  done
  return 1
}

resolve_canonical_dir_slot() {
  local raw="$1"
  if [[ "${raw}" != /* ]]; then
    raw="$(pwd -P)/${raw}"
  fi
  if [[ "${raw}" != "/" ]]; then
    raw="${raw%/}"
  fi

  if [[ -d "${raw}" && ! -L "${raw}" ]]; then
    (cd -P "${raw}" && pwd -P)
    return 0
  fi

  local cur="${raw}"
  local suffix=""
  local base
  while [[ "${cur}" != "/" ]]; do
    base="$(basename "${cur}")"
    cur="$(dirname "${cur}")"
    suffix="/${base}${suffix}"
    if [[ -d "${cur}" ]]; then
      local canon_parent
      canon_parent="$(cd -P "${cur}" && pwd -P)"
      if [[ "${canon_parent}" == "/" ]]; then
        printf '%s' "${suffix}"
      else
        printf '%s%s' "${canon_parent}" "${suffix}"
      fi
      return 0
    fi
  done
  printf '%s' "${suffix:-/}"
}

guard_repo_plugin_overlap() {
  local canon_repo canon_plugin canon_backup
  canon_repo="$(cd -P "${REPO_ROOT}" && pwd -P)"
  canon_plugin="$(resolve_canonical_dir_slot "${PLUGIN_DIR}")"
  canon_backup="$(resolve_canonical_dir_slot "${BACKUP_ROOT}")"
  if [[ "${canon_plugin}" == "${canon_repo}" || "${canon_plugin}" == "${canon_repo}/"* || "${canon_repo}" == "${canon_plugin}/"* ]]; then
    echo "Error: Refusing ${SUBCOMMAND}: plugin directory (${canon_plugin}) equals or overlaps repository root (${canon_repo}). Clone the repository outside ${GEMINI_CONFIG_DIR}/plugins/ first." >&2
    exit 1
  fi
  if [[ "${canon_plugin}" == "${canon_backup}" || "${canon_backup}" == "${canon_plugin}/"* || "${canon_plugin}" == "${canon_backup}/"* ]]; then
    echo "Error: Refusing ${SUBCOMMAND}: backup directory (${canon_backup}) overlaps plugin directory (${canon_plugin})." >&2
    exit 1
  fi
  if [[ ! -L "${PLUGIN_DIR}" && -d "${PLUGIN_DIR}" && -e "${PLUGIN_DIR}/.git" ]]; then
    echo "Error: Refusing ${SUBCOMMAND}: ${PLUGIN_DIR} contains an unmanaged .git checkout." >&2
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

backup_single_standalone_skill() {
  local skill_name="$1"
  local standalone_path="${GEMINI_CONFIG_DIR}/skills/${skill_name}"
  local backup_path="${BACKUP_ROOT}/${skill_name}"
  local meta_file="${BACKUP_ROOT}/.meta.${skill_name}.json"

  mkdir -p "${BACKUP_ROOT}"
  local now_iso
  now_iso="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

  if [[ ! -e "${backup_path}" && ! -L "${backup_path}" ]]; then
    local src_type="directory"
    if [[ -L "${standalone_path}" ]]; then
      src_type="symlink"
    elif [[ -f "${standalone_path}" ]]; then
      src_type="file"
    fi
    mv "${standalone_path}" "${backup_path}"
    cat > "${meta_file}" <<EOF
{"backed_up_at": "$(json_escape "${now_iso}")", "original_path": "$(json_escape "${standalone_path}")", "backup_path": "$(json_escape "${backup_path}")", "source_type": "${src_type}"}
EOF
    BACKUP_MANIFEST_CHANGED="true"
    echo "[OK] Backed up standalone skill ${standalone_path} -> ${backup_path}"
  else
    local stamp extra_dst
    stamp="$(date -u +"%Y%m%dT%H%M%SZ")-$$"
    extra_dst="${BACKUP_ROOT}/${skill_name}.${stamp}"
    mv "${standalone_path}" "${extra_dst}"
    echo "[OK] Preserved primary backup at ${backup_path}; archived duplicate standalone skill -> ${extra_dst}"
  fi
}

backup_standalone_skills_if_present() {
  local skill_name standalone_path
  BACKUP_MANIFEST_CHANGED="false"
  for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
    standalone_path="${GEMINI_CONFIG_DIR}/skills/${skill_name}"
    if [[ -e "${standalone_path}" || -L "${standalone_path}" ]]; then
      backup_single_standalone_skill "${skill_name}"
    fi
  done
  if [[ "${BACKUP_MANIFEST_CHANGED}" == "true" ]]; then
    write_backup_manifest
  fi
}

do_install() {
  local mode="$1"
  guard_repo_plugin_overlap

  local item existing base dst
  for item in "${RUNTIME_ITEMS[@]}"; do
    if [[ ! -e "${REPO_ROOT}/${item}" ]]; then
      echo "Error: Missing required runtime asset: ${REPO_ROOT}/${item}" >&2
      exit 1
    fi
  done

  backup_standalone_skills_if_present

  if [[ -L "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
  elif [[ -e "${PLUGIN_DIR}" && ! -d "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
  fi
  mkdir -p "${PLUGIN_DIR}"

  while IFS= read -r -d '' existing; do
    base="$(basename "${existing}")"
    if ! is_runtime_item "${base}"; then
      if [[ -L "${existing}" ]]; then
        rm -f "${existing}"
      else
        rm -rf "${existing}"
      fi
    fi
  done < <(find "${PLUGIN_DIR}" -mindepth 1 -maxdepth 1 -print0)

  for item in "${RUNTIME_ITEMS[@]}"; do
    dst="${PLUGIN_DIR}/${item}"
    if [[ -L "${dst}" || -f "${dst}" ]]; then
      rm -f "${dst}"
    elif [[ -d "${dst}" ]]; then
      rm -rf "${dst}"
    fi
    if [[ "${mode}" == "link" ]]; then
      ln -snf "${REPO_ROOT}/${item}" "${dst}"
    else
      cp -RPp "${REPO_ROOT}/${item}" "${dst}"
    fi
  done

  if [[ "${mode}" == "copy" ]]; then
    find "${PLUGIN_DIR}" -depth \( -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' \) -exec rm -rf {} +
  fi

  echo "[OK] Installed ${PLUGIN_NAME} (${mode} mode) at ${PLUGIN_DIR}"
}

do_uninstall() {
  guard_repo_plugin_overlap

  if [[ -L "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
    echo "[OK] Removed plugin symlink ${PLUGIN_DIR}"
  elif [[ -d "${PLUGIN_DIR}" ]]; then
    find "${PLUGIN_DIR}" -mindepth 1 -maxdepth 1 -type l -exec rm -f {} +
    rm -rf "${PLUGIN_DIR}"
    echo "[OK] Removed plugin directory ${PLUGIN_DIR}"
  elif [[ -e "${PLUGIN_DIR}" ]]; then
    rm -f "${PLUGIN_DIR}"
    echo "[OK] Removed ${PLUGIN_DIR}"
  else
    echo "[OK] Plugin ${PLUGIN_NAME} already absent at ${PLUGIN_DIR}"
  fi

  local skill_name standalone_path backup_path meta_file restored_any="false" remaining_any="false"
  for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
    standalone_path="${GEMINI_CONFIG_DIR}/skills/${skill_name}"
    backup_path="${BACKUP_ROOT}/${skill_name}"
    meta_file="${BACKUP_ROOT}/.meta.${skill_name}.json"
    if [[ -e "${backup_path}" || -L "${backup_path}" ]]; then
      if [[ ! -e "${standalone_path}" && ! -L "${standalone_path}" ]]; then
        mkdir -p "$(dirname "${standalone_path}")"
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
    rm -f "${BACKUP_MANIFEST}"
    for skill_name in "${STANDALONE_SKILL_NAMES[@]}"; do
      rm -f "${BACKUP_ROOT}/.meta.${skill_name}.json"
    done
    rmdir "${BACKUP_ROOT}" 2>/dev/null || true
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
